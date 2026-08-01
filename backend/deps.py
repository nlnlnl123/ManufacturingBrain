"""backend/deps.py — 跨路由共享的基础设施（DB 助手、阈值、Pydantic 模型、限流器）

供主应用 backend/api.py 与各业务 router（backend/routers/*.py）共同导入，
从而避免 router 与 api 之间的循环 import。
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import psycopg2
import psycopg2.extras
from psycopg2 import pool
from pydantic import BaseModel
from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette.concurrency import run_in_threadpool

from fastapi import HTTPException

from adapters.scada_adapter import SENSOR_LABELS, SENSOR_THRESHOLDS

DB_CONFIG = {
    "host": os.getenv("TIMESCALEDB_HOST", "localhost"),
    "port": int(os.getenv("TIMESCALEDB_PORT", "5432")),
    "database": os.getenv("TIMESCALEDB_DB", "manufacturing"),
    "user": os.getenv("TIMESCALEDB_USER", "postgres"),
    "password": os.getenv("TIMESCALEDB_PASSWORD", "devpassword"),
}

_db_pool: Optional[pool.SimpleConnectionPool] = None


def _get_pool() -> pool.SimpleConnectionPool:
    global _db_pool
    if _db_pool is None:
        _db_pool = pool.SimpleConnectionPool(
            minconn=2,
            maxconn=10,
            **DB_CONFIG,
        )
    return _db_pool


def _get_conn():
    try:
        return _get_pool().getconn()
    except psycopg2.OperationalError:
        raise HTTPException(status_code=503, detail="Database unavailable")


def _release_conn(conn):
    if conn:
        try:
            _get_pool().putconn(conn)
        except Exception:
            pass


def _query_sync(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    conn = _get_conn()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]
    finally:
        _release_conn(conn)


async def _query(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    """在线程池中执行同步数据库查询，避免阻塞 Uvicorn 事件循环。"""
    return await run_in_threadpool(_query_sync, sql, params)


def _friendly_name(eid: str) -> tuple[str, str]:
    """给设备生成友好名称和产线编码"""
    parts = eid.split("-")
    if len(parts) == 3 and parts[0].isalpha():
        return f"产线{parts[0].upper()} 设备{parts[2]}", f"{parts[0].upper()}-{parts[1]}"
    return eid, "L01"


def _compute_thresholds(sensor_type: str) -> Dict[str, Any]:
    """返回传感器类型的五级阈值硬编码值，基于 adapters.scada_adapter.SENSOR_THRESHOLDS。"""
    cfg = SENSOR_THRESHOLDS.get(sensor_type)
    if cfg:
        return {
            "critical_high": float(cfg["critical_high"]),
            "warning_high": float(cfg["warning_high"]),
            "warning_low": float(cfg["warning_low"]),
            "critical_low": float(cfg["critical_low"]),
            "unit": str(cfg["unit"]),
            "label": SENSOR_LABELS.get(sensor_type, sensor_type),
        }
    # 兜底
    return {
        "critical_high": 100.0,
        "warning_high": 80.0,
        "warning_low": 20.0,
        "critical_low": 0.0,
        "unit": "",
        "label": SENSOR_LABELS.get(sensor_type, sensor_type),
    }


def _compute_threshold(sensor_type: str) -> float:
    """返回预警上限（warning_high）。"""
    return _compute_thresholds(sensor_type)["warning_high"]


def _estimate_oee(health_score: float) -> float:
    return round(min(100.0, max(0.0, health_score * 0.92 + 3.0)), 1)


def _estimate_mtbf(health_score: float) -> int:
    return int(round(max(10, health_score * 1.6 + 20)))


def _downsample(timestamps: List[str], values: List[float], max_points: int = 24) -> tuple[List[str], List[float]]:
    if len(timestamps) <= max_points:
        return timestamps, values
    step = len(timestamps) / max_points
    ds_ts: List[str] = []
    ds_vals: List[float] = []
    for i in range(max_points):
        idx = int(i * step)
        if idx < len(timestamps):
            ds_ts.append(timestamps[idx])
            ds_vals.append(values[idx])
    return ds_ts, ds_vals


# ---------------------------------------------------------------------------
# Pydantic 模型
# ---------------------------------------------------------------------------

class EquipmentSummary(BaseModel):
    equipment_id: str
    name: str
    line_code: str
    status: str = "running"
    health_score: float = 100.0
    sensor_types: List[str] = []


class SensorReading(BaseModel):
    sensor_type: str
    value: float
    unit: str
    threshold: float
    critical_high: float
    warning_high: float
    warning_low: float
    critical_low: float


class EquipmentDetail(EquipmentSummary):
    last_fault_time: Optional[datetime] = None
    runtime_minutes: int = 0
    sensors: List[SensorReading] = []


class SensorTrend(BaseModel):
    equipment_id: str
    sensor_type: str
    unit: str
    operation_mode: str = "normal"
    threshold: float  # 兼容旧前端：等于 warning_high
    critical_high: float
    warning_high: float
    warning_low: float
    critical_low: float
    timestamps: List[str]
    values: List[float]
    quality_codes: List[int]


class AnomalySegment(BaseModel):
    start_time: str
    end_time: str
    duration_minutes: int
    peak_value: float
    avg_value: float
    threshold: float
    level: str = "warning"  # warning | critical


class AlarmItem(BaseModel):
    time: datetime
    equipment_id: str
    alarm_code: str
    alarm_level: int
    description: str
    status: str


class WorkorderItem(BaseModel):
    workorder_id: str
    equipment_id: str
    status: str
    priority: int
    planned_start_time: Optional[datetime]
    planned_end_time: Optional[datetime]
    description: str


class GanttWorkorder(BaseModel):
    workorder_id: str
    type: str
    type_label: str
    status: str
    priority: int
    description: str
    planned_start: Optional[datetime]
    planned_end: Optional[datetime]
    actual_start: Optional[datetime]
    actual_end: Optional[datetime]
    assigned_to: Optional[str]
    progress_pct: float
    is_delayed: bool
    delay_minutes: int


class GanttEquipment(BaseModel):
    equipment_id: str
    name: str
    workorders: List[GanttWorkorder]


class GanttLine(BaseModel):
    line_code: str
    name: str
    equipments: List[GanttEquipment]


class DelayedWorkorder(BaseModel):
    workorder_id: str
    equipment_id: str
    equipment_name: str
    description: str
    priority: int
    remaining_minutes: int
    status: str


class GanttStats(BaseModel):
    total: int
    planned: int
    in_progress: int
    completed: int
    cancelled: int
    delayed: int
    completion_rate: float
    bottleneck_equipment: str
    bottleneck_reason: str


class GanttTimeRange(BaseModel):
    start: datetime
    end: datetime


class GanttResponse(BaseModel):
    time_range: GanttTimeRange
    stats: GanttStats
    delayed_list: List[DelayedWorkorder]
    by_line: List[GanttLine]


class SensorSummary(BaseModel):
    sensor_type: str
    label: str
    value: float
    unit: str
    status: str


class MiniTrend(BaseModel):
    sensor_type: str
    label: str
    timestamps: List[str]
    values: List[float]


class EquipmentOverviewItem(BaseModel):
    equipment_id: str
    name: str
    line_code: str
    status: str
    health_score: float
    oee: float
    oee_availability: float = 0.0
    oee_performance: float = 0.0
    oee_quality: float = 0.0
    mtbf_hours: int
    alarms_24h: int
    active_workorders: int
    defect_rate: float = 0.0
    completion_rate: float = 0.0
    sensors_summary: List[SensorSummary]
    mini_trend: Optional[MiniTrend] = None
    top_alarm: str = "正常运行"


class LineStats(BaseModel):
    line_code: str
    name: str
    oee: float
    equipment_count: int
    alarms_24h: int
    active_workorders: int


class RiskRankingItem(BaseModel):
    equipment_id: str
    name: str
    line_code: str
    health_score: float
    health_trend: float
    top_alarm: str
    alarms_24h: int


class OverviewSummary(BaseModel):
    total: int
    running: int
    fault: int
    maintenance: int
    idle: int
    oee_avg: float
    alarms_24h: int
    active_workorders: int
    mtbf_avg_hours: int


class EquipmentOverviewResponse(BaseModel):
    summary: OverviewSummary
    by_line: List[LineStats]
    risk_ranking: List[RiskRankingItem]
    items: List[EquipmentOverviewItem]


class SensorCompareSeries(BaseModel):
    equipment_id: str
    sensor_type: str
    label: str
    unit: str
    color: str
    timestamps: List[str]
    values: List[float]
    avg: float
    max: float
    min: float
    warning_high: float
    warning_low: float


class BaselineSeries(BaseModel):
    sensor_type: str
    label: str
    unit: str
    timestamps: List[str]
    values: List[float]
    avg: float
    upper_band: List[float]
    lower_band: List[float]


class AnomalyEvent(BaseModel):
    time: str
    equipment_id: str
    sensor_type: str
    value: float
    threshold: float
    type: str
    description: str


class SensorCompareResponse(BaseModel):
    time_range: dict
    series: List[SensorCompareSeries]
    baseline: Optional[BaselineSeries] = None
    anomalies: List[AnomalyEvent]
    correlation_matrix: List[List[float]]


# ---------------------------------------------------------------------------
# 限流器（由主应用绑定到 app.state.limiter）
# ---------------------------------------------------------------------------

limiter = Limiter(key_func=get_remote_address, default_limits=["200/minute"])
