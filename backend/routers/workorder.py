"""backend/routers/workorder.py — 工单列表 / 甘特图路由"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query, Request

from backend.deps import (
    _friendly_name,
    _query,
    limiter,
    DelayedWorkorder,
    GanttEquipment,
    GanttLine,
    GanttResponse,
    GanttStats,
    GanttTimeRange,
    GanttWorkorder,
    WorkorderItem,
)
from backend.auth import get_current_user, UserInfo
from backend.pagination import PaginatedResponse, parse_pagination

router = APIRouter()


@router.get("/api/v1/workorders", response_model=PaginatedResponse[WorkorderItem])
@limiter.limit("60/minute")
async def list_workorders(
    request: Request,
    status: Optional[str] = None,
    equipment_id: Optional[str] = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=500),
    user: UserInfo = Depends(get_current_user),
):
    offset, limit = parse_pagination(offset, limit)
    conditions = []
    params: list = []
    if status:
        conditions.append("status = %s")
        params.append(status)
    if equipment_id:
        conditions.append("equipment_id = %s")
        params.append(equipment_id)

    where = " AND ".join(conditions) if conditions else "1=1"

    total_row = await _query(f"SELECT COUNT(*) as cnt FROM mes_workorders WHERE {where}", tuple(params))
    total = total_row[0]["cnt"] if total_row else 0

    rows = await _query(
        f"SELECT * FROM mes_workorders WHERE {where} ORDER BY planned_start_time DESC LIMIT %s OFFSET %s",
        tuple(params + [limit, offset]),
    )
    return PaginatedResponse.from_list([WorkorderItem(**r) for r in rows], total, offset, limit)


@router.get("/api/v1/workorders/gantt", response_model=GanttResponse)
@limiter.limit("30/minute")
async def workorders_gantt(
    request: Request,
    days: int = Query(default=3, ge=1, le=14),
    user: UserInfo = Depends(get_current_user),
):
    """工单甘特图聚合接口：统计、延期预警、按产线/设备分层的工单甘特图数据"""
    now = datetime.now(timezone.utc)
    start_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end_time = start_of_day + timedelta(days=days)

    rows = await _query(
        "SELECT * FROM mes_workorders "
        "WHERE (planned_end_time >= %s AND planned_start_time <= %s) "
        "OR status IN ('planned', 'in_progress') "
        "ORDER BY equipment_id, planned_start_time",
        (start_of_day.isoformat(), end_time.isoformat()),
    )

    eq_rows = await _query(
        "SELECT DISTINCT equipment_id FROM scada_sensor_data ORDER BY equipment_id"
    )
    all_eq_ids = [r["equipment_id"] for r in eq_rows]

    eq_wo_count: Dict[str, int] = {}
    line_map: Dict[str, Dict[str, Any]] = {}
    delayed_list: List[DelayedWorkorder] = []
    status_counts = {"planned": 0, "in_progress": 0, "completed": 0, "cancelled": 0, "delayed": 0}

    for r in rows:
        eid = r["equipment_id"]
        eq_wo_count[eid] = eq_wo_count.get(eid, 0) + 1

        status = r["status"]
        status_counts[status] = status_counts.get(status, 0) + 1

        planned_end = r["planned_end_time"]
        is_delayed = False
        delay_minutes = 0
        if planned_end and now > planned_end and status in ("planned", "in_progress"):
            is_delayed = True
            delay_minutes = int((now - planned_end).total_seconds() / 60)
            status_counts["delayed"] = status_counts.get("delayed", 0) + 1

            name, _ = _friendly_name(eid)
            remaining = 0 if is_delayed else max(0, int((planned_end - now).total_seconds() / 60))
            delayed_list.append(DelayedWorkorder(
                workorder_id=r["workorder_id"],
                equipment_id=eid,
                equipment_name=name,
                description=r.get("description", ""),
                priority=r.get("priority", 3),
                remaining_minutes=remaining,
                status=status,
            ))

        name, lc = _friendly_name(eid)
        if lc not in line_map:
            line_map[lc] = {
                "line_code": lc,
                "name": f"产线{lc.split('-')[0]}",
                "equipments": {},
            }
        if eid not in line_map[lc]["equipments"]:
            line_map[lc]["equipments"][eid] = {
                "equipment_id": eid,
                "name": name,
                "workorders": [],
            }

        progress_pct = 0.0
        if status == "completed":
            progress_pct = 100.0
        elif status == "in_progress":
            ps = r["planned_start_time"]
            pe = r["planned_end_time"]
            if ps and pe and pe > ps:
                total = (pe - ps).total_seconds()
                elapsed = (now - ps).total_seconds()
                progress_pct = min(100.0, max(0.0, elapsed / total * 100))

        wo_type = "production"
        type_label = "生产"
        desc = r.get("description", "")
        if "维修" in desc or "维护" in desc or "保养" in desc:
            wo_type = "maintenance"
            type_label = "维修"
        elif "质量" in desc or "检测" in desc:
            wo_type = "quality"
            type_label = "质检"

        gw = GanttWorkorder(
            workorder_id=r["workorder_id"],
            type=wo_type,
            type_label=type_label,
            status=status,
            priority=r.get("priority", 3),
            description=desc,
            planned_start=r["planned_start_time"],
            planned_end=r["planned_end_time"],
            actual_start=r.get("actual_start_time"),
            actual_end=r.get("actual_end_time"),
            assigned_to=r.get("assigned_to"),
            progress_pct=round(progress_pct, 1),
            is_delayed=is_delayed,
            delay_minutes=delay_minutes,
        )
        line_map[lc]["equipments"][eid]["workorders"].append(gw)

    by_line: List[GanttLine] = []
    for lc, ld in sorted(line_map.items()):
        equipments: List[GanttEquipment] = []
        for eid, ed in sorted(ld["equipments"].items()):
            equipments.append(GanttEquipment(
                equipment_id=eid,
                name=ed["name"],
                workorders=ed["workorders"],
            ))
        by_line.append(GanttLine(
            line_code=lc,
            name=ld["name"],
            equipments=equipments,
        ))

    total = len(rows)
    completed = status_counts.get("completed", 0)
    completion_rate = round(completed / total * 100, 1) if total > 0 else 0.0

    bottleneck_eq = ""
    bottleneck_reason = ""
    if eq_wo_count:
        bottleneck_eq = max(eq_wo_count, key=eq_wo_count.get)
        bottleneck_reason = f"排队工单最多 ({eq_wo_count[bottleneck_eq]} 条)"

    delayed_list.sort(key=lambda x: x.priority)
    delayed_list = delayed_list[:10]

    stats = GanttStats(
        total=total,
        planned=status_counts.get("planned", 0),
        in_progress=status_counts.get("in_progress", 0),
        completed=completed,
        cancelled=status_counts.get("cancelled", 0),
        delayed=status_counts.get("delayed", 0),
        completion_rate=completion_rate,
        bottleneck_equipment=bottleneck_eq,
        bottleneck_reason=bottleneck_reason,
    )

    return GanttResponse(
        time_range=GanttTimeRange(start=start_of_day, end=end_time),
        stats=stats,
        delayed_list=delayed_list,
        by_line=by_line,
    )
