"""backend/routers/alarm.py — 报警列表路由"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request

from backend.deps import _query, limiter, AlarmItem
from backend.auth import get_current_user, UserInfo
from backend.pagination import PaginatedResponse, parse_pagination

router = APIRouter()


@router.get("/api/v1/alarms", response_model=PaginatedResponse[AlarmItem])
@limiter.limit("60/minute")
async def list_alarms(
    request: Request,
    equipment_id: Optional[str] = None,
    alarm_level: Optional[int] = None,
    hours: int = Query(default=24, ge=1, le=168),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=500),
    user: UserInfo = Depends(get_current_user),
):
    offset, limit = parse_pagination(offset, limit)
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    conditions = ["time >= %s"]
    params: list = [since.isoformat()]
    if equipment_id:
        conditions.append("equipment_id = %s")
        params.append(equipment_id)
    if alarm_level:
        conditions.append("alarm_level = %s")
        params.append(alarm_level)

    where = " AND ".join(conditions)

    total_row = await _query(f"SELECT COUNT(*) as cnt FROM scada_alarms WHERE {where}", tuple(params))
    total = total_row[0]["cnt"] if total_row else 0

    rows = await _query(
        f"SELECT * FROM scada_alarms WHERE {where} ORDER BY time DESC LIMIT %s OFFSET %s",
        tuple(params + [limit, offset]),
    )
    return PaginatedResponse.from_list([AlarmItem(**r) for r in rows], total, offset, limit)
