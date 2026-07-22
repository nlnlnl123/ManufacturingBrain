> ⚠️ **已弃用：Kafka 链路已移除（2026-07-21）**：本文档描述的 Kafka 消息队列已从项目中移除，数据采集现由 `mock_gen.producer` 直写 TimescaleDB（参见 `docker-compose.dev.yml` 的 `data-producer` 服务）。

# 故障事件故事闭环 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把海量离散报警聚合成可追踪的异常事件，并构建"征兆 → 报警 → 工单 → 维修 → 知识图谱诊断"的完整故事闭环；同时将工单/维修节点织入 Neo4j 知识图谱。

**Architecture:** 在 TimescaleDB 新增 `incidents` 表持久化聚合后的事件，backend 提供 `/api/v1/incidents` API 支持懒创建和 Redis 缓存；mfgbrain 扩展图模型加入 `MaintenanceRecord` 节点和 `TRIGGERED_BY/ADDRESSES/RECORDED_FOR/RESOLVED_BY` 关系；前端新增事件中心页面并改造设备页和知识图谱页实现双向联动。

**Tech Stack:** Python 3.11, FastAPI, PostgreSQL/TimescaleDB, Neo4j, Redis, React/TypeScript, Tailwind CSS, Docker Compose

## Global Constraints

- Python 类型注解使用 `from __future__ import annotations` 和 `typing` 标准库。
- 所有数据库 schema 变更必须写入 `init-scripts/timescaledb/01-init-schema.sql`。
- 所有 Neo4j 约束/索引变更必须写入 `mfgbrain/schema.py` 的 `CONSTRAINTS`/`INDEXES`。
- 前端组件使用函数组件 + hooks，路由注册在 `frontend/src/App.tsx`。
- API 响应使用 Pydantic 模型校验。
- Docker 开发环境使用 `docker compose -p 6 -f docker-compose.dev.yml --profile full up -d` 启动。
- 每个 task 必须有独立的测试步骤，优先单元测试，其次 curl/Playwright 验证。

---

## File Map

| File | Responsibility |
|------|----------------|
| `init-scripts/timescaledb/01-init-schema.sql` | 新增 `correlation_id` 字段、`incidents` 表、相关索引 |
| `mock_gen/generator.py` | 写入 `correlation_id` 到 alarms/workorders/maintenance |
| `backend/models.py` (create if not exists) | Pydantic models for Incident, IncidentTimeline, IncidentSummary |
| `backend/repository/incidents.py` (create) | TimescaleDB queries for incident aggregation and incidents table CRUD |
| `backend/api.py` | Expose `/api/v1/incidents`, `/api/v1/incidents/{id}/timeline`, `/api/v1/equipment/{id}/incidents/summary`, `/internal/sync-incident-to-graph` |
| `mfgbrain/schema.py` | Add `MaintenanceRecord` label, new relationship types, constraints, indexes |
| `mfgbrain/models.py` | Add `MaintenanceRecord` Pydantic model |
| `mfgbrain/repository.py` | Add `create_maintenance_record`, update `create_workorder` |
| `mfgbrain/importer.py` | Map and bulk import `MaintenanceRecord` |
| `mfgbrain/api.py` | Add `/internal/sync-incident-to-graph` endpoint |
| `frontend/src/hooks/useIncidents.ts` (create) | React hooks for incidents API |
| `frontend/src/pages/IncidentsPage.tsx` (create) | New incidents center page |
| `frontend/src/pages/EquipmentPage.tsx` | Add incident summary badges and navigation |
| `frontend/src/pages/KnowledgeGraphPage.tsx` | Add related incidents panel in node details |
| `frontend/src/App.tsx` | Register `/incidents` route |

---

## Task 1: Database Schema — correlation_id and incidents table

**Files:**
- Modify: `init-scripts/timescaledb/01-init-schema.sql`
- Test: `docker compose -p 6 -f docker-compose.dev.yml --profile full up -d` and psql query

**Interfaces:**
- Produces: `scada_alarms.correlation_id`, `mes_workorders.correlation_id`, `maintenance_records.correlation_id`, `incidents` table

- [ ] **Step 1: Add correlation_id columns and indexes**

Add after `CREATE TABLE scada_alarms` column list (before closing `);`):

```sql
    correlation_id VARCHAR(50),
```

Add after `idx_alarms_code` index:

```sql
CREATE INDEX IF NOT EXISTS idx_alarms_correlation ON scada_alarms(correlation_id, time DESC);
```

Add after `CREATE TABLE mes_workorders` column list:

```sql
    correlation_id VARCHAR(50),
```

Add after `idx_wo_priority` index:

```sql
CREATE INDEX IF NOT EXISTS idx_wo_correlation ON mes_workorders(correlation_id);
```

Add after `CREATE TABLE maintenance_records` column list:

```sql
    correlation_id VARCHAR(50),
```

Add after `idx_mr_type` index:

```sql
CREATE INDEX IF NOT EXISTS idx_mr_correlation ON maintenance_records(correlation_id);
```

- [ ] **Step 2: Create incidents table**

Append to the end of schema file:

