"""backend/routers/equipment.py — 设备列表 / 详情 / 传感器清单路由"""
import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from backend.deps import (
    _compute_threshold,
    _compute_thresholds,
    _friendly_name,
    _query,
    limiter,
    EquipmentDetail,
    EquipmentSummary,
    SensorReading,
)
from backend.auth import get_current_user, UserInfo
from backend.pagination import PaginatedResponse, parse_pagination

router = APIRouter()


@router.get("/api/v1/equipments", response_model=PaginatedResponse[EquipmentSummary])
@limiter.limit("60/minute")
async def list_equipments(
    request: Request,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=500),
    user: UserInfo = Depends(get_current_user),
):
    """从设备主数据获取设备列表（分页）"""
    offset, limit = parse_pagination(offset, limit)
    total_row = await _query(
        "SELECT COUNT(*) AS cnt FROM equipment_master "
        "WHERE sensors IS NOT NULL AND sensors <> '[]'::jsonb"
    )
    total = total_row[0]["cnt"] if total_row else 0

    rows = await _query(
        "SELECT equipment_id, sensors FROM equipment_master "
        "WHERE sensors IS NOT NULL AND sensors <> '[]'::jsonb "
        "ORDER BY equipment_id LIMIT %s OFFSET %s",
        (limit, offset),
    )

    items = []
    for r in rows:
        sc = r["sensors"]
        if isinstance(sc, str):
            sc = json.loads(sc)
        items.append(
            EquipmentSummary(
                equipment_id=r["equipment_id"],
                name=_friendly_name(r["equipment_id"])[0],
                line_code=_friendly_name(r["equipment_id"])[1],
                status="running",
                health_score=100.0,
                sensor_types=sc or [],
            )
        )
    return PaginatedResponse.from_list(items, total, offset, limit)


@router.get("/api/v1/equipment/{equipment_id}", response_model=EquipmentDetail)
async def get_equipment(equipment_id: str, user: UserInfo = Depends(get_current_user)):
    """获取单台设备详情（含最新传感器读数、最近故障时间、运行时长）"""
    meta_rows = await _query(
        "SELECT sensors FROM equipment_master WHERE equipment_id = %s",
        (equipment_id,),
    )
    if not meta_rows:
        raise HTTPException(status_code=404, detail="Equipment not found")

    sensors_cfg = meta_rows[0]["sensors"]
    if isinstance(sensors_cfg, str):
        sensors_cfg = json.loads(sensors_cfg)

    sensor_rows = await _query(
        "SELECT DISTINCT ON (sensor_type) sensor_type, value, time "
        "FROM scada_sensor_data WHERE equipment_id = %s "
        "ORDER BY sensor_type, time DESC",
        (equipment_id,),
    )
    latest_by_type = {r["sensor_type"]: r for r in sensor_rows}

    sensors = []
    for st in sensors_cfg or []:
        th = _compute_thresholds(st)
        r = latest_by_type.get(st)
        sensors.append(
            SensorReading(
                sensor_type=st,
                value=float(r["value"]) if r else 0.0,
                unit=th["unit"],
                threshold=th["warning_high"],
                critical_high=th["critical_high"],
                warning_high=th["warning_high"],
                warning_low=th["warning_low"],
                critical_low=th["critical_low"],
            )
        )

    fault_rows = await _query(
        "SELECT MAX(time) as last_fault_time FROM scada_alarms WHERE equipment_id = %s",
        (equipment_id,),
    )
    last_fault_time = fault_rows[0]["last_fault_time"] if fault_rows else None

    since = datetime.now(timezone.utc) - timedelta(hours=24)
    alarm_rows = await _query(
        "SELECT alarm_level FROM scada_alarms WHERE equipment_id = %s AND time >= %s",
        (equipment_id, since.isoformat()),
    )
    critical = sum(1 for r in alarm_rows if r.get("alarm_level") == 3)
    warning = sum(1 for r in alarm_rows if r.get("alarm_level") == 2)
    health_score = max(30.0, 100.0 - critical * 8.0 - warning * 3.0)
    status = "running"
    if critical >= 5:
        status = "fault"
    elif critical >= 1 or warning >= 3:
        status = "idle"

    runtime_rows = await _query(
        "SELECT MIN(time) as start_time FROM scada_sensor_data "
        "WHERE equipment_id = %s AND time >= %s",
        (equipment_id, since.isoformat()),
    )
    runtime_minutes = 0
    start_time = runtime_rows[0]["start_time"] if runtime_rows else None
    if start_time:
        runtime_minutes = int((datetime.now(timezone.utc) - start_time).total_seconds() // 60)

    name, line_code = _friendly_name(equipment_id)
    return EquipmentDetail(
        equipment_id=equipment_id,
        name=name,
        line_code=line_code,
        status=status,
        health_score=round(health_score, 1),
        last_fault_time=last_fault_time,
        runtime_minutes=runtime_minutes,
        sensors=sensors,
    )


@router.get("/api/v1/equipment/{equipment_id}/sensors")
async def list_equipment_sensors(equipment_id: str, user: UserInfo = Depends(get_current_user)):
    """返回某设备所有传感器类型及阈值（以 equipment_master 为准，避免历史脏数据）"""
    meta_rows = await _query(
        "SELECT sensors FROM equipment_master WHERE equipment_id = %s",
        (equipment_id,),
    )
    if not meta_rows:
        raise HTTPException(status_code=404, detail="Equipment not found")

    sensors = meta_rows[0]["sensors"]
    if isinstance(sensors, str):
        sensors = json.loads(sensors)

    result = []
    for st in sensors or []:
        th = _compute_thresholds(st)
        result.append({
            "sensor_type": st,
            "label": th["label"],
            "unit": th["unit"],
            "threshold": _compute_threshold(st),
        })
    return result
