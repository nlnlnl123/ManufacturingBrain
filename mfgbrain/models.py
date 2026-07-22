"""MfgBrain 数据模型

使用 Pydantic 定义图谱中各类实体的强类型模型。
与 Neo4j 属性一一对应，便于序列化/反序列化。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator


# ---------------------------------------------------------------------------
# 基础
# ---------------------------------------------------------------------------

class GraphNode(BaseModel):
    """图节点基础类"""
    labels: List[str] = Field(default_factory=list)
    properties: Dict[str, Any] = Field(default_factory=dict)


class GraphRelationship(BaseModel):
    """图关系基础类"""
    type: str
    properties: Dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Equipment
# ---------------------------------------------------------------------------

class Equipment(BaseModel):
    """设备节点"""
    equipment_id: str
    name: str
    model: Optional[str] = None
    manufacturer: Optional[str] = None
    install_date: Optional[date] = None
    location: Optional[str] = None
    line_code: Optional[str] = None
    status: str = "running"  # running/standby/maintenance/alarm/offline
    health_score: float = 100.0
    runtime_hours: int = 0
    last_maintenance_date: Optional[date] = None
    next_planned_maintenance: Optional[date] = None
    critical_level: int = 2  # 1=A, 2=B, 3=C
    sensors: List[str] = Field(default_factory=list)

    @field_validator("status")
    @classmethod
    def _validate_status(cls, v: str) -> str:
        allowed = {"running", "standby", "maintenance", "alarm", "offline"}
        if v not in allowed:
            raise ValueError(f"status must be one of {allowed}, got {v!r}")
        return v

    @field_validator("health_score")
    @classmethod
    def _validate_health(cls, v: float) -> float:
        if not 0.0 <= v <= 100.0:
            raise ValueError("health_score must be in [0, 100]")
        return v

    def to_cypher_props(self) -> Dict[str, Any]:
        """转换为 Cypher 属性（Neo4j Date 类型）"""
        p: Dict[str, Any] = self.model_dump()
        # Neo4j 不直接接受 Python date/datetime，需转为 ISO 字符串
        for k, v in list(p.items()):
            if isinstance(v, (date, datetime)):
                p[k] = v.isoformat()
        # None 值不应被写入（Neo4j 会报错）
        p = {k: v for k, v in p.items() if v is not None}
        return p


# ---------------------------------------------------------------------------
# AlarmCode
# ---------------------------------------------------------------------------

class AlarmCode(BaseModel):
    """报警代码节点"""
    code: str
    category: str  # temperature/vibration/pressure/current/...
    level: int  # 1=info, 2=warning, 3=critical
    description: str
    threshold_value: Optional[float] = None
    unit: Optional[str] = None
    possible_causes: List[str] = Field(default_factory=list)
    standard_response: Optional[str] = None

    @field_validator("level")
    @classmethod
    def _validate_level(cls, v: int) -> int:
        if v not in (1, 2, 3):
            raise ValueError("level must be 1, 2, or 3")
        return v

    def to_cypher_props(self) -> Dict[str, Any]:
        return {k: v for k, v in self.model_dump().items() if v is not None}


# ---------------------------------------------------------------------------
# FaultPattern
# ---------------------------------------------------------------------------

class FaultPattern(BaseModel):
    """故障模式节点"""
    pattern_id: str
    name: str
    symptoms: List[str] = Field(default_factory=list)
    root_causes: List[str] = Field(default_factory=list)
    solutions: List[str] = Field(default_factory=list)
    estimated_repair_time_minutes: Optional[int] = None
    required_skills: List[str] = Field(default_factory=list)
    frequency_30d: int = 0
    success_rate: float = 0.0
    last_occurrence: Optional[date] = None
    source: str = "historical_data"  # historical_data / expert_input / manual
    confidence: float = 0.5  # 故障模式整体置信度（由反馈循环更新）

    @field_validator("source")
    @classmethod
    def _validate_source(cls, v: str) -> str:
        allowed = {"historical_data", "expert_input", "manual", "auto_mined"}
        if v not in allowed:
            raise ValueError(f"source must be one of {allowed}, got {v!r}")
        return v

    @field_validator("success_rate")
    @classmethod
    def _validate_rate(cls, v: float) -> float:
        if not 0.0 <= v <= 1.0:
            raise ValueError("success_rate must be in [0, 1]")
        return v

    def to_cypher_props(self) -> Dict[str, Any]:
        p = self.model_dump()
        for k, v in list(p.items()):
            if isinstance(v, (date, datetime)):
                p[k] = v.isoformat()
        return {k: v for k, v in p.items() if v is not None}


# ---------------------------------------------------------------------------
# SparePart
# ---------------------------------------------------------------------------

class SparePart(BaseModel):
    """备件节点"""
    part_id: str
    name: str
    category: Optional[str] = None
    specification: Optional[str] = None
    manufacturer: Optional[str] = None
    unit_price: float = 0.0
    stock_quantity: int = 0
    safety_stock: int = 0
    warehouse_location: Optional[str] = None
    lead_time_days: int = 0
    compatible_equipments: List[str] = Field(default_factory=list)

    @field_validator("unit_price")
    @classmethod
    def _validate_price(cls, v: float) -> float:
        if v < 0:
            raise ValueError("unit_price must be non-negative")
        return v

    def to_cypher_props(self) -> Dict[str, Any]:
        return {k: v for k, v in self.model_dump().items() if v is not None}


# ---------------------------------------------------------------------------
# WorkOrder
# ---------------------------------------------------------------------------

class WorkOrder(BaseModel):
    """工单节点"""
    workorder_id: str
    type: str = "production"  # production / preventive / emergency_repair / improvement
    status: str = "planned"  # planned/in_progress/completed/cancelled
    priority: int = 3  # 1=highest, 5=lowest
    equipment_id: str
    description: Optional[str] = None
    planned_start: Optional[datetime] = None
    planned_end: Optional[datetime] = None
    actual_start: Optional[datetime] = None
    actual_end: Optional[datetime] = None
    assigned_to: Optional[str] = None
    root_cause: Optional[str] = None
    solution: Optional[str] = None

    @field_validator("type")
    @classmethod
    def _validate_type(cls, v: str) -> str:
        allowed = {"production", "preventive", "emergency_repair", "improvement", "corrective"}
        if v not in allowed:
            raise ValueError(f"type must be one of {allowed}, got {v!r}")
        return v

    @field_validator("status")
    @classmethod
    def _validate_status(cls, v: str) -> str:
        allowed = {"planned", "in_progress", "completed", "cancelled", "on_hold"}
        if v not in allowed:
            raise ValueError(f"status must be one of {allowed}, got {v!r}")
        return v

    def to_cypher_props(self) -> Dict[str, Any]:
        p = self.model_dump()
        for k, v in list(p.items()):
            if isinstance(v, (date, datetime)):
                p[k] = v.isoformat()
        return {k: v for k, v in p.items() if v is not None}


# ---------------------------------------------------------------------------
# MaintenanceRecord
# ---------------------------------------------------------------------------

class MaintenanceRecord(BaseModel):
    """维修记录节点"""
    record_id: str
    equipment_id: str
    workorder_id: Optional[str] = None
    maintenance_type: str = "corrective"  # preventive, corrective, emergency
    fault_pattern_id: Optional[str] = None
    alarm_codes: List[str] = Field(default_factory=list)
    description: Optional[str] = None
    root_cause: Optional[str] = None
    solution: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    technician_id: Optional[str] = None
    parts_used: List[str] = Field(default_factory=list)
    status: str = "open"  # open, in_progress, completed, cancelled
    correlation_id: Optional[str] = None

    @field_validator("maintenance_type")
    @classmethod
    def _validate_maintenance_type(cls, v: str) -> str:
        allowed = {"preventive", "corrective", "emergency"}
        if v not in allowed:
            raise ValueError(f"maintenance_type must be one of {allowed}, got {v!r}")
        return v

    @field_validator("status")
    @classmethod
    def _validate_status(cls, v: str) -> str:
        allowed = {"open", "in_progress", "completed", "cancelled"}
        if v not in allowed:
            raise ValueError(f"status must be one of {allowed}, got {v!r}")
        return v

    def to_cypher_props(self) -> Dict[str, Any]:
        p = self.model_dump()
        for k, v in list(p.items()):
            if isinstance(v, (date, datetime)):
                p[k] = v.isoformat()
        return {k: v for k, v in p.items() if v is not None}


# ---------------------------------------------------------------------------
# Workshop / ProductionLine
# ---------------------------------------------------------------------------

class Workshop(BaseModel):
    """车间节点"""
    name: str
    code: str
    area: Optional[str] = None
    manager: Optional[str] = None

    def to_cypher_props(self) -> Dict[str, Any]:
        return {k: v for k, v in self.model_dump().items() if v is not None}


class ProductionLine(BaseModel):
    """产线节点"""
    line_code: str
    name: str
    capacity: Optional[int] = None
    shift_count: Optional[int] = None

    def to_cypher_props(self) -> Dict[str, Any]:
        return {k: v for k, v in self.model_dump().items() if v is not None}


# ---------------------------------------------------------------------------
# 关系类型常量
# ---------------------------------------------------------------------------

class RelType:
    """关系类型常量（避免拼写错误）"""
    BELONGS_TO_LINE = "BELONGS_TO_LINE"
    LOCATED_IN = "LOCATED_IN"
    HAS_ALARM = "HAS_ALARM"
    MATCHES_PATTERN = "MATCHES_PATTERN"
    NEEDS_PART = "NEEDS_PART"
    USES_PART = "USES_PART"
    HAS_WORKORDER = "HAS_WORKORDER"
    TRIGGERED_BY = "TRIGGERED_BY"
    ADDRESSES = "ADDRESSES"
    RECORDED_FOR = "RECORDED_FOR"
    RESOLVED_BY = "RESOLVED_BY"
    HAS_MAINTENANCE = "HAS_MAINTENANCE"
    SOLVED_BY = "SOLVED_BY"
    SIMILAR_TO = "SIMILAR_TO"
    REQUIRES_ACTION = "REQUIRES_ACTION"


__all__ = [
    "GraphNode",
    "GraphRelationship",
    "Equipment",
    "AlarmCode",
    "FaultPattern",
    "SparePart",
    "WorkOrder",
    "MaintenanceRecord",
    "Workshop",
    "ProductionLine",
    "RelType",
]