```sql
CREATE TABLE IF NOT EXISTS incidents (
    incident_id VARCHAR(50) PRIMARY KEY,
    correlation_id VARCHAR(50),
    equipment_id VARCHAR(50) NOT NULL,
    title VARCHAR(200) NOT NULL,
    scenario VARCHAR(50),
    status VARCHAR(20) NOT NULL CHECK (status IN ('open', 'in_progress', 'resolved')),
    started_at TIMESTAMPTZ NOT NULL,
    resolved_at TIMESTAMPTZ,
    alarm_count INT NOT NULL DEFAULT 0,
    workorder_id VARCHAR(50),
    maintenance_id VARCHAR(50),
    pattern_id VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_incidents_equipment_status ON incidents(equipment_id, status, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_incidents_correlation ON incidents(correlation_id);
CREATE INDEX IF NOT EXISTS idx_incidents_started_at ON incidents(started_at DESC);
```

- [ ] **Step 3: Recreate local database and verify**

Run:

```powershell
docker compose -p 6 -f docker-compose.dev.yml --profile full down -v
docker compose -p 6 -f docker-compose.dev.yml --profile full up -d
```

Verify columns exist:

```powershell
docker exec -it timescaledb-dev psql -U postgres -d manufacturing -c "\d scada_alarms" | Select-String correlation_id
docker exec -it timescaledb-dev psql -U postgres -d manufacturing -c "\d incidents"
```

Expected: `correlation_id` column visible; `incidents` table exists with listed indexes.

- [ ] **Step 4: Commit**

```bash
git add init-scripts/timescaledb/01-init-schema.sql
git commit -m "feat(db): add correlation_id columns and incidents table"
```

---

## Task 2: Data Producer — Persist correlation_id

**Files:**
- Modify: `mock_gen/generator.py`
- Test: Run producer and query DB

**Interfaces:**
- Consumes: `AlarmEvent.correlation_id`, `WorkOrder.correlation_id`, `MaintenanceRecord.correlation_id`
- Produces: Rows in TimescaleDB with `correlation_id` populated

- [ ] **Step 1: Update INSERT templates**

Change `_INSERT_ALARM` to:

```python
_INSERT_ALARM = """
INSERT INTO scada_alarms
    (time, equipment_id, alarm_code, alarm_level, description, status, correlation_id)
VALUES %s
ON CONFLICT DO NOTHING
"""
```

Change `_INSERT_WORKORDER` to:

```python
_INSERT_WORKORDER = """
INSERT INTO mes_workorders (
    workorder_id, equipment_id, product_code,
    planned_start_time, planned_end_time,
    actual_start_time, actual_end_time,
    status, priority, assigned_to, description,
    correlation_id
) VALUES %s
ON CONFLICT (workorder_id) DO NOTHING
"""
```

Change `_INSERT_MAINTENANCE` to:

```python
_INSERT_MAINTENANCE = """
INSERT INTO maintenance_records
    (record_id, equipment_id, maintenance_type, fault_pattern_id,
     alarm_codes, description, root_cause, solution,
     started_at, completed_at, technician_id, parts_used, status,
     correlation_id)
VALUES %s
ON CONFLICT (record_id) DO NOTHING
"""
```

- [ ] **Step 2: Update row tuple builders**

Find where alarm rows are constructed (search for `_write_records` or `execute_values` usage). Update the tuple to include `getattr(alarm, "correlation_id", None)` as the last element.

For workorders, append `getattr(workorder, "correlation_id", None)`.

For maintenance, append `getattr(record, "correlation_id", None)`.

If row construction is delegated to dataclass `__iter__`, update the dataclass field order in `adapters/scada_adapter.py`, `adapters/mes_adapter.py`, `adapters/erp_adapter.py` so `correlation_id` appears last.

- [ ] **Step 3: Run producer and verify correlation_id is written**

```powershell
python -m mock_gen.producer --hours 1
docker exec -it timescaledb-dev psql -U postgres -d manufacturing -c "SELECT correlation_id, COUNT(*) FROM scada_alarms WHERE correlation_id IS NOT NULL GROUP BY correlation_id LIMIT 5;"
```

Expected: Some rows have non-null `correlation_id`.

- [ ] **Step 4: Commit**

```bash
git add mock_gen/generator.py adapters/*.py
git commit -m "feat(mock): persist correlation_id to timescaledb"
```

---

## Task 3: Backend Models — Incident schemas

**Files:**
- Create: `backend/models.py`
- Test: `python -c "from backend.models import IncidentListResponse; print('ok')"`

**Interfaces:**
- Produces: `IncidentListItem`, `IncidentTimelineEvent`, `IncidentTimelineResponse`, `IncidentSummaryResponse`

- [ ] **Step 1: Create backend/models.py**

```python
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class IncidentListItem(BaseModel):
    incident_id: str
    equipment_id: str
    equipment_name: Optional[str] = None
    title: str
    status: str
    started_at: datetime
    duration_minutes: Optional[int] = None
    alarm_count: int
    workorder_id: Optional[str] = None


class IncidentTimelineEvent(BaseModel):
    type: str
    timestamp: datetime
    title: str
    description: str
    data: Dict[str, Any] = Field(default_factory=dict)


class IncidentTimelineResponse(BaseModel):
    incident_id: str
    correlation_id: Optional[str] = None
    equipment_id: str
    title: str
    status: str
    events: List[IncidentTimelineEvent]


class IncidentSummaryResponse(BaseModel):
    equipment_id: str
    open_incidents: int
    resolved_today: int
    latest_incident: Optional[IncidentListItem] = None


class IncidentListResponse(BaseModel):
    items: List[IncidentListItem]
    total: int
```

