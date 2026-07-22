from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx
import psycopg2.extras
import redis

from backend.models import (
    IncidentListItem,
    IncidentSummaryResponse,
    IncidentTimelineEvent,
    IncidentTimelineResponse,
)

logger = logging.getLogger(__name__)

_REDIS_POOL: Optional[redis.ConnectionPool] = None


def _get_redis() -> redis.Redis:
    """获取带连接池的 Redis 客户端（延迟初始化，线程安全）

    连接池配置：
     - max_connections=20: 限制并发连接数，避免耗尽文件描述符
     - retry_on_timeout=True: 超时自动重试一次（网络抖动容错）
     - socket_connect_timeout=3s: 连接超时（Redis 响应时间通常 <1ms）
     - socket_timeout=5s: 命令超时（长命令如 UNLINK 大量键时需宽限）
    """
    global _REDIS_POOL
    if _REDIS_POOL is None:
        _REDIS_POOL = redis.ConnectionPool(
            host=os.environ.get("REDIS_HOST", "redis"),
            port=int(os.environ.get("REDIS_PORT", "6379")),
            db=int(os.environ.get("REDIS_DB", "0")),
            password=os.environ.get("REDIS_PASSWORD"),
            max_connections=20,
            socket_connect_timeout=3.0,
            socket_timeout=5.0,
            retry_on_timeout=True,
            decode_responses=True,
        )
    return redis.Redis(connection_pool=_REDIS_POOL)


def _sync_incident_to_graph(row: Dict[str, Any]) -> None:
    """把事件中的工单/维修记录同步到知识图谱（非阻塞）"""
    try:
        with httpx.Client(timeout=5) as client:
            client.post(
                "http://mfgbrain:8080/internal/sync-incident-to-graph",
                json={
                    "correlation_id": row.get("correlation_id"),
                    "equipment_id": row["equipment_id"],
                    "workorder_id": row.get("workorder_id"),
                    "maintenance_id": row.get("maintenance_id"),
                },
            )
    except Exception as exc:
        logger.warning("Sync incident to graph failed: %s", exc)


def _cache_key_list(equipment_id: Optional[str], status: Optional[str], page: int) -> str:
    return f"incidents:list:{equipment_id or 'all'}:{status or 'all'}:{page}"


def _cache_key_timeline(incident_id: str) -> str:
    return f"incidents:timeline:{incident_id}"


def _cache_key_summary(equipment_id: str) -> str:
    return f"incidents:summary:{equipment_id}"


def _cache_key_last_aggregation(equipment_id: Optional[str]) -> str:
    return f"incidents:last_aggregation:{equipment_id or 'all'}"


def _invalidate_incident_cache(equipment_id: str) -> None:
    """设备相关的事件缓存失效（使用 SCAN 避免阻塞 Redis）"""
    try:
        pattern = f"incidents:list:{equipment_id}:*"
        keys: List[str] = []
        cursor = 0
        while True:
            cursor, batch = _get_redis().scan(cursor=cursor, match=pattern, count=100)
            keys.extend(batch)
            if cursor == 0:
                break

        keys.append(f"incidents:summary:{equipment_id}")
        if keys:
            # 使用 UNLINK 非阻塞删除，并按 500 一批避免单次命令过长
            for i in range(0, len(keys), 500):
                _get_redis().unlink(*keys[i : i + 500])
    except Exception as exc:
        logger.warning("Failed to invalidate incident cache: %s", exc)


def _generate_incident_id() -> str:
    today = date.today().strftime("%Y%m%d")
    return f"INC-{today}-{uuid.uuid4().hex[:8]}"


def _status_from_records(
    workorders: List[Dict[str, Any]],
    maintenances: List[Dict[str, Any]],
) -> str:
    has_completed = any(
        m.get("status") == "completed" or m.get("completed_at") for m in maintenances
    )
    if has_completed:
        return "resolved"
    has_open_wo = any(
        wo.get("status") not in ("cancelled", "closed") for wo in workorders
    )
    if has_open_wo:
        return "in_progress"
    return "open"


def _title_and_scenario(alarms: List[Dict[str, Any]]) -> Tuple[str, Optional[str]]:
    if not alarms:
        return "未知异常事件", None
    code = alarms[0].get("alarm_code", "UNKNOWN")
    scenario_map = {
        "TEMP_HIGH_01": ("设备过热事件", "overheat"),
        "VIB_HIGH_01": ("振动异常事件", "vibration_spike"),
        "PRES_LOW_01": ("压力下降事件", "pressure_drop"),
    }
    return scenario_map.get(code, (f"{code} 异常事件", None))


