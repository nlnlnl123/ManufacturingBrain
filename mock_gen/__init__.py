"""Mock 数据生成器模块"""

# ── 核心 API（不包含 CLI 入口 generator，避免 python -m mock_gen.generator 产生 RuntimeWarning） ──

from mock_gen.alarms import ALARM_CODES, AlarmCode, AlarmGenerator
from mock_gen.energy import EQUIPMENT_BASELINE, EnergyConsumptionGenerator
from mock_gen.quality import DEFECT_TYPES, INSPECTORS, INSPECTION_TYPES, QualityRecordGenerator
from mock_gen.scenarios import SCENARIOS, ScenarioGenerator, ScenarioResult
from mock_gen.sensors import SensorDataGenerator
from mock_gen.workorders import (
    PRODUCT_CODES,
    SHIFT_IDS,
    STATUS_DIST,
    MaintenanceRecordGenerator,
    ProductionRecordGenerator,
    WorkOrderGenerator,
)

__all__ = [
    "AlarmGenerator",
    "ALARM_CODES",
    "AlarmCode",
    "SensorDataGenerator",
    "WorkOrderGenerator",
    "ProductionRecordGenerator",
    "MaintenanceRecordGenerator",
    "PRODUCT_CODES",
    "SHIFT_IDS",
    "STATUS_DIST",
    "QualityRecordGenerator",
    "INSPECTION_TYPES",
    "DEFECT_TYPES",
    "INSPECTORS",
    "EnergyConsumptionGenerator",
    "EQUIPMENT_BASELINE",
    "ScenarioGenerator",
    "ScenarioResult",
    "SCENARIOS",
    # generator.py 不在这里 eager import，需要时直接 from mock_gen.generator import ...
]