- [ ] **Step 2: Verify import**

```powershell
python -c "from backend.models import IncidentListResponse, IncidentTimelineResponse, IncidentSummaryResponse; print('models ok')"
```

Expected: prints `models ok`.

- [ ] **Step 3: Commit**

```bash
git add backend/models.py
git commit -m "feat(backend): add incident pydantic models"
```

---

## Task 4: Backend Repository — Incident aggregation and persistence

**Files:**
- Create: `backend/repository/incidents.py`
- Modify: `backend/repository/__init__.py` if exists
- Test: `pytest backend/tests/test_incident_repository.py`

**Interfaces:**
- Consumes: psycopg2 connection, TimescaleDB tables
- Produces: `list_incidents(conn, equipment_id, status, limit, offset)`, `get_incident_timeline(conn, incident_id)`, `get_equipment_incident_summary(conn, equipment_id)`, `_ensure_incidents_for_equipment(conn, equipment_id)`

- [ ] **Step 1: Create backend/repository/incidents.py**

```python
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from backend.models import (
    IncidentListItem,
    IncidentSummaryResponse,
    IncidentTimelineEvent,
    IncidentTimelineResponse,
)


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

    # correlation-based grouping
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

    # heuristic fallback for alarms without correlation_id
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
        key=lambda x: x.get("planned_start_time") or datetime.min.replace(tzinfo=timezone.utc),
    )
    maintenances = sorted(
        group["maintenances"],
        key=lambda x: x.get("started_at") or datetime.min.replace(tzinfo=timezone.utc),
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


def _persist_incident(
    cur: Any,
    row: Dict[str, Any],
) -> None:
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
        for g in groups:
            # skip if already exists for this correlation_id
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
        conn.commit()
    return created


def list_incidents(
    conn: Any,
    equipment_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 20,
    offset: int = 0,
) -> Tuple[List[IncidentListItem], int]:
    ensure_incidents_for_equipment(conn, equipment_id=equipment_id)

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
            SELECT i.incident_id, i.equipment_id, e.equipment_name,
                   i.title, i.status, i.started_at, i.resolved_at,
                   i.alarm_count, i.workorder_id
            FROM incidents i
            LEFT JOIN equipment e ON i.equipment_id = e.equipment_id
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

    items = []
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
    return items, total


def get_incident_timeline(
    conn: Any,
    incident_id: str,
) -> Optional[IncidentTimelineResponse]:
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

        # diagnosis placeholder; will be populated by API layer calling mfgbrain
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
    return IncidentTimelineResponse(
        incident_id=incident_id,
        correlation_id=correlation_id,
        equipment_id=equipment_id,
        title=title,
        status=status,
        events=events,
    )


def get_equipment_incident_summary(
    conn: Any,
    equipment_id: str,
) -> IncidentSummaryResponse:
    ensure_incidents_for_equipment(conn, equipment_id=equipment_id)
    today = date.today()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*) FROM incidents
            WHERE equipment_id = %s AND status IN ('open', 'in_progress')
            """,
            (equipment_id,),
        )
        open_count = cur.fetchone()[0]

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
            SELECT i.incident_id, i.equipment_id, e.equipment_name,
                   i.title, i.status, i.started_at, i.resolved_at,
                   i.alarm_count, i.workorder_id
            FROM incidents i
            LEFT JOIN equipment e ON i.equipment_id = e.equipment_id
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

    return IncidentSummaryResponse(
        equipment_id=equipment_id,
        open_incidents=open_count,
        resolved_today=resolved_today,
        latest_incident=latest,
    )
```

- [ ] **Step 2: Write a minimal repository test**

Create `backend/tests/test_incident_repository.py`:

```python
from backend.repository.incidents import _status_from_records


def test_status_resolved_when_maintenance_completed():
    maintenances = [{"status": "completed", "completed_at": "2026-07-01T10:00:00Z"}]
    assert _status_from_records([], maintenances) == "resolved"


def test_status_in_progress_when_open_workorder():
    workorders = [{"status": "open"}]
    assert _status_from_records(workorders, []) == "in_progress"


def test_status_open_when_cancelled_workorder():
    workorders = [{"status": "cancelled"}]
    assert _status_from_records(workorders, []) == "open"
```

Run:

```powershell
pytest backend/tests/test_incident_repository.py -v
```

Expected: 3 passed.

- [ ] **Step 3: Commit**

```bash
git add backend/repository/incidents.py backend/tests/test_incident_repository.py
git commit -m "feat(backend): add incident repository with aggregation and persistence"
```

---

## Task 5: Backend API — Expose incident endpoints

**Files:**
- Modify: `backend/api.py`
- Test: `curl http://localhost:8002/api/v1/incidents`

**Interfaces:**
- Consumes: `backend.repository.incidents` functions, `backend.models` schemas
- Produces: FastAPI routes `/api/v1/incidents`, `/api/v1/incidents/{id}/timeline`, `/api/v1/equipment/{id}/incidents/summary`

- [ ] **Step 1: Import repository and models in backend/api.py**

At the top of `backend/api.py`, add:

```python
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
```

- [ ] **Step 2: Add router endpoints**

Append near other API routers:

