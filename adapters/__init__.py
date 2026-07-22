"""Adapters 模块初始化"""
from adapters.base import (
    AdapterError,
    AdapterMode,
    BaseAdapter,
    ConnectionConfig,
    ConnectionError_,
    QueryError_,
)
from adapters.scada_adapter import (
    SCADAAdapter,
    AlarmEvent,
    EquipmentStatus,
    SensorReading,
)
from adapters.mes_adapter import (
    Equipment,
    MESAdapter,
    ProductionRecord,
    WorkOrder,
)
from adapters.erp_adapter import (
    ERPAdapter,
    MaintenanceRecord,
    PartDemand,
    SparePart,
)

__all__ = [
    # base
    "BaseAdapter",
    "AdapterMode",
    "AdapterError",
    "ConnectionConfig",
    "ConnectionError_",
    "QueryError_",
    # scada
    "SCADAAdapter",
    "SensorReading",
    "AlarmEvent",
    "EquipmentStatus",
    # mes
    "MESAdapter",
    "WorkOrder",
    "ProductionRecord",
    "Equipment",
    # erp
    "ERPAdapter",
    "SparePart",
    "MaintenanceRecord",
    "PartDemand",
]
