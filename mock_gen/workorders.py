"""Mock 数据生成器 - 工单 / 生产记录 / 维修记录"""

from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from adapters.erp_adapter import MaintenanceRecord
from adapters.mes_adapter import ProductionRecord, WorkOrder

from mock_gen._utils import next_id

logger = logging.getLogger(__name__)


PRODUCT_CODES = [
    "P-2024-A001", "P-2024-A002", "P-2024-A003",
    "P-2024-B001", "P-2024-B002",
    "P-2024-C001",
]

STATUS_DIST = {
    "planned": 0.15,
    "in_progress": 0.35,
    "completed": 0.40,
    "delayed": 0.07,
    "cancelled": 0.03,
}

SHIFT_IDS = ["DAY-A", "DAY-B", "NIGHT"]


def _utc_now() -> datetime:
    """统一使用 UTC，避免 ID 日期与数据时间不一致"""
    return datetime.now(timezone.utc)


class WorkOrderGenerator:
    """工单生成器

    ID 由全局计数器生成（_utils.next_id），跨实例同一天不撞号。
    """

    def __init__(self, date_prefix: Optional[str] = None):
        self.date_prefix = date_prefix

    def _next_id(self) -> str:
        if self.date_prefix is None:
            return next_id("WO", width=3)
        return f"WO-{self.date_prefix.replace('-', '')}-{next_id('WOX', width=3).split('-')[-1]}"

    def generate_one(
        self,
        equipment_id: str,
        planned_start: datetime = None,
        duration_hours: int = None,
        status: str = None,
    ) -> WorkOrder:
        if planned_start is None:
            hours_ahead = random.randint(1, 72)
            planned_start = _utc_now() + timedelta(hours=hours_ahead)
        if duration_hours is None:
            duration_hours = random.choice([4, 8, 12, 16])
        planned_end = planned_start + timedelta(hours=duration_hours)

        if status is None:
            status = random.choices(
                list(STATUS_DIST.keys()),
                weights=list(STATUS_DIST.values()),
            )[0]

        actual_start = None
        actual_end = None
        if status in ("in_progress", "completed", "delayed"):
            actual_start = planned_start + timedelta(minutes=random.randint(-15, 30))
        if status == "completed":
            actual_end = (actual_start or planned_start) + timedelta(
                hours=duration_hours + random.uniform(-1, 1)
            )

        return WorkOrder(
            workorder_id=self._next_id(),
            equipment_id=equipment_id,
            product_code=random.choice(PRODUCT_CODES),
            planned_start_time=planned_start,
            planned_end_time=planned_end,
            actual_start_time=actual_start,
            actual_end_time=actual_end,
            status=status,
            priority=random.randint(1, 5),
            assigned_to=random.choice(["张师傅", "李师傅", "王师傅", "赵师傅", "陈师傅"]),
            description="批量生产",
        )

    def generate_batch(
        self,
        equipment_ids: List[str],
        count: int,
        start_date: datetime = None,
    ) -> List[WorkOrder]:
        if start_date is None:
            start_date = _utc_now() - timedelta(days=7)
        workorders = []
        for i in range(count):
            eq = equipment_ids[i % len(equipment_ids)]
            planned_start = start_date + timedelta(hours=i * 2)
            workorders.append(self.generate_one(eq, planned_start))
        return workorders