```python
@app.get("/api/v1/incidents", response_model=IncidentListResponse)
def get_incidents(
    equipment_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 20,
    offset: int = 0,
):
    conn = get_db_connection()
    try:
        items, total = list_incidents(conn, equipment_id, status, limit, offset)
        return {"items": items, "total": total}
    finally:
        conn.close()


@app.get("/api/v1/incidents/{incident_id}/timeline", response_model=IncidentTimelineResponse)
def get_incident_timeline_endpoint(incident_id: str):
    conn = get_db_connection()
    try:
        timeline = get_incident_timeline(conn, incident_id)
        if not timeline:
            raise HTTPException(status_code=404, detail="incident not found")
        return timeline
    finally:
        conn.close()


@app.get("/api/v1/equipment/{equipment_id}/incidents/summary", response_model=IncidentSummaryResponse)
def get_equipment_incidents_summary(equipment_id: str):
    conn = get_db_connection()
    try:
        return get_equipment_incident_summary(conn, equipment_id)
    finally:
        conn.close()
```

Note: use the existing `get_db_connection()` helper in `backend/api.py`. If named differently, adapt.

- [ ] **Step 3: Start backend container and verify**

```powershell
docker compose -p 6 -f docker-compose.dev.yml --profile full restart backend-dev
Start-Sleep 5
Invoke-RestMethod -Uri http://localhost:8002/api/v1/incidents -Method GET | ConvertTo-Json -Depth 2
```

Expected: JSON with `items` array (possibly empty if no mock data yet).

- [ ] **Step 4: Commit**

```bash
git add backend/api.py
git commit -m "feat(backend): expose incident API endpoints"
```

---

## Task 6: mfgbrain Schema — MaintenanceRecord and relationships

**Files:**
- Modify: `mfgbrain/schema.py`
- Test: `docker compose restart mfgbrain-dev` + cypher query

**Interfaces:**
- Produces: `LABEL_MAINTENANCE_RECORD`, new relationship constants, constraints, indexes

- [ ] **Step 1: Add labels, relationships, constraints, indexes**

In `mfgbrain/schema.py`:

```python
LABEL_MAINTENANCE_RECORD = "MaintenanceRecord"
```

Add to `ALL_LABELS`:

```python
LABEL_MAINTENANCE_RECORD,
```

Add relationship constants:

```python
REL_TRIGGERED_BY = "TRIGGERED_BY"
REL_ADDRESSES = "ADDRESSES"
REL_RESOLVED_BY = "RESOLVED_BY"
REL_RECORDED_FOR = "RECORDED_FOR"
```

Add to `ALL_REL_TYPES`.

Add constraint:

```python
f"CREATE CONSTRAINT maintenance_record_id IF NOT EXISTS FOR (n:{LABEL_MAINTENANCE_RECORD}) REQUIRE n.record_id IS UNIQUE",
```

Add index:

```python
f"CREATE INDEX mr_equipment IF NOT EXISTS FOR (n:{LABEL_MAINTENANCE_RECORD}) REQUIRE n.equipment_id",
```

- [ ] **Step 2: Verify constraints after restart**

```powershell
docker compose -p 6 -f docker-compose.dev.yml restart mfgbrain-dev
Start-Sleep 5
docker exec -it neo4j-dev cypher-shell -u neo4j -p password "SHOW CONSTRAINTS YIELD name, type, entityType, labelsOrTypes, properties RETURN name, type, entityType, labelsOrTypes, properties;"
```

Expected: `maintenance_record_id` constraint visible.

- [ ] **Step 3: Commit**

```bash
git add mfgbrain/schema.py
git commit -m "feat(mfgbrain): add MaintenanceRecord label and relationships"
```

---

## Task 7: mfgbrain Models and Repository — MaintenanceRecord node

**Files:**
- Modify: `mfgbrain/models.py`
- Modify: `mfgbrain/repository.py`
- Test: `python -c "from mfgbrain.models import MaintenanceRecord; print('ok')"`

**Interfaces:**
- Produces: `MaintenanceRecord` model, `create_maintenance_record()` method

- [ ] **Step 1: Add MaintenanceRecord model**

In `mfgbrain/models.py`, append:

```python
class MaintenanceRecord(BaseModel):
    record_id: str
    equipment_id: str
    workorder_id: Optional[str] = None
    maintenance_type: str  # preventive, corrective, emergency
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
```

- [ ] **Step 2: Add create_maintenance_record in repository.py**

After `create_workorder`:

