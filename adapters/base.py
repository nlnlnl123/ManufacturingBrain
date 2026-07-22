"""Adapter 抽象基类

定义所有数据源 Adapter 的统一接口，支持：
- 同步/异步连接管理
- 熔断器模式
- 重试机制
- Mock/Real 模式切换
"""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, AsyncIterator, Dict, List, Optional

from circuitbreaker import circuit
from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception_type,
)

logger = logging.getLogger(__name__)


class AdapterMode(str, Enum):
    """Adapter 运行模式"""
    MOCK = "mock"          # Mock 数据源（开发/测试）
    REAL = "real"          # 真实数据源（生产）
    HYBRID = "hybrid"      # 混合（部分 mock + 部分 real）


@dataclass
class ConnectionConfig:
    """数据源连接配置"""
    host: str = "localhost"
    port: int = 0
    username: Optional[str] = None
    password: Optional[str] = None
    database: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)

    def get(self, key: str, default: Any = None) -> Any:
        """获取扩展配置"""
        return self.extra.get(key, default)


class AdapterError(Exception):
    """Adapter 通用异常"""
    pass


class ConnectionError_(AdapterError):
    """连接失败"""
    pass


class QueryError_(AdapterError):
    """查询失败"""
    pass


class BaseAdapter(ABC):
    """所有数据源 Adapter 的抽象基类

    子类必须实现：
    - connect() / disconnect(): 连接管理
    - health_check(): 健康检查
    - 具体的数据读取方法
    """

    def __init__(
        self,
        name: str,
        config: ConnectionConfig,
        mode: AdapterMode = AdapterMode.MOCK,
        timeout: float = 30.0,
    ):
        self.name = name
        self.config = config
        self.mode = mode
        self.timeout = timeout
        self._connected = False
        self._lock = asyncio.Lock()
        self.logger = logging.getLogger(f"adapter.{name}")

    @property
    def is_connected(self) -> bool:
        return self._connected

    @abstractmethod
    async def connect(self) -> None:
        """建立连接"""
        pass

    @abstractmethod
    async def disconnect(self) -> None:
        """断开连接"""
        pass

    @abstractmethod
    async def health_check(self) -> Dict[str, Any]:
        """健康检查

        Returns:
            {"status": "healthy"|"unhealthy", "latency_ms": float, "details": dict}
        """
        pass

    async def ensure_connected(self) -> None:
        """确保连接已建立"""
        if not self._connected:
            async with self._lock:
                if not self._connected:
                    await self.connect()
                    self._connected = True
                    self.logger.info(f"[{self.name}] connected in {self.mode.value} mode")

    @circuit(failure_threshold=5, recovery_timeout=30, expected_exception=AdapterError)
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type((ConnectionError_, QueryError_)),
        reraise=True,
    )
    async def execute_with_protection(self, coro_func, *args, **kwargs):
        """带熔断和重试的执行包装"""
        await self.ensure_connected()
        try:
            return await coro_func(*args, **kwargs)
        except (ConnectionError_, QueryError_) as e:
            self.logger.warning(f"[{self.name}] execute failed: {e}")
            raise

    @asynccontextmanager
    async def session(self) -> AsyncIterator["BaseAdapter"]:
        """上下文管理器：自动连接/断开"""
        await self.ensure_connected()
        try:
            yield self
        finally:
            # 不主动断开，保持连接池复用
            pass

    async def close(self) -> None:
        """主动关闭连接"""
        if self._connected:
            await self.disconnect()
            self._connected = False
            self.logger.info(f"[{self.name}] disconnected")

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} name={self.name} mode={self.mode.value} connected={self._connected}>"
