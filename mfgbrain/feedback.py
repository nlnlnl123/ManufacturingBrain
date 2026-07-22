"""MfgBrain 反馈闭环

收到用户对诊断结果的反馈后，动态调整故障模式的置信度，使系统具备自我进化能力。

更新规则（指数加权移动平均的简化版）::

    if accepted (用户确认命中):
        new_conf = old_conf + lr * (1.0 - old_conf)
    else (用户标记误判):
        # 如果用户提供了实际命中的模式
        #   -> 提升正确模式（加倍），降低错误模式
        # 否则:
        new_conf = old_conf - lr * (old_conf - floor)

    # 限制在 [floor, ceiling] 范围内
    new_conf = clamp(new_conf, floor, ceiling)

并提供``decay_stale_patterns``: 长期未被命中的模式按时间衰减，避免冷数据长期霸榜。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from .config import MfgBrainConfig, get_default_config
from .repository import GraphRepository
from .schema import GraphSchema

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 数据类
# ---------------------------------------------------------------------------

@dataclass
class FeedbackSignal:
    """一条用户反馈

    语义约束:
    - accepted=True  → 确认 pattern_id 命中，actual_pattern_id 必须为空
    - accepted=False → 标记 pattern_id 误判，actual_pattern_id 可选标注真实模式
    """
    pattern_id: str
    accepted: bool  # True=确认命中, False=误判
    actual_pattern_id: Optional[str] = None  # 仅误判时使用：用户标注的真实模式
    note: Optional[str] = None  # 用户备注
    operator: Optional[str] = None  # 反馈人

    def __post_init__(self):
        if self.accepted and self.actual_pattern_id:
            raise ValueError(
                "accepted=True 时不应提供 actual_pattern_id："
                "确认命中与标注真实模式互斥"
            )


@dataclass
class FeedbackResult:
    """单次反馈的应用结果"""
    changes: Dict[str, Dict[str, float]] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return len(self.changes)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "changes": self.changes,
            "total": self.total,
        }


# ---------------------------------------------------------------------------
# FeedbackLoop
# ---------------------------------------------------------------------------

class FeedbackLoop:
    """反馈闭环控制器

    用法::

        loop = FeedbackLoop(repo)
        result = loop.apply_feedback(FeedbackSignal(
            pattern_id="PATTERN_001",
            accepted=True,
            operator="zhangsan",
        ))
    """

    def __init__(
        self,
        repo: GraphRepository,
        config: Optional[MfgBrainConfig] = None,
    ):
        self.repo = repo
        self.config = config or get_default_config()

    # -----------------------------------------------------------------------
    # 应用反馈
    # -----------------------------------------------------------------------

    def apply_feedback(self, signal: FeedbackSignal) -> FeedbackResult:
        result = FeedbackResult()

        lr = self.config.feedback_learning_rate
        floor = self.config.confidence_floor
        ceiling = self.config.confidence_ceiling

        # 批量读取置信度，避免重复查 Neo4j
        pattern_ids = [signal.pattern_id]
        if signal.actual_pattern_id and signal.actual_pattern_id != signal.pattern_id:
            pattern_ids.append(signal.actual_pattern_id)
        conf_cache = self._batch_confidence(pattern_ids)

        old = conf_cache.get(signal.pattern_id)
        if old is None:
            raise ValueError(f"pattern not found: {signal.pattern_id}")

        if signal.accepted:
            # 确认命中 -> 提升
            new = old + lr * (1.0 - old)
            new = _clamp(new, floor, ceiling)
            if self.repo.update_pattern_confidence(signal.pattern_id, new):
                result.changes[signal.pattern_id] = {
                    "before": old, "after": new,
                    "delta": round(new - old, 4),
                }
                self.repo.increment_pattern_frequency(signal.pattern_id, delta=1)
        else:
            # 误判 -> 降低
            new = old - lr * (old - floor)
            new = _clamp(new, floor, ceiling)
            if self.repo.update_pattern_confidence(signal.pattern_id, new):
                result.changes[signal.pattern_id] = {
                    "before": old, "after": new,
                    "delta": round(new - old, 4),
                }

            # 如果提供了真实模式 -> 大幅提升
            if signal.actual_pattern_id and signal.actual_pattern_id != signal.pattern_id:
                old2 = conf_cache.get(signal.actual_pattern_id)
                if old2 is not None:
                    bonus = lr * 2  # 真实信号，加倍
                    new2 = old2 + bonus * (1.0 - old2)
                    new2 = _clamp(new2, floor, ceiling)
                    if self.repo.update_pattern_confidence(signal.actual_pattern_id, new2):
                        result.changes[signal.actual_pattern_id] = {
                            "before": old2, "after": new2,
                            "delta": round(new2 - old2, 4),
                        }

        logger.info(
            "Feedback applied: pattern=%s accepted=%s changes=%d",
            signal.pattern_id, signal.accepted, len(result.changes),
        )
        return result

    def get_pattern_confidence(self, pattern_id: str) -> Optional[float]:
        """获取当前置信度（缓存友好：从图谱直接读）"""
        return self._current_confidence(pattern_id)

    # -----------------------------------------------------------------------
    # 长期未命中模式衰减
    # -----------------------------------------------------------------------

    def decay_stale_patterns(self, days_threshold: int = 90, decay_rate: float = 0.05) -> int:
        """对长期未命中的模式进行置信度衰减

        使用单条 Cypher 批量更新，避免 N+1 查询。

        Args:
            days_threshold: 超过该天数未 last_occurrence 视为 stale
            decay_rate: 每次调用对 stale 模式应用的衰减幅度

        Returns:
            受影响的模式数量
        """
        floor = self.config.confidence_floor
        cutoff = date.today() - timedelta(days=days_threshold)

        # 单条 Cypher 批量更新：同时处理 last_occurrence 过期和从未命中的僵尸模式
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_PATTERN})
        WHERE n.last_occurrence IS NULL
           OR date(n.last_occurrence) < $cutoff
        SET n.confidence = CASE
                WHEN n.confidence - $rate * (n.confidence - $floor) < $floor
                THEN $floor
                ELSE n.confidence - $rate * (n.confidence - $floor)
            END,
            n.updated_at = datetime()
        RETURN count(n) AS affected
        """
        try:
            records = self.repo.client.execute_write(
                cypher,
                {"cutoff": cutoff.isoformat(), "rate": decay_rate, "floor": floor},
            )
            affected = records[0].get("affected", 0) if records else 0
        except Exception as e:
            logger.warning("decay_stale_patterns failed: %s", e)
            return 0

        logger.info(
            "Decayed %d stale patterns (cutoff=%s, decay_rate=%.3f)",
            affected, cutoff, decay_rate,
        )
        return affected

    # -----------------------------------------------------------------------
    # 内部辅助
    # -----------------------------------------------------------------------

    def _current_confidence(self, pattern_id: str) -> Optional[float]:
        p = self.repo.get_fault_pattern(pattern_id)
        if not p:
            return None
        try:
            return float(p.get("confidence") or 0.5)
        except (TypeError, ValueError):
            return 0.5

    def _batch_confidence(self, pattern_ids: List[str]) -> Dict[str, float]:
        """批量读取多个模式的置信度，减少 Neo4j 查询次数"""
        if not pattern_ids:
            return {}
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_PATTERN})
        WHERE n.pattern_id IN $pids
        RETURN n.pattern_id AS pid, n.confidence AS conf
        """
        try:
            records = self.repo.client.execute_query(
                cypher, {"pids": pattern_ids}
            )
            result: Dict[str, float] = {}
            for r in records:
                pid = r.get("pid")
                conf = r.get("conf")
                if pid:
                    try:
                        result[pid] = float(conf) if conf is not None else 0.5
                    except (TypeError, ValueError):
                        result[pid] = 0.5
            return result
        except Exception as e:
            logger.warning("_batch_confidence query failed: %s", e)
            return {}


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------

def _clamp(value: float, floor: float, ceiling: float) -> float:
    return max(floor, min(ceiling, value))


__all__ = ["FeedbackLoop", "FeedbackSignal", "FeedbackResult"]
