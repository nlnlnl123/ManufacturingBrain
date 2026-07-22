"""Mock 数据生成器 - 能耗数据

设备能耗状态与该设备的工单窗口联动：
- 工单进行中：power × 1.2（高负载）
- 待机/计划：power × 1.0
- 报警/故障窗口：power × 1.3（异常高）
- 其它时段：power × 0.3（idle）
"""

from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Set, Tuple

from adapters.energy_adapter import EnergyConsumption

from mock_gen._utils import next_id

logger = logging.getLogger(__name__)


# 设备 ID 到能耗基线的映射（kWh）
EQUIPMENT_BASELINE: Dict[str, float] = {
    "A-01-001": 15.0,   # 上料机
    "A-02-001": 80.0,   # 注塑机
    "A-03-001": 25.0,   # 冷却站
    "A-04-001": 10.0,   # 取件机械臂
    "B-01-001": 12.0,   # 装夹台
    "B-02-001": 45.0,   # 数控车床
    "B-03-001": 55.0,   # 加工中心
    "B-04-001": 8.0,    # 质检台
    "C-01-001": 10.0,   # 预装工位
    "C-02-001": 15.0,   # 总装工位
    "C-03-001": 20.0,   # 测试台
    "C-04-001": 12.0,   # 包装机
}


# 状态 -> (power_factor_min, power_factor_max)
_STATE_FACTOR = {
    "running": (0.9, 1.1),
    "in_progress": (1.1, 1.3),
    "fault": (1.2, 1.5),
    "idle": (0.25, 0.35),
}


class EnergyConsumptionGenerator:
    """能耗数据生成器

    可选 workorders_by_equipment: dict[equipment_id, List[WorkOrder]]，
    生成时会根据工单窗口决定 power 状态。
    可选 fault_windows: set of (equipment_id, start, end) 元组，
    场景注入的故障窗口会被记为 fault 状态。
    """

    def __init__(self):
        pass

    def _next_id(self) -> str:
        return next_id("E", width=5)

    @staticmethod
    def _get_baseline(equipment_id: str) -> float:
        return EQUIPMENT_BASELINE.get(equipment_id, 20.0)

    def _resolve_status(
        self,
        equipment_id: str,
        ts: datetime,
        workorder_windows: List[Tuple[datetime, datetime]],
        fault_windows: List[Tuple[datetime, datetime]],
    ) -> str:
        """根据工单窗口和故障窗口决定 ts 时刻的设备状态"""
        for s, e in fault_windows:
            if s <= ts <= e:
                return "fault"
        for s, e in workorder_windows:
            if s <= ts <= e:
                return "in_progress"
        return "running"

    def generate_one(
        self,
        equipment_id: str,
        timestamp: datetime,
        status: str = "running",
    ) -> EnergyConsumption:
        """生成单条能耗记录"""
        baseline = self._get_baseline(equipment_id)
        power_factor = random.uniform(*_STATE_FACTOR.get(status, _STATE_FACTOR["running"]))

        if status == "in_progress":
            air = baseline * 0.06 * random.uniform(0.8, 1.2)
            water = baseline * 0.25 * random.uniform(0.8, 1.2)
        elif status == "fault":
            air = baseline * 0.08 * random.uniform(0.8, 1.2)
            water = baseline * 0.30 * random.uniform(0.8, 1.2)
        elif status == "idle":
            air = baseline * 0.02 * random.uniform(0.8, 1.2)
            water = baseline * 0.05 * random.uniform(0.8, 1.2)
        else:  # running
            air = baseline * 0.05 * random.uniform(0.8, 1.2)
            water = baseline * 0.20 * random.uniform(0.8, 1.2)

        return EnergyConsumption(
            record_id=self._next_id(),
            equipment_id=equipment_id,
            record_time=timestamp,
            power_kwh=round(baseline * power_factor, 3),
            compressed_air_m3=round(air, 3),
            cooling_water_l=round(water, 3),
            status=status,
        )

    def _workorder_windows_for(self, equipment_id: str, workorders) -> List[Tuple[datetime, datetime]]:
        windows = []
        for wo in workorders or []:
            s = wo.actual_start_time or wo.planned_start_time
            e = wo.actual_end_time or wo.planned_end_time
            if s and e:
                windows.append((s, e))
        return windows

    def _fault_windows_for(self, equipment_id: str, fault_windows) -> List[Tuple[datetime, datetime]]:
        return [(s, e) for (eid, s, e) in (fault_windows or []) if eid == equipment_id]

    def generate_timeseries(
        self,
        equipment_id: str,
        start: datetime,
        end: datetime,
        interval_seconds: int = 300,
        workorders: Optional[list] = None,
        fault_windows: Optional[set] = None,
        idle_probability: float = 0.15,
    ) -> List[EnergyConsumption]:
        """生成时间范围内的能耗序列

        workorders: 该设备关联的工单列表（用于 in_progress 状态判定）
        fault_windows: 全局故障窗口集合 {(equipment_id, start, end), ...}
        idle_probability: 非工单/非故障时段切入 idle 的概率
        """
        if end <= start:
            return []

        total_seconds = (end - start).total_seconds()
        n_points = int(total_seconds // interval_seconds) + 1
        records = []

        wo_windows = self._workorder_windows_for(equipment_id, workorders)
        fw_windows = self._fault_windows_for(equipment_id, fault_windows)

        for i in range(n_points):
            ts = start + timedelta(seconds=i * interval_seconds)
            if ts > end:
                break

            # 优先级：fault > in_progress > running（> idle 随机）
            if any(s <= ts <= e for s, e in fw_windows):
                status = "fault"
            elif any(s <= ts <= e for s, e in wo_windows):
                status = "in_progress"
            else:
                status = "running"
                if random.random() < idle_probability:
                    status = "idle"

            records.append(self.generate_one(equipment_id, ts, status))

        return records


__all__ = ["EnergyConsumptionGenerator", "EQUIPMENT_BASELINE"]
