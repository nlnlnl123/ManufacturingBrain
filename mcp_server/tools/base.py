"""MCP 工具基础类与上下文

每个 MCP 工具继承 ``BaseTool``，统一获得：
- 缓存访问
- 熔断保护
- 标准异常处理
- 结构化响应格式

重构后：ToolContext 直接注入 db.timescaledb 和 db.neo4j 模块，
不再依赖 adapter 层或 mfgbrain_client。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import time

import structlog
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from ..cache import RedisCache, get_cache
from ..resilience import ResilientCaller, get_caller, DegradedResponse, ServiceState

from mfgbrain.semantic_cache import get_semantic_cache_config, get_embedder
from mfgbrain.semantic_cache.store import SemanticCacheStore

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# 公共工具函数
# ---------------------------------------------------------------------------

def parse_datetime(value: Optional[str]) -> Optional[datetime]:
    """将 ISO 格式字符串解析为 datetime，失败时返回 None"""
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except Exception:
        try:
            return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
        except Exception:
            return None


def format_item(obj: Any) -> Dict[str, Any]:
    """将 dataclass / Pydantic model / dict / 原始对象转为 dict"""
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "__dataclass_fields__"):
        from dataclasses import asdict
        return asdict(obj)
    if isinstance(obj, dict):
        return obj
    return {"raw": str(obj)}


# ---------------------------------------------------------------------------
# 工具上下文（DI 容器）
# ---------------------------------------------------------------------------

_semantic_cache_cfg = get_semantic_cache_config()
_semantic_cache_dsn = os.getenv(
    "SEMANTIC_CACHE_DSN",
    "postgresql://postgres:devpassword@localhost:5432/manufacturing",
)


def _get_semantic_cache_store() -> Optional[SemanticCacheStore]:
    if not _semantic_cache_cfg.enabled:
        return None
    try:
        embedder = get_embedder(_semantic_cache_cfg)
        return SemanticCacheStore(
            dsn=_semantic_cache_dsn,
            embedder=embedder,
            answer_threshold=_semantic_cache_cfg.answer_threshold,
            tool_threshold=_semantic_cache_cfg.tool_threshold,
        )
    except Exception as exc:
        logger.warning("semantic cache store init failed: %s", exc)
        return None


@dataclass
class ToolContext:
    """注入给所有工具的共享依赖

    重构后：直接引用 db 模块，不再使用 adapter 层。
    """

    cache: RedisCache = field(default_factory=get_cache)
    semantic_cache: Optional[SemanticCacheStore] = field(default_factory=_get_semantic_cache_store)
    cache_disabled: bool = field(default=False)  # 全局缓存开关，由环境变量 MCP_DISABLE_CACHE 控制

    def get_resilient_caller(self, name: str) -> ResilientCaller:
        return get_caller(name)

    @property
    def tsdb(self):
        """TimescaleDB 查询接口（延迟导入）"""
        from ..db import timescaledb
        return timescaledb

    @property
    def neo4j(self):
        """Neo4j 查询接口（延迟导入）"""
        from ..db import neo4j
        return neo4j


# ---------------------------------------------------------------------------
# 工具基类
# ---------------------------------------------------------------------------

class BaseTool:
    """所有 MCP 工具的基类

    子类需实现 ``_execute()`` 方法。
    """

    TOOL_NAME: str = ""
    CACHE_TTL_ATTR: str = "cache_ttl_default"

    def __init__(self, ctx: ToolContext):
        self.ctx = ctx
        self.logger = structlog.get_logger(f"tool.{self.TOOL_NAME}")

    def _get_cache_ttl(self) -> int:
        from ..config import get_default_config
        cfg = get_default_config()
        return getattr(cfg, self.CACHE_TTL_ATTR, cfg.cache_ttl_default)

    async def _invoke_execute(self, **params: Any) -> Dict[str, Any]:
        """调用子类 _execute；始终放到线程池执行，避免阻塞事件循环

        坑：所有工具的 _execute 都是 async def，但内部调用了同步 DB 查询
        （psycopg2 / neo4j 同步驱动）。如果直接在 asyncio 事件循环中 await，
        同步 I/O 会堵塞整个事件循环，导致 caller.call() 的
        asyncio.wait_for(timeout=30) 超时永不触发 → 工具调用闷死。
        因此即使 _execute 是 async，也要移到独立线程中运行。
        """
        import functools

        if inspect.iscoroutinefunction(self._execute):
            # 异步 + 内部同步 DB → 在独立线程中创建新事件循环运行
            return await asyncio.to_thread(
                functools.partial(self._run_execute_in_thread, **params),
            )
        # 同步 _execute → 直接放到线程池
        return await asyncio.to_thread(
            functools.partial(self._execute, **params),
        )

    def _run_execute_in_thread(self, **params: Any) -> Dict[str, Any]:
        """在独立线程中运行异步 _execute，避免同步 DB 阻塞主事件循环。"""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(self._execute(**params))
        finally:
            loop.close()

    async def execute(self, **params: Any) -> Dict[str, Any]:
        """统一入口：L1 Query 缓存(入口查询拦截) → L2 Redis 精准缓存(精确 key 命中) → L3 Redis 语义缓存(Embedding 近似命中) → 熔断保护 → 执行 → 写回 L2+L3"""
        # 写操作工具禁用缓存，避免重复提交或缓存拦截写请求
        if self.CACHE_TTL_ATTR is None:
            caller = self.ctx.get_resilient_caller(self.TOOL_NAME)
            return await caller.call(
                self._invoke_execute,
                tool_name=self.TOOL_NAME,
                **params,
            )

        # 全局缓存禁用（评测时设置 MCP_DISABLE_CACHE=true），跳过 L1/L2 查询和写回，直接真实执行
        if self.ctx.cache_disabled:
            caller = self.ctx.get_resilient_caller(self.TOOL_NAME)
            return await caller.call(
                self._invoke_execute,
                tool_name=self.TOOL_NAME,
                **params,
            )

        # L1) 精确缓存命中
        cached = self.ctx.cache.get(self.TOOL_NAME, params)
        if cached is not None:
            self.logger.debug("[%s] cache hit", self.TOOL_NAME)
            return cached

        # L2) 语义缓存命中
        if self.ctx.semantic_cache:
            semantic = await self.ctx.semantic_cache.get_tool_result(
                tool_name=self.TOOL_NAME,
                params=params,
            )
            if semantic is not None:
                self.logger.debug("[%s] semantic cache hit", self.TOOL_NAME)
                return semantic.result

        # 3) 熔断保护调用
        caller = self.ctx.get_resilient_caller(self.TOOL_NAME)
        result = await caller.call(
            self._invoke_execute,
            tool_name=self.TOOL_NAME,
            **params,
        )

        # 4) 如果返回的不是降级响应，写入 L1 + L2 缓存
        if isinstance(result, dict) and result.get("state") != ServiceState.DEGRADED.value:
            self.ctx.cache.set(
                self.TOOL_NAME, params, result, ttl=self._get_cache_ttl()
            )
            if self.ctx.semantic_cache:
                await self.ctx.semantic_cache.set_tool_result(
                    tool_name=self.TOOL_NAME,
                    params=params,
                    result=result,
                    ttl=timedelta(seconds=self._get_cache_ttl()),
                )

        return result

    async def _execute(self, **params: Any) -> Dict[str, Any]:
        """子类实现具体业务逻辑"""
        raise NotImplementedError

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} tool={self.TOOL_NAME}>"


# ---------------------------------------------------------------------------
# 标准响应构造
# ---------------------------------------------------------------------------

def success_response(data: Any, tool: str = "", **extra: Any) -> Dict[str, Any]:
    """构造成功响应"""
    resp = {
        "success": True,
        "tool": tool,
        "timestamp": time.time(),
        "data": data,
    }
    resp.update(extra)
    return resp


def error_response(message: str, tool: str = "", hint: str = "") -> Dict[str, Any]:
    """构造错误响应"""
    resp: Dict[str, Any] = {
        "success": False,
        "tool": tool,
        "timestamp": time.time(),
        "error": message,
    }
    if hint:
        resp["hint"] = hint
    return resp


# ---------------------------------------------------------------------------
# 结果体积控制
# ---------------------------------------------------------------------------
# Hermes 框架（run_agent / hermes_tools 包，运行于 hermes-agent-dev 容器内）
# 会在「单条工具结果 > 100,000 字符」时把结果落盘到 /tmp/hermes-results/{id}.txt，
# 上下文只保留一个文件路径引用。Agent 若没有文件类工具就无法读取、从而答不出结论，
# 即使有文件工具（execute_code/read_file）也会陷入「落盘→回读」的循环卡死。
#
# 因此 MCP 侧必须把每条返回结果压到阈值以内，让框架不落盘、数据完整内联。
# 这里留 10% 余量，作为单条结果体内联字符预算。可通过环境变量覆盖。
RESULT_CHAR_BUDGET = int(os.getenv("MCP_RESULT_CHAR_BUDGET", "90000"))

# 为截断说明预留字符，确保列表被截断时引导注记一定能附上（否则 Agent 拿到静默截断
# 的数据却无收敛提示，会反复重发相同宽泛查询 → 循环直到 max_turns）。
NOTE_RESERVE = 240


def _result_size(obj: Any) -> int:
    """估算 json 序列化后的字符数"""
    try:
        return len(json.dumps(obj, ensure_ascii=False, default=str))
    except Exception:
        return len(str(obj))


def _truncate_str(s: str, budget: int) -> str:
    # 截断到 budget（留出 120 字符给末尾说明），注意调用方 json.dumps 会二次编码，
    # 顶层裸字符串场景由 truncate_to_budget 额外留余量。
    # 余量随 budget 成比例且绝不超过 budget 本身：递归时子预算可能很小，
    # 若固定减 2000 会把短字符串（如 pattern_id）误判为超长而整体清空。
    reserve = min(2000, max(0, budget // 2))
    if len(s) <= budget - reserve:
        return s
    keep = max(0, budget - reserve)
    return s[:keep] + f"\n…[内容过长已截断：原文 {len(s)} 字符，仅保留前 {keep} 字符]"


def _truncation_guidance(reduced_keys, budget: int, overall: bool = False) -> str:
    """生成"数据被压缩"的自然语言引导，提示 Agent 基于已有数据作答。"""
    if overall:
        return (
            f"结果整体超过 {budget} 字符，已压缩。原始成员: {list(reduced_keys)}。"
            f"请基于已展示的数据（特别是 *_summary 摘要字段）作答，不要重试或换参数重查。"
        )
    return (
        f"以下成员因体积超限被压缩: {list(reduced_keys)}。"
        f"请基于已展示的数据（特别是 *_summary 摘要字段）作答，不要重试或换参数重查。"
        f"如用户需要更完整的信息，可在回复中建议用户缩小查询范围。"
    )


_ID_KEYS = (
    "pattern_id", "fault_pattern_id", "id", "_id", "code", "alarm_code",
    "equipment_id", "part_id", "workorder_id", "metric_id", "sensor_type",
    "name",
)


def _identify_item(item: Any) -> Optional[str]:
    """从列表项中提取一个简短标识，确保截断后关键 ID 仍可见。

    优先匹配显式标识字段（pattern_id / id / code …），其次对字符串/标量直接取值。
    无可用标识时返回 None（避免对 sensor 读数这类无 id 的列表注入噪声）。
    """
    if isinstance(item, dict):
        for key in _ID_KEYS:
            v = item.get(key)
            if v not in (None, ""):
                return f"{key}={v}"
        return None
    if isinstance(item, str):
        return item if len(item) <= 50 else item[:50] + "…"
    if isinstance(item, (int, float, bool)):
        return str(item)
    return None


def _truncate_list(lst: list, budget: int) -> list:
    """压缩列表：先递归压缩每个元素，再按预算从头保留若干项，超出部分丢弃并附引导注记。

    关键增强（防「静默截断→关键 ID 丢失」）：列表被截断时，注记**汇总所有原始项的标识**
    （pattern_id / id / code …），确保即使完整明细被丢弃，Agent 仍能看到关键 ID，
    不会因"拿到截断数据却看不到 ID"而误报"工具未返回 ID / 数据被截断"。

    同时为末尾说明预留 ``NOTE_RESERVE`` 空间，确保一旦截断就**一定能**附上
    行动导向提示，避免 Agent 因看不到提示而反复重发相同宽泛查询、直到 max_turns 才停的隐蔽循环。
    """
    shrunk = [truncate_to_budget(item, budget) for item in lst]
    kept: list = []
    used = 2
    for item in shrunk:
        sc = _result_size(item)
        # 预留 NOTE_RESERVE 给末尾说明，保证截断时引导注记有空间
        if used + sc + NOTE_RESERVE > budget and kept:
            break
        kept.append(item)
        used += sc
    if len(kept) < len(shrunk):
        # 收集所有原始项的标识（去重、上限 50），即使 0 项被保留也能看到完整 ID 集合
        ids: list = []
        seen: set = set()
        for item in lst:
            rid = _identify_item(item)
            if rid and rid not in seen:
                seen.add(rid)
                ids.append(rid)
                if len(ids) >= 50:
                    break
        ids_str = str(ids) if ids else "（列表项无可用标识）"
        dropped = len(shrunk) - len(kept)
        note = (
            f"__truncated__: 列表原始 {len(shrunk)} 项，因单条结果体积上限仅展示前 "
            f"{len(kept)} 项，并非完整数据。已折叠 {dropped} 项，其标识: {ids_str}。"
            f"如需完整明细请用更精确参数（如具体 id/分页）缩小范围，不要重复相同查询。"
        )
        if used + len(note) + 10 <= budget:
            kept.append(note)
        else:
            # 极端情况：连预留空间都不够，丢最后一项也要把引导注记带上，杜绝静默截断
            kept = kept[:-1]
            kept.append(note)
    return kept


def _truncate_dict(d: dict, budget: int) -> dict:
    """压缩字典：先递归压缩各 value；若仍超预算，water-filling 逐轮缩减，
    始终保持为 dict 结构（绝不退化为裸字符串，否则经 json.dumps 二次编码会超出预算）。

    water-filling 策略：**每轮只对当前体积最大的成员，按其原始值 d[k] 减半派生**
    （不复压已压缩结果，避免数据叠加损坏）。只压最大的成员，小成员（如故障模式
    列表 fault_patterns）能保持原始完整，从而关键 ID（FP 编号等）不会因比例分配
    被挤到极小预算而丢失。
    """
    first_pass = {k: truncate_to_budget(v, budget) for k, v in d.items()}
    if _result_size(first_pass) <= budget:
        return first_pass

    # 从首次压缩结果出发；记录每个成员当前分配的子预算（初始为完整 budget）
    work = {k: v for k, v in first_pass.items()}
    alloc = {k: budget for k in d}
    reduced: list = []
    for _ in range(200):
        total = _result_size(work)
        if total <= budget:
            break
        # 选当前最大成员，将其子预算减半（从原始 d[k] 重新派生，不复压）
        biggest = max(d, key=lambda k: _result_size(work[k]))
        alloc[biggest] = max(50, alloc[biggest] // 2)
        new_v = truncate_to_budget(d[biggest], alloc[biggest])
        if _result_size(new_v) < _result_size(work[biggest]) and biggest not in reduced:
            reduced.append(biggest)
        work[biggest] = new_v

    # 终极兜底：返回带摘要的 dict（仍是 dict，绝不返回裸字符串）
    if _result_size(work) <= budget:
        # 显式标注哪些成员被压缩，让 Agent 知道数据不全、应缩小查询而非重复重查
        if reduced:
            work["__truncation_note__"] = _truncation_guidance(reduced, budget)
        return work
    return {
        "__truncated__": True,
        "note": _truncation_guidance(list(d.keys()), budget, overall=True),
    }


def truncate_to_budget(obj: Any, budget: int = RESULT_CHAR_BUDGET) -> Any:
    """递归压缩 obj，确保 ``json.dumps(obj, ensure_ascii=False, default=str)`` 不超过 budget。

    关键约束：对于 dict / list 输入，**始终返回同类型结构**（仅缩减成员），绝不退化为
    裸字符串——否则调用方 ``json.dumps`` 会二次编码（转义引号）导致体积膨胀并超出预算，
    进而触发 Hermes 框架的 100K 落盘。

    策略：
    - str：超过预算则截断（顶层字符串场景，留 2k 余量防转义膨胀）。
    - list：递归压缩元素后按预算从头保留若干项，超出的丢弃并附 ``__truncated__`` 说明。
    - dict：递归压缩各 value；若仍超预算，逐轮减半最大的 list/str/dict 成员直至达标。

    该函数在工具返回给框架的「序列化前」调用，缓存层仍保存完整结果，不受影响。
    """
    if isinstance(obj, str):
        # 余量（预防 json.dumps 转义膨胀）由 _truncate_str 内部按比例处理，
        # 这里直接传 budget，避免对递归小预算重复扣减导致短字符串被清空
        return _truncate_str(obj, budget)
    if isinstance(obj, (int, float, bool, type(None))):
        return obj
    if isinstance(obj, list):
        return _truncate_list(obj, budget)
    if isinstance(obj, dict):
        return _truncate_dict(obj, budget)
    # tuple / set 等其他类型
    return _truncate_str(str(obj), budget)