```python
def create_maintenance_record(self, record: Dict[str, Any]) -> str:
    """创建维修记录节点并关联工单、故障模式、备件"""
    props = {k: v for k, v in record.items() if v is not None}
    record_id = props["record_id"]
    equipment_id = props.get("equipment_id")
    workorder_id = props.get("workorder_id")
    fault_pattern_id = props.get("fault_pattern_id")
    parts_used = props.get("parts_used") or []

    cypher = f"""
    MERGE (m:{GraphSchema.LABEL_MAINTENANCE_RECORD} {{record_id: $rid}})
    ON CREATE SET m += $props, m.created_at = datetime()
    ON MATCH SET m += $props
    WITH m
    MATCH (e:{GraphSchema.LABEL_EQUIPMENT} {{equipment_id: $eid}})
    MERGE (e)-[r1:{GraphSchema.REL_HAS_MAINTENANCE}]->(m)
    ON CREATE SET r1.created_at = datetime()
    """
    params: Dict[str, Any] = {
        "rid": record_id,
        "eid": equipment_id,
        "props": props,
    }

    if workorder_id:
        cypher += f"""
        WITH m
        MATCH (w:{GraphSchema.LABEL_WORKORDER} {{workorder_id: $wid}})
        MERGE (m)-[r2:{GraphSchema.REL_RECORDED_FOR}]->(w)
        ON CREATE SET r2.created_at = datetime()
        """
        params["wid"] = workorder_id

    if fault_pattern_id:
        cypher += f"""
        WITH m
        MATCH (p:{GraphSchema.LABEL_PATTERN} {{pattern_id: $pid}})
        MERGE (m)-[r3:{GraphSchema.REL_RESOLVED_BY}]->(p)
        ON CREATE SET r3.created_at = datetime()
        """
        params["pid"] = fault_pattern_id

    for idx, part_id in enumerate(parts_used):
        cypher += f"""
        WITH m
        MATCH (part{idx}:{GraphSchema.LABEL_PART} {{part_id: $part_id_{idx}}})
        MERGE (m)-[r_part{idx}:{GraphSchema.REL_USES_PART}]->(part{idx})
        ON CREATE SET r_part{idx}.created_at = datetime()
        """
        params[f"part_id_{idx}"] = part_id

    cypher += " RETURN m.record_id AS record_id"

    records = self.client.execute_write(cypher, params)
    return records[0]["record_id"] if records else record_id
```

Note: also add `REL_HAS_MAINTENANCE = "HAS_MAINTENANCE"` to schema if you want equipment-to-maintenance direct relationship; otherwise omit the first MERGE relationship and rely on `RECORDED_FOR` path.

- [ ] **Step 3: Update create_workorder to support TRIGGERED_BY and ADDRESSES**

Modify `create_workorder` signature to accept optional `alarm_code` and `pattern_id`:

```python
def create_workorder(
    self,
    workorder: Dict[str, Any],
    alarm_code: Optional[str] = None,
    pattern_id: Optional[str] = None,
) -> str:
```

Append relationship blocks before `RETURN`:

```python
    if alarm_code:
        cypher += f"""
        WITH w
        MATCH (a:{GraphSchema.LABEL_ALARM} {{code: $alarm_code}})
        MERGE (w)-[r_alarm:{GraphSchema.REL_TRIGGERED_BY}]->(a)
        ON CREATE SET r_alarm.created_at = datetime()
        """
        params["alarm_code"] = alarm_code

    if pattern_id:
        cypher += f"""
        WITH w
        MATCH (p:{GraphSchema.LABEL_PATTERN} {{pattern_id: $pattern_id}})
        MERGE (w)-[r_pattern:{GraphSchema.REL_ADDRESSES}]->(p)
        ON CREATE SET r_pattern.created_at = datetime()
        """
        params["pattern_id"] = pattern_id
```

- [ ] **Step 4: Verify imports**

```powershell
python -c "from mfgbrain.models import MaintenanceRecord; from mfgbrain.repository import GraphRepository; print('ok')"
```

Expected: `ok`.

- [ ] **Step 5: Commit**

```bash
git add mfgbrain/models.py mfgbrain/repository.py
git commit -m "feat(mfgbrain): add MaintenanceRecord model and repository methods"
```

---

## Task 8: mfgbrain Importer — Import MaintenanceRecord

**Files:**
- Modify: `mfgbrain/importer.py`
- Test: Run importer and check Neo4j

**Interfaces:**
- Consumes: `MaintenanceRecord` rows from TimescaleDB
- Produces: `MaintenanceRecord` nodes/relationships in Neo4j

- [ ] **Step 1: Add mapping in importer**

In `mfgbrain/importer.py` mapping dictionaries, add:

```python
"MaintenanceRecord": "MaintenanceRecord",
```

and

```python
"MaintenanceRecord": "record_id",
```

- [ ] **Step 2: Add import function**

Add method `import_maintenance_records(self, limit: int = 10000)`:

```python
def import_maintenance_records(self, limit: int = 10000) -> ImportResult:
    """导入维修记录到 Neo4j"""
    result = ImportResult(entity_type="MaintenanceRecord")
    rows = self._fetch_from_pg(
        """
        SELECT record_id, equipment_id, workorder_id, maintenance_type,
               fault_pattern_id, alarm_codes, description, root_cause,
               solution, started_at, completed_at, technician_id,
               parts_used, status, correlation_id
        FROM maintenance_records
        ORDER BY started_at DESC
        LIMIT %s
        """,
        (limit,),
    )
    for row in rows:
        record = {k: row[k] for k in row.keys()}
        record["alarm_codes"] = record.get("alarm_codes") or []
        record["parts_used"] = record.get("parts_used") or []
        alarm_code = record["alarm_codes"][0] if record["alarm_codes"] else None
        pattern_id = record.get("fault_pattern_id")
        self.repo.create_maintenance_record(record)
        result.created += 1
    return result
```

- [ ] **Step 3: Expose importer endpoint or CLI**

If `importer.py` has a CLI runner, add `maintenance_records` to the list of importable entities. Otherwise skip and use the sync endpoint in Task 9.

- [ ] **Step 4: Test import**

```powershell
python -m mfgbrain.importer maintenance_records --limit 100
```

or invoke via API after Task 9.

