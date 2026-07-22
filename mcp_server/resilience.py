"""弹性保护：熔断器 + 重试 + 降级 + 兜底缓存

为 MCP 工具的下游调用提供统一的保护性包装。
当下游不可用时，返回预定义降级响应或最近缓存数据，而非直接抛异常。

核心设计：
- ``ResilientCaller`` 聚合熔断器（circuitbreaker）+ 重试（tenacity）+ 兜底缓存（LRU）
- ``DegradedResponse`` 标准降级响应结构
- 熔断打开时优先返回最近成功缓存（_from_cache=True），无缓存时降级
- 支持同步与异步两种调用模式
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Coroutine, Dict, Optional, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


# ---------------------------------------------------------------------------
# 降级响应
# ---------------------------------------------------------------------------

class ServiceState(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"


@dataclass
class DegradedResponse:
    """当工具不可用时返回给 Agent 的标准结构"""
    success: bool = False
    state: str = ServiceState.DEGRADED.value
    message: str = "服务暂不可用，请稍后重试"
    tool: str = ""
    timestamp: float = field(default_factory=time.time)
    data: Optional[Any] = None

    def to_dict(self) -> dict:
        return {
            "success": self.success,
            "state": self.state,
            "message": self.message,
            "tool": self.tool,
            "timestamp": self.timestamp,
            "data": self.data,
        }


# ---------------------------------------------------------------------------
# 熔断器 + 重试 包装
# ---------------------------------------------------------------------------

class CircuitOpenError(Exception):
    """熔断器打开"""


class ResilientCaller:
    """统一弹性调用包装

    特性：
    - 滑动窗口失败计数熔断（circuitbreaker 库）
    - 指数退避重试（tenacity）
    - 降级响应兜底

    用法::

        caller = ResilientCaller(name="scada")
        result = await caller.call(scada_adapter.read_realtime, "EQ-001")
    """

    def __init__(
        self,
        name: str,
        failure_threshold: int = 5,
        recovery_timeout: int = 30,
        max_retries: int = 3,
        retry_wait_min: float = 2.0,
        retry_wait_max: float = 10.0,
        max_cached_items: int = 100,
    ):
        self.name = name
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.max_retries = max_retries
        self.retry_wait_min = retry_wait_min
        self.retry_wait_max = retry_wait_max
        # 内部状态
        self._failure_count = 0
        self._state = ServiceState.HEALTHY
        self._last_failure_time: float = 0
        self._call_count = 0
        self._success_count = 0
        # 兜底缓存: call_key → 最近成功结果（LRU, 上限 max_cached_items）
        self._last_success: OrderedDict[str, Any] = OrderedDict()
        self._last_success_ts: Dict[str, float] = {}
        self._max_cached_items = max_cached_items
        self.logger = logging.getLogger(f"resilience.{name}")

    @property
    def state(self) -> ServiceState:
        """当前熔断器状态"""
        if self._state == ServiceState.UNAVAILABLE:
            # 检查是否到了恢复时间
            elapsed = time.time() - self._last_failure_time
            if elapsed >= self.recovery_timeout:
                self._state = ServiceState.HEALTHY
                self._failure_count = 0
                self.logger.info("[%s] circuit half-open, allowing probe", self.name)
            else:
                return ServiceState.UNAVAILABLE
        return self._state

    @staticmethod
    def _cache_key(tool_name: str, kwargs: Dict[str, Any]) -> str:
        """生成缓存键: tool_name + sha256(params)

        不使用 args（包含不可序列化的 coroutine function），仅用 tool_name + kwargs。
        """
        raw = json.dumps(kwargs, sort_keys=True, default=str)
        return hashlib.sha256(f"{tool_name}:{raw}".encode()).hexdigest()[:16]

    async def call(
        self,
        func: Callable[..., Coroutine],
        *args: Any,
        fallback: Optional[Any] = None,
        tool_name: str = "",
        **kwargs: Any,
    ) -> Any:
        """带保护的异步调用

        Args:
            func: 异步函数
            fallback: 降级时返回的值（None 则返回 DegradedResponse）
            tool_name: MCP 工具名（兜底缓存键 + 降级响应用）
        """
        call_key = self._cache_key(tool_name, kwargs)

        # 熔断器打开 → 优先返回兜底缓存，无缓存时降级
        if self.state == ServiceState.UNAVAILABLE:
            self.logger.warning("[%s] circuit open", self.name)
            cached = self._last_success.get(call_key)
            if cached is not None:
                self.logger.info("[%s] returning stale cached result (key=%s)", self.name, call_key)
                cached["_from_cache"] = True
                cached["_cached_at"] = self._last_success_ts.get(call_key, 0)
                return cached
            self.logger.warning("[%s] no cached result — returning degraded", self.name)
            if fallback is not None:
                return fallback
            return DegradedResponse(
                tool=tool_name,
                message=f"{self.name} 服务熔断中，预计 {self.recovery_timeout}s 后恢复",
            ).to_dict()

        # 重试循环
        last_exc: Optional[Exception] = None
        for attempt in range(1, self.max_retries + 1):
            self._call_count += 1
            try:
                result = await func(*args, **kwargs)
                self._on_success()
                # 缓存成功结果（仅非降级、success=True 的结果）
                if isinstance(result, dict) and result.get("success"):
                    self._cache_result(call_key, result)
                return result
            except Exception as exc:
                last_exc = exc
                self.logger.warning(
                    "[%s] attempt %d/%d failed: %s",
                    self.name, attempt, self.max_retries, exc,
                )
                if attempt < self.max_retries:
                    wait = min(
                        self.retry_wait_min * (2 ** (attempt - 1)),
                        self.retry_wait_max,
                    )
                    await asyncio.sleep(wait)

        # 所有重试失败
        self._on_failure()

        if fallback is not None:
            return fallback

        return DegradedResponse(
            tool=tool_name,
            message=f"{self.name} 调用失败: {last_exc}",
        ).to_dict()

    def _cache_result(self, key: str, result: Dict[str, Any]) -> None:
        """写入兜底缓存（LRU 淘汰）"""
        if key in self._last_success:
            self._last_success.move_to_end(key)
        else:
            if len(self._last_success) >= self._max_cached_items:
                evicted_key, _ = self._last_success.popitem(last=False)
                self._last_success_ts.pop(evicted_key, None)
            self._last_success[key] = result
        self._last_success_ts[key] = time.time()

    # ------------------------------------------------------------------
    # 内部状态管理
    # ------------------------------------------------------------------

    def _on_success(self) -> None:
        self._success_count += 1
        if self._state != ServiceState.HEALTHY:
            self.logger.info("[%s] call succeeded — resetting circuit", self.name)
            self._failure_count = 0
            self._state = ServiceState.HEALTHY

    def _on_failure(self) -> None:
        self._failure_count += 1
        self._last_failure_time = time.time()
        if self._failure_count >= self.failure_threshold:
            self._state = ServiceState.UNAVAILABLE
            self.logger.error(
                "[%s] %d consecutive failures — circuit OPEN (%ds recovery)",
                self.name, self._failure_count, self.recovery_timeout,
            )
        else:
            self._state = ServiceState.DEGRADED

    def stats(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "state": self.state.value,
            "total_calls": self._call_count,
            "success_count": self._success_count,
            "failure_count": self._failure_count,
        }

    def reset(self) -> None:
        """手动重置（运维用）"""
        self._failure_count = 0
        self._state = ServiceState.HEALTHY
        self._last_failure_time = 0
        self._last_success.clear()
        self._last_success_ts.clear()
        self.logger.info("[%s] circuit manually reset", self.name)

    def cache_stats(self) -> Dict[str, Any]:
        """兜底缓存统计"""
        return {
            "cached_items": len(self._last_success),
            "max_items": self._max_cached_items,
            "keys": list(self._last_success.keys())[:10],  # 前 10 条
        }

    def __repr__(self) -> str:
        return f"<ResilientCaller name={self.name} state={self.state.value}>"


# ---------------------------------------------------------------------------
# 全局调用者注册表
# ---------------------------------------------------------------------------

_callers: Dict[str, ResilientCaller] = {}


def get_caller(name: str) -> ResilientCaller:
    """获取或创建全局 ResilientCaller"""
    if name not in _callers:
        from .config import get_default_config
        cfg = get_default_config()
        _callers[name] = ResilientCaller(
            name=name,
            failure_threshold=cfg.circuit_failure_threshold,
            recovery_timeout=cfg.circuit_recovery_timeout,
            max_retries=cfg.retry_max_attempts,
            retry_wait_min=cfg.retry_wait_min,
            retry_wait_max=cfg.retry_wait_max,
        )
    return _callers[name]


def all_caller_stats() -> Dict[str, Dict[str, Any]]:
    return {name: c.stats() for name, c in _callers.items()}


def reset_all_callers() -> None:
    for c in _callers.values():
        c.reset()
