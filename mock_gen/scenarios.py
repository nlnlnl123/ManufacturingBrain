"""场景生成器 - 跨系统数据关联

实现传感器异常 -> 报警 -> 工单 -> 维修记录的因果链：
- 报警时间 = 注入异常后第一个 value >= threshold 的时间戳
- 设备选择 = 必须在 sensor_map 中包含模板的 sensor_type
"""

from __future__ import annotations

import logging
import random
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from adapters.erp_adapter import MaintenanceRecord
from adapters.mes_adapter import WorkOrder
from adapters.scada_adapter import AlarmEvent, SensorReading, SENSOR_THRESHOLDS
from mock_gen.alarms import AlarmCode
from mock_gen.sensors import SensorDataGenerator
from mock_gen.workorders import MaintenanceRecordGenerator, WorkOrderGenerator

logger = logging.getLogger(__name__)


# 场景模板 — 阈值从 SENSOR_THRESHOLDS 动态派生
# 报警触发值 = 预警阈值（warning_high 或 warning_low），确保场景因果链真实
_SCENARIO_THRESHOLDS = {
    "temperature":  SENSOR_THRESHOLDS.get("temperature", {}).get("warning_high", 124.0),
    "vibration":    SENSOR_THRESHOLDS.get("vibration", {}).get("warning_high", 5.68),
    "pressure":     SENSOR_THRESHOLDS.get("pressure", {}).get("warning_low", 5.0),
}

SCENARIOS: Dict[str, dict] = {
    "overheat": {
        "name": "设备过热",
        "sensor_type": "temperature",
        "pattern": "gradual_rise",
        "threshold": float(_SCENARIO_THRESHOLDS["temperature"]),
        "alarm_code": "TEMP_HIGH_01",
        "alarm_level": 3,
        "workorder_type": "emergency",
        "maintenance_type": "corrective",
    },
    "vibration_spike": {
        "name": "振动突增",
        "sensor_type": "vibration",
        "pattern": "sudden_spike",
        "threshold": float(_SCENARIO_THRESHOLDS["vibration"]),
        "alarm_code": "VIB_HIGH_01",
        "alarm_level": 3,
        "workorder_type": "emergency",
        "maintenance_type": "corrective",
    },
    "pressure_drop": {
        "name": "压力下降",
        "sensor_type": "pressure",
        "pattern": "gradual_drop",
        "threshold": float(_SCENARIO_THRESHOLDS["pressure"]),
        "alarm_code": "PRES_LOW_01",
        "alarm_level": 2,
        "workorder_type": "planned",
        "maintenance_type": "preventive",
    },
}


@dataclass
class ScenarioResult:
    """场景生成结果"""
    correlation_id: str
    readings: List[SensorReading]
    alarm: AlarmEvent
    workorder: WorkOrder
    maintenance: MaintenanceRecord
    injected_range: tuple[datetime, datetime]
    """异常注入的时间区间（用于上层跳过正常生成）"""