def _aggregate_incidents(
    alarms: List[Dict[str, Any]],
    workorders: List[Dict[str, Any]],
    maintenances: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Group rows by correlation_id; fallback to equipment+code+30min window."""
    by_corr: Dict[str, Dict[str, Any]] = {}
    heuristic_groups: List[Dict[str, Any]] = []

    for a in alarms:
        corr = a.get("correlation_id")
        if not corr:
            continue
        if corr not in by_corr:
            by_corr[corr] = {
                "correlation_id": corr,
                "equipment_id": a["equipment_id"],
                "alarms": [],
                "workorders": [],
                "maintenances": [],
            }
        by_corr[corr]["alarms"].append(a)

    for wo in workorders:
        corr = wo.get("correlation_id")
        if corr and corr in by_corr:
            by_corr[corr]["workorders"].append(wo)

    for m in maintenances:
        corr = m.get("correlation_id")
        if corr and corr in by_corr:
            by_corr[corr]["maintenances"].append(m)

    orphaned = [a for a in alarms if not a.get("correlation_id")]
    orphaned.sort(key=lambda x: x["time"])
    for a in orphaned:
        placed = False
        ts = a["time"]
        for g in heuristic_groups:
            if (
                g["equipment_id"] == a["equipment_id"]
                and g["alarm_code"] == a["alarm_code"]
                and abs((ts - g["alarms"][-1]["time"]).total_seconds()) <= 1800
            ):
                g["alarms"].append(a)
                placed = True
                break
        if not placed:
            heuristic_groups.append(
                {
                    "correlation_id": None,
                    "equipment_id": a["equipment_id"],
                    "alarm_code": a["alarm_code"],
                    "alarms": [a],
                    "workorders": [],
                    "maintenances": [],
                }
            )

    all_groups = list(by_corr.values()) + heuristic_groups
    return all_groups


def _build_incident_row(group: Dict[str, Any]) -> Dict[str, Any]:
    alarms = sorted(group["alarms"], key=lambda x: x["time"])
    workorders = sorted(
        group["workorders"],
        key=lambda x: x.get("planned_start_time")
        or datetime.min.replace(tzinfo=timezone.utc),
    )
    maintenances = sorted(
        group["maintenances"],
        key=lambda x: x.get("started_at")
        or datetime.min.replace(tzinfo=timezone.utc),
    )

    title, scenario = _title_and_scenario(alarms)
    started_at = alarms[0]["time"]
    resolved_at = None
    if maintenances:
        last = maintenances[-1]
        resolved_at = last.get("completed_at") or last.get("started_at")

    return {
        "incident_id": _generate_incident_id(),
        "correlation_id": group.get("correlation_id"),
        "equipment_id": group["equipment_id"],
        "title": title,
        "scenario": scenario,
        "status": _status_from_records(workorders, maintenances),
        "started_at": started_at,
        "resolved_at": resolved_at,
        "alarm_count": len(alarms),
        "workorder_id": workorders[0]["workorder_id"] if workorders else None,
        "maintenance_id": maintenances[0]["record_id"] if maintenances else None,
    }


def _persist_incident(cur: Any, row: Dict[str, Any]) -> None:
    cur.execute(
        """
        INSERT INTO incidents (
            incident_id, correlation_id, equipment_id, title, scenario, status,
            started_at, resolved_at, alarm_count, workorder_id, maintenance_id
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (incident_id) DO UPDATE SET
            status = EXCLUDED.status,
            resolved_at = EXCLUDED.resolved_at,
            alarm_count = EXCLUDED.alarm_count,
            workorder_id = EXCLUDED.workorder_id,
            maintenance_id = EXCLUDED.maintenance_id,
            updated_at = NOW()
        """,
        (
            row["incident_id"],
            row.get("correlation_id"),
            row["equipment_id"],
            row["title"],
            row.get("scenario"),
            row["status"],
            row["started_at"],
            row.get("resolved_at"),
            row["alarm_count"],
            row.get("workorder_id"),
            row.get("maintenance_id"),
        ),
    )
    _sync_incident_to_graph(row)


def _resolve_expired_incidents(cur: Any, equipment_id: Optional[str], cutoff: datetime) -> set[str]:
    """Mark open/in_progress incidents older than cutoff as resolved. Returns affected equipment ids."""
    eq_filter = ""
    params: Dict[str, Any] = {"cutoff": cutoff}
    if equipment_id:
        eq_filter = "AND equipment_id = %(equipment_id)s"
        params["equipment_id"] = equipment_id

    cur.execute(
        f"""
        UPDATE incidents
        SET status = 'resolved', resolved_at = NOW(), updated_at = NOW()
        WHERE status IN ('open', 'in_progress')
          AND started_at < %(cutoff)s
          {eq_filter}
        RETURNING equipment_id
        """,
        params,
    )
    affected = {r[0] for r in cur.fetchall()}
    if affected:
        logger.info("Resolved %d expired incident(s) for equipment %s", cur.rowcount, equipment_id or "all")
    return affected


def ensure_incidents_for_equipment(
    conn: Any,
    equipment_id: Optional[str] = None,
    lookback_hours: int = 24,
) -> int:
    """Aggregate raw data and persist incidents for equipment. Returns count created."""
    since = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    params: Dict[str, Any] = {"since": since}
    eq_filter = ""
    if equipment_id:
        eq_filter = "AND equipment_id = %(equipment_id)s"
        params["equipment_id"] = equipment_id

    with conn.cursor() as cur:
        # Always resolve expired incidents before reading summaries,
        # regardless of the aggregation cache.
        expired_eq = _resolve_expired_incidents(cur, equipment_id, since)
        for eq_id in expired_eq:
            _invalidate_incident_cache(eq_id)

        last_agg_key = _cache_key_last_aggregation(equipment_id)
        if _get_redis().exists(last_agg_key):
            conn.commit()
            return 0

        cur.execute(
            f"""
            SELECT time, equipment_id, alarm_code, alarm_level, description, status, correlation_id
            FROM scada_alarms
            WHERE time >= %(since)s {eq_filter}
            ORDER BY time
            """,
            params,
        )
        alarms = [
            {
                "time": r[0],
                "equipment_id": r[1],
                "alarm_code": r[2],
                "alarm_level": r[3],
                "description": r[4],
                "status": r[5],
                "correlation_id": r[6],
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            f"""
            SELECT workorder_id, equipment_id, status, planned_start_time, actual_start_time, correlation_id
            FROM mes_workorders
            WHERE planned_start_time >= %(since)s {eq_filter}
            ORDER BY planned_start_time
            """,
            params,
        )
        workorders = [
            {
                "workorder_id": r[0],
                "equipment_id": r[1],
                "status": r[2],
                "planned_start_time": r[3],
                "actual_start_time": r[4],
                "correlation_id": r[5],
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            f"""
            SELECT record_id, equipment_id, status, started_at, completed_at, correlation_id
            FROM maintenance_records
            WHERE started_at >= %(since)s {eq_filter}
            ORDER BY started_at
            """,
            params,
        )
        maintenances = [
            {
                "record_id": r[0],
                "equipment_id": r[1],
                "status": r[2],
                "started_at": r[3],
                "completed_at": r[4],
                "correlation_id": r[5],
            }
            for r in cur.fetchall()
        ]

        groups = _aggregate_incidents(alarms, workorders, maintenances)
        created = 0
        affected_equipment: set[str] = set()
        for g in groups:
            corr = g.get("correlation_id")
            if corr:
                cur.execute(
                    "SELECT incident_id FROM incidents WHERE correlation_id = %s LIMIT 1",
                    (corr,),
                )
                if cur.fetchone():
                    continue
            row = _build_incident_row(g)
            _persist_incident(cur, row)
            created += 1
            affected_equipment.add(row["equipment_id"])
        conn.commit()

        for eq_id in affected_equipment:
            _invalidate_incident_cache(eq_id)

    _get_redis().setex(last_agg_key, 300, "1")
    return created


def list_incidents(
    conn: Any,
    equipment_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 20,
    offset: int = 0,
) -> Tuple[List[IncidentListItem], int]:
    ensure_incidents_for_equipment(conn, equipment_id=equipment_id)

    page = offset // limit
    cache_key = _cache_key_list(equipment_id, status, page)
    cached = _get_redis().get(cache_key)
    if cached:
        data = json.loads(cached)
        return [IncidentListItem(**i) for i in data["items"]], data["total"]

    where = ["TRUE"]
    params: Dict[str, Any] = {"limit": limit, "offset": offset}
    if equipment_id:
        where.append("i.equipment_id = %(equipment_id)s")
        params["equipment_id"] = equipment_id
    if status:
        where.append("i.status = %(status)s")
        params["status"] = status

    where_sql = " AND ".join(where)

    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT i.incident_id, i.equipment_id, e.name,
                   i.title, i.status, i.started_at, i.resolved_at,
                   i.alarm_count, i.workorder_id
            FROM incidents i
            LEFT JOIN equipment_master e ON i.equipment_id = e.equipment_id
            WHERE {where_sql}
            ORDER BY i.started_at DESC
            LIMIT %(limit)s OFFSET %(offset)s
            """,
            params,
        )
        rows = cur.fetchall()

        cur.execute(
            f"""
            SELECT COUNT(*) FROM incidents i WHERE {where_sql}
            """,
            params,
        )
        total = cur.fetchone()[0]

    items: List[IncidentListItem] = []
    for r in rows:
        started = r[5]
        resolved = r[6]
        duration = None
        if resolved and started:
            duration = int((resolved - started).total_seconds() // 60)
        items.append(
            IncidentListItem(
                incident_id=r[0],
                equipment_id=r[1],
                equipment_name=r[2],
                title=r[3],
                status=r[4],
                started_at=started,
                duration_minutes=duration,
                alarm_count=r[7] or 0,
                workorder_id=r[8],
            )
        )

    _get_redis().setex(
        cache_key,
        300,
        json.dumps(
            {"items": [i.model_dump() for i in items], "total": total},
            default=str,
        ),
    )
    return items, total


def get_incident_timeline(
    conn: Any,
    incident_id: str,
) -> Optional[IncidentTimelineResponse]:
    cache_key = _cache_key_timeline(incident_id)
    cached = _get_redis().get(cache_key)
    if cached:
        data = json.loads(cached)
        return IncidentTimelineResponse(**data)

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT incident_id, correlation_id, equipment_id, title, status, started_at
            FROM incidents WHERE incident_id = %s
            """,
            (incident_id,),
        )
        row = cur.fetchone()
        if not row:
            return None

        (
            incident_id,
            correlation_id,
            equipment_id,
            title,
            status,
            started_at,
        ) = row

        events: List[IncidentTimelineEvent] = []
        events.append(
            IncidentTimelineEvent(
                type="anomaly_start",
                timestamp=started_at,
                title="异常开始",
                description=f"设备 {equipment_id} 出现异常",
            )
        )

        cur.execute(
            """
            SELECT time, alarm_code, alarm_level, description
            FROM scada_alarms
            WHERE (correlation_id = %s OR (correlation_id IS NULL AND equipment_id = %s AND time >= %s))
            ORDER BY time
            """,
            (correlation_id, equipment_id, started_at),
        )
        alarms = cur.fetchall()
        if alarms:
            events.append(
                IncidentTimelineEvent(
                    type="alarm",
                    timestamp=alarms[0][0],
                    title="触发报警",
                    description=f"{alarms[0][1]} 等共 {len(alarms)} 次报警",
                    data={"alarm_code": alarms[0][1], "count": len(alarms)},
                )
            )

        cur.execute(
            """
            SELECT workorder_id, status, planned_start_time
            FROM mes_workorders
            WHERE (correlation_id = %s OR (correlation_id IS NULL AND equipment_id = %s AND planned_start_time >= %s))
            ORDER BY planned_start_time
            """,
            (correlation_id, equipment_id, started_at),
        )
        wo_rows = cur.fetchall()
        for wo in wo_rows:
            events.append(
                IncidentTimelineEvent(
                    type="workorder",
                    timestamp=wo[2] or started_at,
                    title="生成工单",
                    description=f"{wo[0]} [{wo[1]}]",
                    data={"workorder_id": wo[0], "status": wo[1]},
                )
            )

        cur.execute(
            """
            SELECT pattern_id FROM incidents WHERE incident_id = %s
            """,
            (incident_id,),
        )
        pattern_row = cur.fetchone()
        if pattern_row and pattern_row[0]:
            events.append(
                IncidentTimelineEvent(
                    type="diagnosis",
                    timestamp=started_at,
                    title="知识图谱诊断",
                    description="已匹配故障模式",
                    data={"pattern_id": pattern_row[0]},
                )
            )

        cur.execute(
            """
            SELECT record_id, status, started_at, completed_at, description
            FROM maintenance_records
            WHERE (correlation_id = %s OR (correlation_id IS NULL AND equipment_id = %s AND started_at >= %s))
            ORDER BY started_at
            """,
            (correlation_id, equipment_id, started_at),
        )
        mr_rows = cur.fetchall()
        for mr in mr_rows:
            completed = mr[3]
            events.append(
                IncidentTimelineEvent(
                    type="maintenance",
                    timestamp=completed or mr[2] or started_at,
                    title="维修完成" if completed else "维修中",
                    description=mr[4] or "",
                    data={"maintenance_id": mr[0], "status": mr[1]},
                )
            )

    events.sort(key=lambda e: e.timestamp)
    timeline = IncidentTimelineResponse(
        incident_id=incident_id,
        correlation_id=correlation_id,
        equipment_id=equipment_id,
        title=title,
        status=status,
        events=events,
    )
    _get_redis().setex(
        cache_key,
        300,
        json.dumps(timeline.model_dump(), default=str),
    )
    return timeline


def get_equipment_incident_summary(
    conn: Any,
    equipment_id: str,
) -> IncidentSummaryResponse:
    ensure_incidents_for_equipment(conn, equipment_id=equipment_id)

    cache_key = _cache_key_summary(equipment_id)
    cached = _get_redis().get(cache_key)
    if cached:
        data = json.loads(cached)
        return IncidentSummaryResponse(**data)

    today = date.today()
    since_24h = datetime.now(timezone.utc) - timedelta(hours=24)
    with conn.cursor() as cur:
        # 聚合查询：一次 JOIN 即可统计所有 open incident 的告警等级
        cur.execute(
            """
            WITH open_incidents AS (
                SELECT incident_id, correlation_id, started_at
                FROM incidents
                WHERE equipment_id = %s AND status IN ('open', 'in_progress')
                  AND started_at >= %s
            )
            SELECT
                COUNT(*) AS open_count,
                COUNT(*) FILTER (WHERE max_level = 3) AS critical_count,
                COUNT(*) FILTER (WHERE max_level = 2) AS warning_count
            FROM (
                SELECT
                    oi.incident_id,
                    MAX(a.alarm_level) AS max_level
                FROM open_incidents oi
                LEFT JOIN scada_alarms a ON (
                    a.correlation_id = oi.correlation_id
                    OR (
                        oi.correlation_id IS NULL
                        AND a.equipment_id = %s
                        AND a.time BETWEEN oi.started_at - INTERVAL '30 minutes'
                                       AND oi.started_at + INTERVAL '30 minutes'
                    )
                )
                GROUP BY oi.incident_id
            ) sub
            """,
            (equipment_id, since_24h, equipment_id),
        )
        agg_row = cur.fetchone()
        open_count = agg_row[0] or 0
        critical_count = agg_row[1] or 0
        warning_count = agg_row[2] or 0

        cur.execute(
            """
            SELECT COUNT(*) FROM incidents
            WHERE equipment_id = %s AND status = 'resolved' AND started_at::date = %s
            """,
            (equipment_id, today),
        )
        resolved_today = cur.fetchone()[0]

        cur.execute(
            """
            SELECT i.incident_id, i.equipment_id, e.name,
                   i.title, i.status, i.started_at, i.resolved_at,
                   i.alarm_count, i.workorder_id
            FROM incidents i
            LEFT JOIN equipment_master e ON i.equipment_id = e.equipment_id
            WHERE i.equipment_id = %s
            ORDER BY i.started_at DESC
            LIMIT 1
            """,
            (equipment_id,),
        )
        row = cur.fetchone()

    latest = None
    if row:
        latest = IncidentListItem(
            incident_id=row[0],
            equipment_id=row[1],
            equipment_name=row[2],
            title=row[3],
            status=row[4],
            started_at=row[5],
            duration_minutes=None,
            alarm_count=row[7] or 0,
            workorder_id=row[8],
        )

    result = IncidentSummaryResponse(
        equipment_id=equipment_id,
        open_incidents=open_count,
        critical_incidents=critical_count,
        warning_incidents=warning_count,
        resolved_today=resolved_today,
        risk_level="normal",
        latest_incident=latest,
    )
    _get_redis().setex(
        cache_key,
        300,
        json.dumps(result.model_dump(), default=str),
    )
    return result