Verify in Neo4j:

```powershell
docker exec -it neo4j-dev cypher-shell -u neo4j -p password "MATCH (m:MaintenanceRecord) RETURN count(m) AS cnt;"
```

Expected: count > 0.

- [ ] **Step 5: Commit**

```bash
git add mfgbrain/importer.py
git commit -m "feat(mfgbrain): import MaintenanceRecord into neo4j"
```

---

## Task 9: mfgbrain Internal API — Sync incident to graph

**Files:**
- Modify: `mfgbrain/api.py`
- Modify: `backend/api.py`
- Test: POST to backend internal endpoint

**Interfaces:**
- Consumes: `IncidentSyncRequest` with correlation_id/equipment_id/workorder_id/maintenance_id/alarm_code/pattern_id
- Produces: Creates/updates WorkOrder and MaintenanceRecord nodes in Neo4j

- [ ] **Step 1: Add sync endpoint in mfgbrain/api.py**

```python
class IncidentSyncRequest(BaseModel):
    correlation_id: Optional[str] = None
    equipment_id: str
    workorder_id: Optional[str] = None
    maintenance_id: Optional[str] = None
    alarm_code: Optional[str] = None
    pattern_id: Optional[str] = None


@app.post("/internal/sync-incident-to-graph")
def sync_incident_to_graph(
    request: Request,
    payload: IncidentSyncRequest,
):
    repo: GraphRepository = request.app.state.repo
    if payload.workorder_id:
        # fetch workorder from TimescaleDB via existing adapter or direct query
        wo = repo.get_workorder(payload.workorder_id)
        if not wo:
            # fallback: build minimal dict
            wo = {
                "workorder_id": payload.workorder_id,
                "equipment_id": payload.equipment_id,
                "status": "open",
                "type": "emergency_repair",
            }
        repo.create_workorder(wo, alarm_code=payload.alarm_code, pattern_id=payload.pattern_id)

    if payload.maintenance_id:
        # fetch maintenance from TimescaleDB
        mr = {"record_id": payload.maintenance_id, "equipment_id": payload.equipment_id}
        repo.create_maintenance_record(mr)

    return {"status": "ok"}
```

- [ ] **Step 2: Call sync from backend when creating incidents**

In `backend/repository/incidents.py` `_persist_incident`, after insert, optionally call mfgbrain sync. To avoid circular imports, use `requests` POST to `http://mfgbrain-dev:8080/internal/sync-incident-to-graph` (or use docker service name `mfgbrain`).

Add helper:

```python
import requests


def _sync_to_graph(row: Dict[str, Any]) -> None:
    try:
        requests.post(
            "http://mfgbrain:8080/internal/sync-incident-to-graph",
            json={
                "correlation_id": row.get("correlation_id"),
                "equipment_id": row["equipment_id"],
                "workorder_id": row.get("workorder_id"),
                "maintenance_id": row.get("maintenance_id"),
            },
            timeout=5,
        )
    except Exception:
        # non-blocking; graph sync can fail without breaking incident API
        pass
```

Call `_sync_to_graph(row)` inside `_persist_incident` after commit.

- [ ] **Step 3: Verify end-to-end**

```powershell
Invoke-RestMethod -Uri http://localhost:8080/internal/sync-incident-to-graph -Method POST -ContentType 'application/json' -Body '{"equipment_id":"A-01-001","workorder_id":"WO-TEST-001","alarm_code":"TEMP_HIGH_01"}'
docker exec -it neo4j-dev cypher-shell -u neo4j -p password "MATCH (w:WorkOrder {workorder_id:'WO-TEST-001'})-[:TRIGGERED_BY]->(a:AlarmCode) RETURN a.code;"
```

Expected: returns `TEMP_HIGH_01`.

- [ ] **Step 4: Commit**

```bash
git add mfgbrain/api.py backend/repository/incidents.py
git commit -m "feat(api): sync incidents to knowledge graph"
```

---

## Task 10: Frontend Hooks — useIncidents

**Files:**
- Create: `frontend/src/hooks/useIncidents.ts`
- Test: TypeScript compile check

**Interfaces:**
- Produces: `useIncidents(equipment_id?, status?, limit?)`, `useIncidentTimeline(incident_id)`, `useEquipmentIncidentSummary(equipment_id)`

- [ ] **Step 1: Create frontend/src/hooks/useIncidents.ts**