class ScenarioGenerator:
    """场景生成器：编排多个生成器，产生具有因果关联的跨系统数据"""

    def __init__(self):
        self.sensor_gen = SensorDataGenerator(anomaly_rate=0.0)
        self.wo_gen = WorkOrderGenerator()
        self.mr_gen = MaintenanceRecordGenerator()

    @staticmethod
    def pick_equipment(
        equipment_ids: List[str],
        sensor_map: Dict[str, List[str]],
        sensor_type: str,
    ) -> Optional[str]:
        """挑选具备指定 sensor_type 的设备；返回 None 表示没有合适的设备"""
        candidates = [e for e in equipment_ids if sensor_type in sensor_map.get(e, [])]
        if not candidates:
            return None
        return random.choice(candidates)

    def generate_scenario(
        self,
        equipment_id: str,
        scenario_type: str,
        start_time: datetime,
        end_time: datetime,
        sample_interval_seconds: int = 60,
    ) -> ScenarioResult:
        """生成一个完整的异常场景及其关联数据"""
        template = SCENARIOS[scenario_type]
        correlation_id = f"SC-{uuid.uuid4().hex[:8]}"

        # 1. 生成该设备该传感器的正常时间序列
        readings = self.sensor_gen.generate_timeseries(
            equipment_id=equipment_id,
            sensor_type=template["sensor_type"],
            start=start_time,
            end=end_time,
            interval_seconds=sample_interval_seconds,
        )

        # 2. 在末尾注入异常模式
        injected_start_idx = -1
        injected_end_idx = -1
        if len(readings) >= 10:
            inject_start = len(readings) - random.randint(5, min(15, len(readings) // 2))
            duration = random.randint(3, 8)
            readings = self.sensor_gen.inject_pattern(
                readings,
                pattern=template["pattern"],
                start_index=inject_start,
                duration=duration,
                severity=1.0,
            )
            injected_start_idx = inject_start
            injected_end_idx = inject_start + duration

        # 3. 找到第一个超过阈值的点 -> 报警时间（真正的因果时间点）
        threshold_idx = SensorDataGenerator.find_first_exceeding(
            readings, template["threshold"]
        )
        if threshold_idx >= 0:
            alarm_time = readings[threshold_idx].timestamp
        else:
            # 注入未越限（极小概率），回退到异常段起点
            idx = max(injected_start_idx, 0)
            alarm_time = readings[idx].timestamp

        # 用模板里的 alarm_code 派生严重等级（item 16 修复）
        chosen_code = AlarmCode(
            code=template["alarm_code"],
            level=template["alarm_level"],
            description=template["name"],
        )
        alarm = AlarmEvent(
            timestamp=alarm_time,
            equipment_id=equipment_id,
            alarm_code=chosen_code.code,
            alarm_level=chosen_code.level,
            description=f"{template['name']} - {equipment_id}",
            status="cleared",
            correlation_id=correlation_id,
        )

        # 4. 根据报警生成工单（报警后 1~4 小时）
        wo_start = alarm_time + timedelta(hours=random.randint(1, 4))
        wo_duration = random.choice([2, 4, 8])
        workorder = WorkOrder(
            workorder_id=f"WO-{correlation_id}-01",
            equipment_id=equipment_id,
            product_code="P-2024-A001",
            planned_start_time=wo_start,
            planned_end_time=wo_start + timedelta(hours=wo_duration),
            actual_start_time=wo_start + timedelta(minutes=random.randint(0, 15)),
            actual_end_time=wo_start + timedelta(hours=wo_duration) + timedelta(minutes=random.randint(-30, 30)),
            status="completed",
            priority=template["alarm_level"],
            assigned_to=random.choice(["张师傅", "李师傅", "王师傅", "赵师傅", "陈师傅"]),
            description=f"{template['name']}处理 - {equipment_id}",
            correlation_id=correlation_id,
        )

        # 5. 根据工单生成维修记录
        completed_at = workorder.actual_end_time or (wo_start + timedelta(hours=wo_duration))
        started_at = completed_at - timedelta(hours=random.randint(1, 3))
        maintenance = MaintenanceRecord(
            record_id=f"MR-{correlation_id}-01",
            workorder_id=workorder.workorder_id,
            equipment_id=equipment_id,
            maintenance_type=template["maintenance_type"],
            fault_pattern_id=f"FP-{random.randint(1, 20):03d}" if template["maintenance_type"] != "preventive" else None,
            alarm_codes=[template["alarm_code"]] if template["maintenance_type"] != "preventive" else [],
            description=f"{template['name']}维修 - {equipment_id}",
            root_cause=random.choice([
                "轴承磨损", "密封圈老化", "润滑油污染",
                "传感器漂移", "电路接触不良", "冷却系统堵塞",
            ]) if template["maintenance_type"] != "preventive" else None,
            solution="更换相关部件，重新调试参数",
            started_at=started_at,
            completed_at=completed_at,
            technician_id=random.choice(["T001", "T002", "T003", "T004"]),
            parts_used=[{
                "part_id": random.choice([
                    "SP-BEARING-001", "SP-PUMP-001",
                    "SP-BELT-001", "SP-HEATER-001",
                ]),
                "quantity": random.randint(1, 3),
            }] if template["maintenance_type"] != "preventive" else [],
            status="completed",
            correlation_id=correlation_id,
        )

        # 异常注入区间（开闭区间，传给上层跳过）
        if injected_start_idx >= 0 and injected_end_idx > injected_start_idx:
            end_idx = min(injected_end_idx, len(readings))
            injected_range = (readings[injected_start_idx].timestamp, readings[end_idx - 1].timestamp)
            # 只返回异常段 readings，正常段留给正常生成器
            anomaly_readings = readings[injected_start_idx:end_idx]
        else:
            injected_range = (alarm_time, alarm_time)
            anomaly_readings = []

        return ScenarioResult(
            correlation_id=correlation_id,
            readings=anomaly_readings,
            alarm=alarm,
            workorder=workorder,
            maintenance=maintenance,
            injected_range=injected_range,
        )


__all__ = ["ScenarioGenerator", "ScenarioResult", "SCENARIOS"]
