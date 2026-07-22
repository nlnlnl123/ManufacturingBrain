"""Mock 数据生成器 - 质量检测记录"""

from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta, timezone
from typing import List

from adapters.quality_adapter import QualityRecord

from mock_gen._utils import next_id

logger = logging.getLogger(__name__)

INSPECTION_TYPES = ["dimension", "appearance", "function"]
DEFECT_TYPES = ["尺寸超差", "表面划伤", "功能失效", "装配不良"]
INSPECTORS = ["I001", "I002", "I003", "I004"]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class QualityRecordGenerator:
    """质量检测记录生成器

    record_time 关联工单完成时间（actual_end_time + 随机偏移），
    与 MES 实际流程保持一致。
    """

    def __init__(self, defect_rate: float = 0.1):
        self.defect_rate = defect_rate

    def _next_id(self) -> str:
        return next_id("Q", width=4)

    def generate_one(
        self,
        workorder_id: str,
        equipment_id: str,
        record_time: datetime = None,
        anchor_time: datetime = None,
    ) -> QualityRecord:
        """生成单条质量检测记录

        anchor_time: 通常传入工单的 actual_end_time，未提供则用当前 UTC
        """
        is_fail = random.random() < self.defect_rate
        if record_time is None:
            base = anchor_time or _utc_now()
            offset = timedelta(minutes=random.randint(15, 180))
            record_time = base + offset
        return QualityRecord(
            record_id=self._next_id(),
            workorder_id=workorder_id,
            equipment_id=equipment_id,
            inspection_type=random.choice(INSPECTION_TYPES),
            result="fail" if is_fail else "pass",
            defect_type=random.choice(DEFECT_TYPES) if is_fail else None,
            inspector_id=random.choice(INSPECTORS),
            record_time=record_time,
        )

    def generate_batch(
        self,
        workorders: List,
    ) -> List[QualityRecord]:
        """为一批工单生成质量检测记录（时间跟随工单完成时间）"""
        records = []
        for wo in workorders:
            anchor = getattr(wo, "actual_end_time", None) or getattr(wo, "planned_end_time", None)
            records.append(self.generate_one(
                workorder_id=wo.workorder_id,
                equipment_id=wo.equipment_id,
                anchor_time=anchor,
            ))
        return records


__all__ = ["QualityRecordGenerator", "INSPECTION_TYPES", "DEFECT_TYPES", "INSPECTORS"]