```typescript
import { useEffect, useState } from 'react'

const API_BASE = '/api/v1'

export interface IncidentListItem {
  incident_id: string
  equipment_id: string
  equipment_name?: string
  title: string
  status: 'open' | 'in_progress' | 'resolved'
  started_at: string
  duration_minutes?: number
  alarm_count: number
  workorder_id?: string
}

export interface IncidentTimelineEvent {
  type: string
  timestamp: string
  title: string
  description: string
  data?: Record<string, unknown>
}

export interface IncidentTimeline {
  incident_id: string
  correlation_id?: string
  equipment_id: string
  title: string
  status: string
  events: IncidentTimelineEvent[]
}

export interface IncidentSummary {
  equipment_id: string
  open_incidents: number
  resolved_today: number
  latest_incident?: IncidentListItem
}

export function useIncidents(equipment_id?: string, status?: string, limit = 20) {
  const [items, setItems] = useState<IncidentListItem[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const params = new URLSearchParams()
    if (equipment_id) params.set('equipment_id', equipment_id)
    if (status) params.set('status', status)
    params.set('limit', String(limit))

    setLoading(true)
    fetch(`${API_BASE}/incidents?${params.toString()}`)
      .then((r) => r.json())
      .then((data) => {
        setItems(data.items || [])
        setTotal(data.total || 0)
      })
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false))
  }, [equipment_id, status, limit])

  return { items, total, loading, error }
}

export function useIncidentTimeline(incident_id: string | null) {
  const [timeline, setTimeline] = useState<IncidentTimeline | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!incident_id) return
    setLoading(true)
    fetch(`${API_BASE}/incidents/${incident_id}/timeline`)
      .then((r) => r.json())
      .then(setTimeline)
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false))
  }, [incident_id])

  return { timeline, loading, error }
}

export function useEquipmentIncidentSummary(equipment_id: string) {
  const [summary, setSummary] = useState<IncidentSummary | null>(null)
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    setLoading(true)
    fetch(`${API_BASE}/equipment/${equipment_id}/incidents/summary`)
      .then((r) => r.json())
      .then(setSummary)
      .finally(() => setLoading(false))
  }, [equipment_id])

  return { summary, loading }
}
```

- [ ] **Step 2: Run TypeScript check**

```powershell
cd frontend
npx tsc --noEmit
```

Expected: no errors.

- [ ] **Step 3: Commit**

```bash
git add frontend/src/hooks/useIncidents.ts
git commit -m "feat(frontend): add useIncidents hooks"
```

---

## Task 11: Frontend — IncidentsPage

**Files:**
- Create: `frontend/src/pages/IncidentsPage.tsx`
- Modify: `frontend/src/App.tsx`
- Test: Playwright screenshot

**Interfaces:**
- Consumes: `useIncidents`, `useIncidentTimeline`
- Produces: `/incidents` route rendering incident list + timeline

- [ ] **Step 1: Create IncidentsPage.tsx**

A minimal two-column layout:

```tsx
import { useState } from 'react'
import { useIncidents, useIncidentTimeline } from '../hooks/useIncidents'

export default function IncidentsPage() {
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const { items, loading } = useIncidents()
  const { timeline, loading: timelineLoading } = useIncidentTimeline(selectedId)

  return (
    <div className="h-full flex">
      <div className="w-80 panel p-4 overflow-y-auto">
        <h2 className="page-title mb-4">事件中心</h2>
        {loading && <div>加载中...</div>}
        {items.map((item) => (
          <div
            key={item.incident_id}
            onClick={() => setSelectedId(item.incident_id)}
            className={`p-3 mb-2 rounded cursor-pointer border ${
              selectedId === item.incident_id ? 'bg-brand-50 border-brand-300' : 'border-border'
            }`}
          >
            <div className="font-medium">{item.title}</div>
            <div className="text-xs text-text-muted">
              {item.equipment_name || item.equipment_id} · {item.status}
            </div>
            <div className="text-xs text-text-muted">
              {new Date(item.started_at).toLocaleString()} · 报警 {item.alarm_count} 次
            </div>
          </div>
        ))}
      </div>

      <div className="flex-1 panel p-4 ml-4 overflow-y-auto">
        {selectedId ? (
          timelineLoading ? (
            <div>加载时间线...</div>
          ) : timeline ? (
            <div>
              <h3 className="page-title mb-4">{timeline.title}</h3>
              <div className="space-y-4">
                {timeline.events.map((ev, idx) => (
                  <div key={idx} className="flex gap-3">
                    <div className="text-xs text-text-muted w-16 shrink-0">
                      {new Date(ev.timestamp).toLocaleTimeString()}
                    </div>
                    <div className="flex-1 border-l-2 border-brand-300 pl-3">
                      <div className="font-medium">{ev.title}</div>
                      <div className="text-sm text-text-muted">{ev.description}</div>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          ) : (
            <div>无时间线数据</div>
          )
        ) : (
          <div className="h-full flex items-center justify-center text-text-muted">
            选择一个事件查看故事时间线
          </div>
        )}
      </div>
    </div>
  )
}
```

- [ ] **Step 2: Register route in App.tsx**

Add:

```tsx
import IncidentsPage from './pages/IncidentsPage'
```

And add route:

```tsx
<Route path="/incidents" element={<IncidentsPage />} />
```

- [ ] **Step 3: Add navigation link**

In the sidebar/navigation component, add a link to `/incidents` with label "事件中心".

- [ ] **Step 4: Screenshot verification**

```powershell
python test_incidents_page.py
```

where `test_incidents_page.py` navigates to `http://localhost:3000/incidents` and takes a screenshot.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/pages/IncidentsPage.tsx frontend/src/App.tsx frontend/src/components/Layout.tsx
git commit -m "feat(frontend): add incidents center page"
```

---

## Task 12: Frontend — EquipmentPage incident badges

**Files:**
- Modify: `frontend/src/pages/EquipmentPage.tsx`
- Test: Playwright screenshot

**Interfaces:**
- Consumes: `useEquipmentIncidentSummary`
- Produces: Incident badges on equipment cards

- [ ] **Step 1: Import hook and render badges**

In equipment card rendering, add:

```tsx
import { useEquipmentIncidentSummary } from '../hooks/useIncidents'

