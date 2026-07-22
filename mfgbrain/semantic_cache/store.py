"""pgvector 语义缓存存储层"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any, AsyncGenerator, Dict, Optional

import psycopg2
from psycopg2.extras import RealDictCursor
from psycopg2.pool import ThreadedConnectionPool

from .config import SemanticCacheConfig
from .embedder import Embedder, INSTRUCTION_QUERY
# metrics 模块可选：缺失时用 no-op 占位，不影响核心缓存逻辑
try:
    from .metrics import semantic_cache_embedding_latency
except ImportError:

    class _NoopTimer:
        def time(self) -> "_NoopTimerCtx":
            return type("ctx", (), {"__enter__": lambda s: s, "__exit__": lambda *a: None})()

    semantic_cache_embedding_latency = _NoopTimer()
from .models import CachedAnswer, CachedToolResult
from .utils import extract_equipment_id

logger = logging.getLogger(__name__)

# 场景 -> TTL 规则（用于 set_answer 时选择更合适的 TTL）
# 技能建议：按任务类型隔离缓存，各自设定 TTL + threshold
SCENARIO_TTL_MAP = {
    "equipment_status": timedelta(minutes=3),     # 设备状态变化最快
    "overheat": timedelta(hours=2),                # 过热诊断
    "vibration": timedelta(hours=2),               # 振动诊断
    "pressure": timedelta(hours=2),                # 压力诊断
    "fault_diagnosis": timedelta(hours=1),         # 通用故障诊断
    "quality_analysis": timedelta(hours=2),        # 质量分析
    "workorder": timedelta(minutes=10),            # 工单状态变化快
    "spare_part": timedelta(hours=24),             # 备件信息相对稳定
    "report": timedelta(hours=1),                  # 报告
    "ambiguous_intent": timedelta(hours=1),        # 模糊意图
    "complex_task": timedelta(minutes=30),         # 复杂任务依赖多个子步骤
}

# 按场景隔离 similarity threshold（技能建议：不同任务类型使用不同的相似度阈值）
SCENARIO_THRESHOLD_MAP = {
    "equipment_status": 0.88,       # 状态查询要求精准匹配
    "overheat": 0.90,               # 诊断类要求更精确
    "vibration": 0.90,
    "pressure": 0.90,
    "fault_diagnosis": 0.85,        # 通用诊断稍宽松
    "quality_analysis": 0.83,
    "workorder": 0.92,              # 工单精确度最高（不同工单号结果不同）
    "spare_part": 0.85,
    "report": 0.80,                 # 报告相似结果可用
    "ambiguous_intent": 0.80,       # 模糊意图更广泛
    "complex_task": 0.85,
}

# 问题标准化时移除的语气词/修饰词
_QUERY_FILLERS = (
    "帮我", "请", "一下", "查询", "查一下", "查看", "看看", "告诉我",
    "请问", "能否", "能不能", "麻烦", "给我"
)


class SemanticCacheStore:
    def __init__(
        self,
        dsn: str,
        embedder: Embedder,
        answer_threshold: float = 0.85,
        tool_threshold: float = 0.82,
        config: Optional[SemanticCacheConfig] = None,
        min_pool_size: int = 2,
        max_pool_size: int = 10,
    ):
        self.dsn = dsn
        self.embedder = embedder
        self.answer_threshold = answer_threshold
        self.tool_threshold = tool_threshold
        self.config = config or SemanticCacheConfig()
        self._pool: Optional[ThreadedConnectionPool] = None
        self._min_pool_size = min_pool_size
        self._max_pool_size = max_pool_size
        self._pool_lock = asyncio.Lock()

    async def _ensure_pool(self) -> ThreadedConnectionPool:
        if self._pool is not None:
            return self._pool
        async with self._pool_lock:
            if self._pool is not None:
                return self._pool
            loop = asyncio.get_running_loop()
            self._pool = await loop.run_in_executor(
                None,
                lambda: ThreadedConnectionPool(
                    minconn=self._min_pool_size,
                    maxconn=self._max_pool_size,
                    dsn=self.dsn,
                ),
            )
            logger.info("semantic cache connection pool created (min=%d, max=%d)",
                        self._min_pool_size, self._max_pool_size)
            return self._pool

    @asynccontextmanager
    async def _pooled_conn(self) -> AsyncGenerator:
        """异步从连接池借用并自动归还连接"""
        pool = await self._ensure_pool()
        loop = asyncio.get_running_loop()
        conn = await loop.run_in_executor(None, pool.getconn)
        try:
            yield conn
        finally:
            await loop.run_in_executor(None, pool.putconn, conn)

    @staticmethod
    def _normalize_question(question: str) -> str:
        """标准化问题文本：去语气词、统一设备 ID 前缀，提高语义缓存命中率"""
        q = question.strip().strip("？?。.")
        for filler in _QUERY_FILLERS:
            q = q.replace(filler, "")
        # 统一设备 ID 前缀：EQ-001 / A-03-001 -> 设备EQ-001 / 设备A-03-001
        eq_id = extract_equipment_id(q)
        if eq_id and f"设备{eq_id}" not in q:
            q = q.replace(eq_id, f"设备{eq_id}", 1)
        # 合并连续空格并去除首尾空格
        q = re.sub(r"\s+", " ", q).strip()
        return q

    async def get_answer(
        self,
        question: str,
        equipment_id: Optional[str] = None,
        scenario: Optional[str] = None,
        top_k: int = 3,
    ) -> Optional[CachedAnswer]:
        question = self._normalize_question(question)
        try:
            with semantic_cache_embedding_latency.time():
                embedding = await self.embedder.encode(question, INSTRUCTION_QUERY)
        except Exception:
            return None

        try:
            async with self._pooled_conn() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT id, question, answer, equipment_id, scenario,
                               hit_count, created_at, expires_at,
                               1 - (question_embedding <=> %s::vector) AS similarity
                        FROM semantic_cache_answers
                        WHERE expires_at > NOW()
                          AND (%s::varchar IS NULL OR equipment_id = %s::varchar)
                          AND (%s::varchar IS NULL OR scenario = %s::varchar)
                        ORDER BY question_embedding <=> %s::vector
                        LIMIT %s
                        """,
                        (
                            json.dumps(embedding),
                            equipment_id,
                            equipment_id,
                            scenario,
                            scenario,
                            json.dumps(embedding),
                            top_k,
                        ),
                    )
                    rows = cur.fetchall()
                    # 按场景使用不同相似度阈值（技能建议：cache per task type 独立 threshold）
                    threshold = SCENARIO_THRESHOLD_MAP.get(scenario, self.answer_threshold)
                    for row in rows:
                        if row["similarity"] >= threshold:
                            if equipment_id and equipment_id not in row["answer"]:
                                continue
                            cur.execute(
                                "UPDATE semantic_cache_answers SET hit_count = hit_count + 1, last_hit_at = NOW() WHERE id = %s",
                                (row["id"],),
                            )
                            conn.commit()
                            return CachedAnswer(
                                id=row["id"],
                                question=row["question"],
                                answer=row["answer"],
                                equipment_id=row["equipment_id"],
                                scenario=row["scenario"],
                                similarity=row["similarity"],
                                hit_count=row["hit_count"] + 1,
                                created_at=row["created_at"],
                                expires_at=row["expires_at"],
                            )
                    return None
        except Exception as exc:
            logger.warning("get_answer failed: %s", exc)
            return None

    def _answer_ttl(self, scenario: Optional[str]) -> timedelta:
        """根据场景和配置选择 TTL"""
        if scenario in SCENARIO_TTL_MAP:
            return SCENARIO_TTL_MAP[scenario]
        return timedelta(seconds=self.config.answer_ttl_seconds)

    async def set_answer(
        self,
        question: str,
        answer: str,
        equipment_id: Optional[str] = None,
        scenario: Optional[str] = None,
        ttl: Optional[timedelta] = None,
    ) -> None:
        question = self._normalize_question(question)
        ttl = ttl or self._answer_ttl(scenario)
        try:
            with semantic_cache_embedding_latency.time():
                embedding = await self.embedder.encode(question, INSTRUCTION_QUERY)
        except Exception:
            return

        try:
            async with self._pooled_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO semantic_cache_answers
                            (question, question_embedding, answer, equipment_id, scenario, expires_at)
                        VALUES (%s, %s::vector, %s, %s, %s, %s)
                        """,
                        (
                            question,
                            json.dumps(embedding),
                            answer,
                            equipment_id,
                            scenario,
                            datetime.now() + ttl,
                        ),
                    )
                    conn.commit()
        except Exception as exc:
            logger.warning("set_answer failed: %s", exc)

    async def get_tool_result(
        self,
        tool_name: str,
        params: Dict[str, Any],
        threshold: Optional[float] = None,
        top_k: int = 3,
    ) -> Optional[CachedToolResult]:
        threshold = threshold or self.tool_threshold
        params_text = json.dumps(params, sort_keys=True, default=str)
        try:
            with semantic_cache_embedding_latency.time():
                embedding = await self.embedder.encode(params_text)
        except Exception:
            return None

        try:
            async with self._pooled_conn() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT id, tool_name, params, result, hit_count,
                               created_at, expires_at,
                               1 - (params_embedding <=> %s::vector) AS similarity
                        FROM semantic_cache_tool_results
                        WHERE tool_name = %s
                          AND expires_at > NOW()
                          AND (%s::varchar IS NULL OR equipment_id = %s::varchar)
                        ORDER BY params_embedding <=> %s::vector
                        LIMIT %s
                        """,
                        (
                            json.dumps(embedding),
                            tool_name,
                            params.get("equipment_id"),
                            params.get("equipment_id"),
                            json.dumps(embedding),
                            top_k,
                        ),
                    )
                    rows = cur.fetchall()
                    for row in rows:
                        if row["similarity"] >= threshold:
                            cur.execute(
                                "UPDATE semantic_cache_tool_results SET hit_count = hit_count + 1, last_hit_at = NOW() WHERE id = %s",
                                (row["id"],),
                            )
                            conn.commit()
                            return CachedToolResult(
                                id=row["id"],
                                tool_name=row["tool_name"],
                                params=row["params"],
                                result=row["result"],
                                similarity=row["similarity"],
                                hit_count=row["hit_count"] + 1,
                                created_at=row["created_at"],
                                expires_at=row["expires_at"],
                            )
                    return None
        except Exception as exc:
            logger.warning("get_tool_result failed: %s", exc)
            return None

    async def set_tool_result(
        self,
        tool_name: str,
        params: Dict[str, Any],
        result: Dict[str, Any],
        ttl: Optional[timedelta] = None,
    ) -> None:
        ttl = ttl or timedelta(seconds=self.config.tool_result_ttl_seconds)
        params_text = json.dumps(params, sort_keys=True, default=str)
        # 稳定哈希：相同 tool + 相同参数 => 同一哈希，用于幂等写入（ON CONFLICT 防重复行）
        params_hash = hashlib.sha256(params_text.encode("utf-8")).hexdigest()
        try:
            with semantic_cache_embedding_latency.time():
                embedding = await self.embedder.encode(params_text)
        except Exception:
            return

        try:
            async with self._pooled_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO semantic_cache_tool_results
                            (tool_name, params_hash, params, params_embedding, result, ttl_seconds, expires_at)
                        VALUES (%s, %s, %s, %s::vector, %s, %s, %s)
                        ON CONFLICT (tool_name, params_hash) DO UPDATE SET
                            params = EXCLUDED.params,
                            params_embedding = EXCLUDED.params_embedding,
                            result = EXCLUDED.result,
                            ttl_seconds = EXCLUDED.ttl_seconds,
                            expires_at = EXCLUDED.expires_at
                        """,
                        (
                            tool_name,
                            params_hash,
                            json.dumps(params),
                            json.dumps(embedding),
                            json.dumps(result, default=str),
                            int(ttl.total_seconds()),
                            datetime.now() + ttl,
                        ),
                    )
                    conn.commit()
        except Exception as exc:
            logger.warning("set_tool_result failed: %s", exc)

    async def invalidate(
        self,
        scope: str,
        target: Optional[str] = None,
    ) -> None:
        try:
            async with self._pooled_conn() as conn:
                with conn.cursor() as cur:
                    if scope == "all":
                        cur.execute("DELETE FROM semantic_cache_answers")
                        cur.execute("DELETE FROM semantic_cache_tool_results")
                    elif scope == "equipment":
                        cur.execute(
                            "DELETE FROM semantic_cache_answers WHERE equipment_id = %s",
                            (target,),
                        )
                        cur.execute(
                            "DELETE FROM semantic_cache_tool_results WHERE params->>'equipment_id' = %s",
                            (target,),
                        )
                    elif scope == "scenario":
                        cur.execute(
                            "DELETE FROM semantic_cache_answers WHERE scenario = %s",
                            (target,),
                        )
                    elif scope == "tool":
                        cur.execute(
                            "DELETE FROM semantic_cache_tool_results WHERE tool_name = %s",
                            (target,),
                        )
                    conn.commit()
        except Exception as exc:
            logger.warning("invalidate failed: %s", exc)

    async def clean_expired(self) -> int:
        """清理已过期的缓存条目，防止表膨胀

        技能建议：语义缓存应有主动 GC 策略（类似 Redis 的主动过期）
        """
        try:
            async with self._pooled_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM semantic_cache_answers WHERE expires_at < NOW()")
                    deleted_answers = cur.rowcount
                    cur.execute("DELETE FROM semantic_cache_tool_results WHERE expires_at < NOW()")
                    deleted_tool = cur.rowcount
                    conn.commit()
                    total = deleted_answers + deleted_tool
                    if total > 0:
                        logger.info("cleaned %d expired cache entries (answers=%d, tools=%d)",
                                    total, deleted_answers, deleted_tool)
                    return total
        except Exception as exc:
            logger.warning("clean_expired failed: %s", exc)
            return 0

    async def get_stats(self) -> dict:
        """返回语义缓存统计信息（命中数、条目数、过期数）

        技能建议：监控命中率是缓存优化的基础
        """
        try:
            async with self._pooled_conn() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        "SELECT COUNT(*) AS total, "
                        "COALESCE(SUM(hit_count), 0) AS total_hits, "
                        "COUNT(*) FILTER (WHERE expires_at < NOW()) AS expired_count "
                        "FROM semantic_cache_answers"
                    )
                    answers = dict(cur.fetchone())
                    cur.execute(
                        "SELECT COUNT(*) AS total, "
                        "COALESCE(SUM(hit_count), 0) AS total_hits, "
                        "COUNT(*) FILTER (WHERE expires_at < NOW()) AS expired_count "
                        "FROM semantic_cache_tool_results"
                    )
                    tools = dict(cur.fetchone())
            return {
                "answers_total": answers["total"],
                "answers_total_hits": answers["total_hits"],
                "answers_expired": answers["expired_count"],
                "tools_total": tools["total"],
                "tools_total_hits": tools["total_hits"],
                "tools_expired": tools["expired_count"],
            }
        except Exception:
            return {}

    async def close(self) -> None:
        if self._pool is not None:
            pool = self._pool
            self._pool = None
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, pool.closeall)
