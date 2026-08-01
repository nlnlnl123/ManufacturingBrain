"""backend/routers/incident.py — 异常事件 / 时间线 / 事件摘要路由"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.deps import _get_conn, _release_conn
from backend.auth import get_current_user, UserInfo
from backend.models import (
    IncidentListResponse,
    IncidentSummaryResponse,
    IncidentTimelineResponse,
)
from backend.repository.incidents import (
    get_equipment_incident_summary,
    get_incident_timeline,
    list_incidents,
)

router = APIRouter()


@router.get("/api/v1/incidents", response_model=IncidentListResponse)
async def get_incidents(
    equipment_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: UserInfo = Depends(get_current_user),
):
    """查询异常事件列表（懒创建：首次查询时自动聚合写入 incidents 表）"""
    conn = _get_conn()
    try:
        items, total = list_incidents(conn, equipment_id, status, limit, offset)
        return {"items": items, "total": total}
    finally:
        _release_conn(conn)


@router.get("/api/v1/incidents/{incident_id}/timeline", response_model=IncidentTimelineResponse)
async def get_incident_timeline_endpoint(
    incident_id: str,
    user: UserInfo = Depends(get_current_user),
):
    """查询单个事件的故事时间线"""
    conn = _get_conn()
    try:
        timeline = get_incident_timeline(conn, incident_id)
        if not timeline:
            raise HTTPException(status_code=404, detail="incident not found")
        return timeline
    finally:
        _release_conn(conn)


@router.get("/api/v1/equipment/{equipment_id}/incidents/summary", response_model=IncidentSummaryResponse)
async def get_equipment_incidents_summary(
    equipment_id: str,
    user: UserInfo = Depends(get_current_user),
):
    """查询设备的事件摘要（用于设备卡片徽章）"""
    conn = _get_conn()
    try:
        return get_equipment_incident_summary(conn, equipment_id)
    finally:
        _release_conn(conn)
