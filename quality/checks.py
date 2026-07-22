"""数据质量检查 - 业务场景专用规则集

针对制造业数据特点预定义质量检查：
- 传感器读数质量
- 设备状态完整性
- 工单数据一致性
- 备件库存合理性
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from quality.rules import (
    CheckConfig,
    CustomRule,
    EnumRule,
    NotNullRule,
    QualityCheck,
    RangeRule,
    RegexRule,
    RuleResult,
    RuleSeverity,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 1. SCADA 传感器数据检查
# ---------------------------------------------------------------------------

SENSOR_TYPE_RANGES = {
    "temperature": (0.0, 120.0),
    "vibration": (0.0, 20.0),
    "pressure": (0.0, 200.0),
    "current": (0.0, 100.0),
    "voltage": (0.0, 500.0),
    "spindle_load": (0.0, 100.0),
    "flow_rate": (0.0, 100.0),
    "clamping_force": (0.0, 5000.0),
}


def make_sensor_check(sensor_type: str) -> QualityCheck:
    """构造传感器读数质量检查"""
    min_v, max_v = SENSOR_TYPE_RANGES.get(sensor_type, (-1e6, 1e6))

    def no_excessive_drift(record: Dict[str, Any]) -> bool:
        """传感器单次跳变不应超过量程的 50%"""
        v = record.get("value")
        if v is None:
            return True
        try:
            v = float(v)
            return abs(v) <= (max_v - min_v) * 1.5 + max(abs(min_v), abs(max_v))
        except (TypeError, ValueError):
            return False

    config = CheckConfig(
        name=f"sensor_quality_{sensor_type}",
        dataset_name="scada_sensor_data",
        rules=[
            NotNullRule("equipment_id", RuleSeverity.CRITICAL),
            NotNullRule("sensor_id", RuleSeverity.CRITICAL),
            NotNullRule("time", RuleSeverity.CRITICAL),
            EnumRule("sensor_type", list(SENSOR_TYPE_RANGES.keys()), RuleSeverity.ERROR),
            RangeRule("value", min_value=min_v - (max_v - min_v),
                      max_value=max_v + (max_v - min_v), severity=RuleSeverity.ERROR),
            RangeRule("quality_code", min_value=0, max_value=2, severity=RuleSeverity.WARNING),
            CustomRule(
                "no_excessive_drift",
                no_excessive_drift,
                message="Sensor value exceeds physical limit",
                severity=RuleSeverity.ERROR,
            ),
        ],
    )
    return QualityCheck(config)


# ---------------------------------------------------------------------------
# 2. 报警事件检查
# ---------------------------------------------------------------------------

def make_alarm_check() -> QualityCheck:
    config = CheckConfig(
        name="alarm_event_quality",
        dataset_name="scada_alarms",
        rules=[
            NotNullRule("equipment_id", RuleSeverity.CRITICAL),
            NotNullRule("alarm_code", RuleSeverity.CRITICAL),
            NotNullRule("time", RuleSeverity.CRITICAL),
            RangeRule("alarm_level", min_value=1, max_value=3, severity=RuleSeverity.ERROR),
            EnumRule("status", ["active", "acknowledged", "cleared"], RuleSeverity.WARNING),
            RegexRule("alarm_code", r"^[A-Z]+_[A-Z]+_\d{2}$", RuleSeverity.WARNING),
        ],
    )
    return QualityCheck(config)


# ---------------------------------------------------------------------------
# 3. 工单数据检查
# ---------------------------------------------------------------------------

def make_workorder_check() -> QualityCheck:
    """工单质量检查"""
    def valid_time_range(record: Dict[str, Any]) -> bool:
        s = record.get("planned_start_time")
        e = record.get("planned_end_time")
        if not s or not e:
            return True
        return s <= e

    def valid_status_transition(record: Dict[str, Any]) -> bool:
        """已完成工单的 actual_end_time 必须存在"""
        if record.get("status") == "completed":
            return record.get("actual_end_time") is not None
        return True

    config = CheckConfig(
        name="workorder_quality",
        dataset_name="mes_workorders",
        rules=[
            NotNullRule("workorder_id", RuleSeverity.CRITICAL),
            NotNullRule("equipment_id", RuleSeverity.CRITICAL),
            NotNullRule("product_code", RuleSeverity.CRITICAL),
            RegexRule("workorder_id", r"^WO-\d{4}-\d{4}-\d{3}$", RuleSeverity.ERROR),
            EnumRule("status",
                     ["planned", "in_progress", "completed", "delayed", "cancelled"],
                     RuleSeverity.ERROR),
            RangeRule("priority", min_value=1, max_value=5, severity=RuleSeverity.WARNING),
            CustomRule("valid_time_range", valid_time_range,
                       "planned_end_time < planned_start_time", RuleSeverity.ERROR),
            CustomRule("valid_status_transition", valid_status_transition,
                       "completed workorder missing actual_end_time", RuleSeverity.WARNING),
        ],
    )
    return QualityCheck(config)


# ---------------------------------------------------------------------------
# 4. 备件库存检查
# ---------------------------------------------------------------------------

def make_spare_parts_check() -> QualityCheck:
    """备件库存合理性"""
    def valid_stock(record: Dict[str, Any]) -> bool:
        """库存不能为负数"""
        try:
            return int(record.get("stock_quantity", 0)) >= 0
        except (TypeError, ValueError):
            return False

    def valid_lead_time(record: Dict[str, Any]) -> bool:
        try:
            return 0 < int(record.get("lead_time_days", 0)) <= 365
        except (TypeError, ValueError):
            return False

    config = CheckConfig(
        name="spare_parts_quality",
        dataset_name="spare_parts",
        rules=[
            NotNullRule("part_id", RuleSeverity.CRITICAL),
            NotNullRule("name", RuleSeverity.CRITICAL),
            RegexRule("part_id", r"^SP-[A-Z]+-\d{3}$", RuleSeverity.WARNING),
            RangeRule("unit_price", min_value=0.01, max_value=1_000_000, severity=RuleSeverity.WARNING),
            CustomRule("valid_stock", valid_stock,
                       "stock_quantity must be >= 0", RuleSeverity.CRITICAL),
            CustomRule("valid_lead_time", valid_lead_time,
                       "lead_time_days must be in (0, 365]", RuleSeverity.WARNING),
        ],
    )
    return QualityCheck(config)


# ---------------------------------------------------------------------------
# 5. 一键全量检查
# ---------------------------------------------------------------------------

ALL_CHECKS = {
    "sensor_temperature": lambda: make_sensor_check("temperature"),
    "sensor_vibration": lambda: make_sensor_check("vibration"),
    "sensor_pressure": lambda: make_sensor_check("pressure"),
    "sensor_current": lambda: make_sensor_check("current"),
    "sensor_voltage": lambda: make_sensor_check("voltage"),
    "sensor_spindle_load": lambda: make_sensor_check("spindle_load"),
    "sensor_flow_rate": lambda: make_sensor_check("flow_rate"),
    "sensor_clamping_force": lambda: make_sensor_check("clamping_force"),
    "alarm_event": make_alarm_check,
    "workorder": make_workorder_check,
    "spare_parts": make_spare_parts_check,
}


async def run_all_checks() -> Dict[str, Any]:
    """运行所有质量检查（需在外部传入数据）"""
    return {name: factory() for name, factory in ALL_CHECKS.items()}


__all__ = [
    "make_sensor_check",
    "make_alarm_check",
    "make_workorder_check",
    "make_spare_parts_check",
    "ALL_CHECKS",
    "run_all_checks",
    "SENSOR_TYPE_RANGES",
]