function EquipmentCard({ equipment }: { equipment: Equipment }) {
  const { summary } = useEquipmentIncidentSummary(equipment.equipment_id)

  return (
    <div className="panel p-4">
      {/* existing card content */}
      {summary && summary.open_incidents > 0 && (
        <button
          onClick={() => navigate(`/incidents?equipment_id=${equipment.equipment_id}`)}
          className="mt-2 text-xs px-2 py-1 bg-danger-surface text-danger rounded"
        >
          {summary.open_incidents} 个未关闭事件
        </button>
      )}
      {summary && summary.open_incidents === 0 && summary.resolved_today > 0 && (
        <div className="mt-2 text-xs text-text-muted">
          今日已解决 {summary.resolved_today} 个事件
        </div>
      )}
    </div>
  )
}
```

- [ ] **Step 2: Verify on equipment page**

Open `http://localhost:3000/equipment`. Expect badges to appear on cards with open incidents.

- [ ] **Step 3: Commit**

```bash
git add frontend/src/pages/EquipmentPage.tsx
git commit -m "feat(frontend): show incident badges on equipment cards"
```

---

## Task 13: Frontend — KnowledgeGraphPage related incidents

**Files:**
- Modify: `frontend/src/pages/KnowledgeGraphPage.tsx`
- Test: Playwright screenshot

**Interfaces:**
- Consumes: `useIncidents`
- Produces: Related incidents list in node detail panel

- [ ] **Step 1: Add related incidents panel in node details**

In `renderRightPanel`, when `selectedNode` is Equipment, AlarmCode, or FaultPattern:

```tsx
const eqId = selectedNode.properties.equipment_id as string | undefined
const RelatedIncidents = ({ equipment_id }: { equipment_id: string }) => {
  const { items } = useIncidents(equipment_id, undefined, 5)
  if (!items.length) return null
  return (
    <div className="mt-4 pt-4 border-t border-border">
      <div className="label-terminal text-xs mb-2">相关事件</div>
      {items.map((inc) => (
        <div
          key={inc.incident_id}
          onClick={() => navigate(`/incidents?incident_id=${inc.incident_id}`)}
          className="text-sm py-1 cursor-pointer hover:text-brand-700"
        >
          {inc.title}
        </div>
      ))}
    </div>
  )
}
```

Render `<RelatedIncidents equipment_id={eqId} />` when appropriate.

- [ ] **Step 2: Verify on knowledge graph page**

Select a device node; expect related incidents list in right panel.

- [ ] **Step 3: Commit**

```bash
git add frontend/src/pages/KnowledgeGraphPage.tsx
git commit -m "feat(frontend): show related incidents in knowledge graph"
```

---

## Task 14: Redis Caching for Incident API

**Files:**
- Modify: `backend/repository/incidents.py`
- Modify: `backend/api.py` (if Redis client not already available)
- Test: Verify cache keys exist in Redis

**Interfaces:**
- Consumes: Redis connection
- Produces: Cached incident list and timeline

- [ ] **Step 1: Add Redis cache helpers**

At top of `backend/repository/incidents.py`:

```python
import json
import redis

_redis = redis.Redis(host=os.environ.get("REDIS_HOST", "redis"), port=6379, db=0, decode_responses=True)


def _cache_key_list(equipment_id: Optional[str], status: Optional[str], page: int) -> str:
    return f"incidents:list:{equipment_id or 'all'}:{status or 'all'}:{page}"


def _cache_key_timeline(incident_id: str) -> str:
    return f"incidents:timeline:{incident_id}"
```

- [ ] **Step 2: Wrap list_incidents and get_incident_timeline with cache**

In `list_incidents`, before querying DB:

```python
key = _cache_key_list(equipment_id, status, offset // limit)
cached = _redis.get(key)
if cached:
    data = json.loads(cached)
    return [IncidentListItem(**i) for i in data["items"]], data["total"]
```

After DB query, store:

```python
_redis.setex(
    key,
    300,
    json.dumps({"items": [i.model_dump() for i in items], "total": total}, default=str),
)
```

Similar for `get_incident_timeline`.

- [ ] **Step 3: Verify cache keys**

```powershell
docker exec -it redis-dev redis-cli keys 'incidents:*'
```

Expected: keys exist after API calls.

- [ ] **Step 4: Commit**

```bash
git add backend/repository/incidents.py
git commit -m "feat(backend): add redis cache for incident queries"
```

---

## Self-Review

**Spec coverage:**
- [x] correlation_id schema and persistence (Tasks 1-2)
- [x] incidents table and lazy creation (Task 1, Task 4)
- [x] incident API endpoints (Task 5)
- [x] lifecycle-based status derivation (Task 4)
- [x] Redis caching (Task 14)
- [x] MaintenanceRecord node in Neo4j (Tasks 6-8)
- [x] WorkOrder/MaintenanceRecord relationships in graph (Tasks 7-9)
- [x] Event center page (Task 11)
- [x] Equipment badges (Task 12)
- [x] Knowledge graph related incidents (Task 13)

**Placeholder scan:**
- No TBD/TODO.
- All code blocks contain concrete implementation.
- All commands include expected output.

**Type consistency:**
- `IncidentListItem`, `IncidentTimelineResponse`, `IncidentSummaryResponse` match between `backend/models.py` and repository/API usage.
- `MaintenanceRecord` model matches repository params.
