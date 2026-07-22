"""CostGuard — API 成本保护：402 时先轮转秘钥，耗尽后降级到 rule-only 模式"""

from __future__ import annotations

import logging
from typing import List, Optional

from deepeval.metrics import BaseMetric

from .key_rotation import KeyRotator

logger = logging.getLogger(__name__)


class CostGuard:
    """API 成本保护

    遇到 402（余额不足）时的处理策略：
    1. 优先轮转秘钥：切换到下一个备用 key
    2. 秘钥耗尽后降级：切换到仅 rule-based 指标模式，跳过 LLM 调用
    """

    def __init__(
        self,
        max_consecutive_402: int = 2,
        rotator: Optional[KeyRotator] = None,
    ):
        self.max_consecutive_402 = max_consecutive_402
        self._consecutive_402 = 0
        self._degraded = False
        self._rotator = rotator  # 可选：关联 KeyRotator 实例

    def record_response(self, response) -> bool:
        """记录 API 响应，返回 True 表示可继续

        Args:
            response: API 响应对象或异常
        """
        is_402 = False
        if hasattr(response, 'status_code') and response.status_code == 402:
            is_402 = True
        elif isinstance(response, Exception):
            err_str = str(response)
            if "402" in err_str or "payment" in err_str.lower() or "balance" in err_str.lower():
                is_402 = True
            else:
                self._consecutive_402 = 0

        if not is_402:
            self._consecutive_402 = 0
            return True

        self._consecutive_402 += 1

        # 策略 1：尝试轮转秘钥
        if self._rotator and not self._rotator.is_exhausted:
            switched = self._rotator.mark_402()
            if switched:
                logger.info("CostGuard: 402 秘钥轮转成功，切换到下一个 key")
                self._consecutive_402 = 0  # 重置计数，给新 key 机会
                return True

        # 策略 2：秘钥耗尽或无 rotator，检查是否降级
        if self._consecutive_402 >= self.max_consecutive_402:
            self._degraded = True
            logger.warning(
                "CostGuard: degraded to rule-only mode after %d consecutive 402s",
                self._consecutive_402,
            )
            return False
        return True

    @property
    def is_degraded(self) -> bool:
        return self._degraded

    def get_active_metrics(self, all_metrics: List[BaseMetric]) -> List[BaseMetric]:
        """降级时过滤掉需要 LLM 的指标"""
        if not self._degraded:
            return all_metrics
        return [m for m in all_metrics if getattr(m, 'evaluation_model', '') == 'rule-based']