class ProductionRecordGenerator:
    """生产记录生成器"""

    def generate_one(
        self,
        workorder_id: str,
        equipment_id: str,
        planned_quantity: int = 100,
        oee: float = None,
        record_time: datetime = None,
    ) -> ProductionRecord:
        if oee is None:
            oee = round(random.uniform(60, 95), 2)
        actual = int(planned_quantity * oee / 100 * random.uniform(0.9, 1.05))
        defect = int(actual * random.uniform(0.0, 0.05))
        return ProductionRecord(
            record_id=0,
            workorder_id=workorder_id,
            equipment_id=equipment_id,
            shift_id=random.choice(SHIFT_IDS),
            planned_quantity=planned_quantity,
            actual_quantity=actual,
            defect_quantity=defect,
            oee_percent=oee,
            record_time=record_time or _utc_now(),
        )

    def generate_batch(
        self,
        workorders: List[WorkOrder],
        records_per_wo: int = 1,
    ) -> List[ProductionRecord]:
        records = []
        for wo in workorders:
            for k in range(records_per_wo):
                base_time = wo.actual_end_time or wo.actual_start_time or wo.planned_start_time
                rec_time = base_time + timedelta(minutes=k * 30)
                records.append(self.generate_one(
                    workorder_id=wo.workorder_id,
                    equipment_id=wo.equipment_id,
                    record_time=rec_time,
                ))
        return records


class MaintenanceRecordGenerator:
    """维修记录生成器"""

    MAINTENANCE_TYPES = ["preventive", "corrective", "emergency"]
    ROOT_CAUSES = [
        "轴承磨损", "密封圈老化", "润滑油污染",
        "传感器漂移", "电路接触不良", "冷却系统堵塞",
    ]
    ALARM_CODE_POOL = [
        "TEMP_HIGH_01", "VIB_WARN_01", "PRES_LOW_01",
        "CUR_OVER_01", "LOAD_HIGH_01",
    ]
    PART_POOL = [
        "SP-BEARING-001", "SP-PUMP-001",
        "SP-BELT-001", "SP-HEATER-001",
    ]
    TECHNICIANS = ["T001", "T002", "T003", "T004"]

    def __init__(self):
        pass

    def _next_id(self) -> str:
        return next_id("MR", width=4)

    def generate_one(
        self,
        equipment_id: str,
        days_ago: int = None,
        workorder_id: Optional[str] = None,
        alarm_codes: Optional[List[str]] = None,
    ) -> MaintenanceRecord:
        if days_ago is None:
            days_ago = random.randint(0, 90)
        completed_at = _utc_now() - timedelta(days=days_ago)
        started_at = completed_at - timedelta(hours=random.randint(1, 6))
        mtype = random.choices(
            self.MAINTENANCE_TYPES,
            weights=[0.5, 0.35, 0.15],
        )[0]
        codes = (
            alarm_codes
            if alarm_codes is not None
            else ([random.choice(self.ALARM_CODE_POOL)] if mtype != "preventive" else [])
        )
        return MaintenanceRecord(
            record_id=self._next_id(),
            workorder_id=workorder_id,
            equipment_id=equipment_id,
            maintenance_type=mtype,
            fault_pattern_id=f"FP-{random.randint(1, 20):03d}" if random.random() < 0.6 else None,
            alarm_codes=codes,
            description=f"{mtype} 维修 - {equipment_id}",
            root_cause=random.choice(self.ROOT_CAUSES) if mtype != "preventive" else None,
            solution="更换相关部件，重新调试参数",
            started_at=started_at,
            completed_at=completed_at,
            technician_id=random.choice(self.TECHNICIANS),
            parts_used=[{
                "part_id": random.choice(self.PART_POOL),
                "quantity": random.randint(1, 3),
            }] if mtype != "preventive" else [],
            status="completed",
        )

    def generate_batch(
        self,
        equipment_ids: List[str],
        count: int,
    ) -> List[MaintenanceRecord]:
        """批量生成维修记录，自动在设备间轮转分配"""
        if not equipment_ids:
            return []
        records = []
        for i in range(count):
            eid = equipment_ids[i % len(equipment_ids)]
            records.append(self.generate_one(eid))
        return records


__all__ = [
    "WorkOrderGenerator",
    "ProductionRecordGenerator",
    "MaintenanceRecordGenerator",
    "PRODUCT_CODES",
    "STATUS_DIST",
    "SHIFT_IDS",
]
