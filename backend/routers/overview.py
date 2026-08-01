"""backend/routers/overview.py — 设备概览聚合路由（OEE / MTBF / 风险排行）"""
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, Query, Request

from backend.deps import (
    _compute_thresholds,
    _downsample,
    _estimate_mtbf,
    _estimate_oee,
    _friendly_name,
    _query,
    limiter,
    EquipmentOverviewItem,
    EquipmentOverviewResponse,
    LineStats,
    MiniTrend,
    OverviewSummary,
    RiskRankingItem,
    SensorSummary,
)
from backend.auth import get_current_user, UserInfo

router = APIRouter()

_ALARM_CODE_TO_SENSOR = {
    "TEMP": "temperature",
    "VIB": "vibration",
    "PRES": "pressure",
    "CUR": "current",
    "VOLT": "voltage",
    "LOAD": "spindle_load",
    "FLOW": "flow_rate",
    "CLAMP": "clamping_force",
}
_SENSOR_PRIORITY = [
    "temperature", "vibration", "pressure", "current",
    "voltage", "spindle_load", "flow_rate", "clamping_force",
]


@router.get("/api/v1/equipments/overview", response_model=EquipmentOverviewResponse)
@limiter.limit("30/minute")
async def equipments_overview(
    request: Request,
    line_code: Optional[str] = None,
    user: UserInfo = Depends(get_current_user),
):
    """设备概览聚合接口：统计、产线分布、风险排行、设备详情（含迷你趋势）"""
    since_24h = datetime.now(timezone.utc) - timedelta(hours=24)

    all_eq_rows = await _query(
        "SELECT equipment_id FROM equipment_master ORDER BY equipment_id"
    )
    all_eq_ids = [r["equipment_id"] for r in all_eq_rows]

    filtered_ids: List[str] = []
    eq_info: Dict[str, dict] = {}
    for eid in all_eq_ids:
        name, lc = _friendly_name(eid)
        if line_code and lc != line_code:
            continue
        filtered_ids.append(eid)
        eq_info[eid] = {"name": name, "line_code": lc}

    if not filtered_ids:
        return EquipmentOverviewResponse(
            summary=OverviewSummary(
                total=0, running=0, fault=0, maintenance=0, idle=0,
                oee_avg=0.0, alarms_24h=0, active_workorders=0, mtbf_avg_hours=0,
            ),
            by_line=[],
            risk_ranking=[],
            items=[],
        )

    placeholders = ",".join(["%s"] * len(filtered_ids))

    alarm_rows = await _query(
        f"SELECT equipment_id, alarm_code, alarm_level, description, time FROM scada_alarms "
        f"WHERE equipment_id IN ({placeholders}) AND time >= %s ORDER BY time DESC",
        tuple(filtered_ids) + (since_24h.isoformat(),),
    )
    alarms_by_eq: Dict[str, list] = {eid: [] for eid in filtered_ids}
    for r in alarm_rows:
        if r["equipment_id"] in alarms_by_eq:
            alarms_by_eq[r["equipment_id"]].append(r)

    wo_rows = await _query(
        f"SELECT equipment_id, COUNT(*) as cnt FROM mes_workorders "
        f"WHERE equipment_id IN ({placeholders}) AND status IN ('planned', 'in_progress') "
        f"GROUP BY equipment_id",
        tuple(filtered_ids),
    )
    wo_by_eq: Dict[str, int] = {r["equipment_id"]: r["cnt"] for r in wo_rows}

    meta_rows = await _query(
        f"SELECT equipment_id, sensors FROM equipment_master WHERE equipment_id IN ({placeholders})",
        tuple(filtered_ids),
    )
    sensors_by_eq: Dict[str, List[str]] = {}
    import json
    for r in meta_rows:
        sc = r["sensors"]
        if isinstance(sc, str):
            sc = json.loads(sc)
        sensors_by_eq[r["equipment_id"]] = sc or []

    sensor_rows = await _query(
        f"SELECT DISTINCT ON (equipment_id, sensor_type) equipment_id, sensor_type, value, time "
        f"FROM scada_sensor_data WHERE equipment_id IN ({placeholders}) "
        f"ORDER BY equipment_id, sensor_type, time DESC",
        tuple(filtered_ids),
    )
    latest_by_eq: Dict[str, Dict[str, dict]] = {eid: {} for eid in filtered_ids}
    for r in sensor_rows:
        latest_by_eq[r["equipment_id"]][r["sensor_type"]] = r

    sensor_tr_rows = await _query(
        f"SELECT equipment_id, sensor_type, time, value FROM scada_sensor_data "
        f"WHERE equipment_id IN ({placeholders}) AND time >= %s "
        f"ORDER BY equipment_id, sensor_type, time ASC",
        tuple(filtered_ids) + (since_24h.isoformat(),),
    )
    sensor_trend_by_eq: Dict[str, Dict[str, list]] = {eid: {} for eid in filtered_ids}
    for r in sensor_tr_rows:
        if r["equipment_id"] in sensor_trend_by_eq:
            st = r["sensor_type"]
            if st not in sensor_trend_by_eq[r["equipment_id"]]:
                sensor_trend_by_eq[r["equipment_id"]][st] = []
            sensor_trend_by_eq[r["equipment_id"]][st].append(r)

    status_rows = await _query(
        f"SELECT DISTINCT ON (equipment_id) equipment_id, oee_percent, availability_percent, "
        f"performance_percent, quality_percent FROM equipment_status_log "
        f"WHERE equipment_id IN ({placeholders}) AND time >= %s "
        f"ORDER BY equipment_id, time DESC",
        tuple(filtered_ids) + (since_24h.isoformat(),),
    )
    oee_by_eq: Dict[str, dict] = {}
    for r in status_rows:
        oee_by_eq[r["equipment_id"]] = {
            "oee": float(r.get("oee_percent") or 0),
            "availability": float(r.get("availability_percent") or 0),
            "performance": float(r.get("performance_percent") or 0),
            "quality": float(r.get("quality_percent") or 0),
        }

    qr_rows = await _query(
        f"SELECT equipment_id, COUNT(*) AS total, "
        f"SUM(CASE WHEN result = 'fail' THEN 1 ELSE 0 END) AS fail_count "
        f"FROM quality_records WHERE equipment_id IN ({placeholders}) AND record_time >= %s "
        f"GROUP BY equipment_id",
        tuple(filtered_ids) + (since_24h.isoformat(),),
    )
    defect_rate_by_eq: Dict[str, float] = {}
    for r in qr_rows:
        total_q = int(r["total"])
        fail = int(r["fail_count"])
        defect_rate_by_eq[r["equipment_id"]] = round(fail / total_q * 100, 1) if total_q > 0 else 0.0

    prod_rows = await _query(
        f"SELECT equipment_id, "
        f"SUM(planned_quantity) AS planned_qty, "
        f"SUM(actual_quantity) AS actual_qty, "
        f"SUM(defect_quantity) AS defect_qty "
        f"FROM mes_production_records WHERE equipment_id IN ({placeholders}) AND record_time >= %s "
        f"GROUP BY equipment_id",
        tuple(filtered_ids) + (since_24h.isoformat(),),
    )
    prod_by_eq: Dict[str, dict] = {}
    for r in prod_rows:
        planned = int(r["planned_qty"] or 0)
        actual = int(r["actual_qty"] or 0)
        defect = int(r["defect_qty"] or 0)
        prod_by_eq[r["equipment_id"]] = {
            "planned": planned,
            "actual": actual,
            "defect": defect,
        }

    wo_stats_rows = await _query(
        f"SELECT equipment_id, "
        f"COUNT(*) AS total, "
        f"SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed "
        f"FROM mes_workorders WHERE equipment_id IN ({placeholders}) "
        f"GROUP BY equipment_id",
        tuple(filtered_ids),
    )
    completion_rate_by_eq: Dict[str, float] = {}
    for r in wo_stats_rows:
        total_wo = int(r["total"])
        comp = int(r["completed"])
        completion_rate_by_eq[r["equipment_id"]] = round(comp / total_wo * 100, 1) if total_wo > 0 else 0.0

    wo_duration_rows = await _query(
        f"SELECT equipment_id, "
        f"COALESCE(SUM(planned_end_time - planned_start_time), INTERVAL '0') AS planned_duration, "
        f"COALESCE(SUM("
        f"  CASE WHEN status = 'completed' "
        f"          AND actual_start_time IS NOT NULL "
        f"          AND actual_end_time IS NOT NULL "
        f"     THEN actual_end_time - actual_start_time "
        f"     WHEN actual_start_time IS NOT NULL "
        f"          AND actual_end_time IS NULL "
        f"     THEN NOW() - actual_start_time "
        f"     ELSE INTERVAL '0' END"
        f"), INTERVAL '0') AS actual_duration "
        f"FROM mes_workorders "
        f"WHERE equipment_id IN ({placeholders}) "
        f"  AND planned_start_time < NOW() "
        f"  AND planned_end_time > %s "
        f"  AND planned_start_time IS NOT NULL "
        f"  AND planned_end_time IS NOT NULL "
        f"GROUP BY equipment_id",
        tuple(filtered_ids) + (since_24h.isoformat(),),
    )
    wo_avail_by_eq: Dict[str, float] = {}
    for r in wo_duration_rows:
        eid = r["equipment_id"]
        planned = r["planned_duration"] or timedelta(0)
        actual = r["actual_duration"] or timedelta(0)
        p_sec = planned.total_seconds()
        a_sec = actual.total_seconds()
        if p_sec > 0 and a_sec > 0:
            wo_avail_by_eq[eid] = round(min(100.0, a_sec / p_sec * 100.0), 1)

    since_168h = datetime.now(timezone.utc) - timedelta(hours=168)
    mtbf_alarm_rows = await _query(
        f"SELECT equipment_id, time FROM scada_alarms "
        f"WHERE equipment_id IN ({placeholders}) AND time >= %s "
        f"ORDER BY equipment_id, time ASC",
        tuple(filtered_ids) + (since_168h.isoformat(),),
    )
    alarm_times_by_eq: Dict[str, List[datetime]] = {eid: [] for eid in filtered_ids}
    for r in mtbf_alarm_rows:
        alarm_times_by_eq[r["equipment_id"]].append(r["time"])
    mtbf_by_eq: Dict[str, int] = {}
    for eid, times in alarm_times_by_eq.items():
        if len(times) < 2:
            mtbf_by_eq[eid] = 168
        else:
            intervals = [(times[i + 1] - times[i]).total_seconds() / 3600 for i in range(len(times) - 1)]
            mtbf_by_eq[eid] = int(sum(intervals) / len(intervals))

    items: List[EquipmentOverviewItem] = []
    status_counts: Dict[str, int] = {"running": 0, "idle": 0, "fault": 0, "maintenance": 0, "offline": 0}
    oee_sum = 0.0
    mtbf_sum = 0
    total_alarms = 0
    total_active_wo = 0
    line_map: Dict[str, dict] = {}

    for eid in filtered_ids:
        info = eq_info[eid]
        name = info["name"]
        lc = info["line_code"]

        eq_alarms = alarms_by_eq.get(eid, [])
        critical = sum(1 for r in eq_alarms if r.get("alarm_level") == 3)
        warning = sum(1 for r in eq_alarms if r.get("alarm_level") == 2)
        alarms_24h = len(eq_alarms)
        health_score = max(30.0, 100.0 - critical * 8.0 - warning * 3.0)
        status = "running"
        if critical >= 5:
            status = "fault"
        elif critical >= 1 or warning >= 3:
            status = "idle"

        top_alarm_desc = "正常运行"
        if eq_alarms:
            code_counts: Dict[str, int] = {}
            code_desc: Dict[str, str] = {}
            for r in eq_alarms:
                code = r.get("alarm_code", "")
                code_counts[code] = code_counts.get(code, 0) + 1
                if code not in code_desc:
                    code_desc[code] = r.get("description") or code
            top_code = max(code_counts, key=code_counts.get)
            top_alarm_desc = code_desc.get(top_code, top_code)

        oee = _estimate_oee(health_score)
        mtbf = _estimate_mtbf(health_score)
        oee_avail = 0.0
        oee_perf = 0.0
        oee_qual = 0.0

        oee_data = oee_by_eq.get(eid, {})
        if oee_data:
            oee = oee_data.get("oee", oee)
            oee_avail = oee_data.get("availability", 0.0)
            oee_perf = oee_data.get("performance", 0.0)
            oee_qual = oee_data.get("quality", 0.0)
        else:
            wo_avail = wo_avail_by_eq.get(eid)
            if wo_avail is not None and wo_avail > 0:
                oee_avail = wo_avail
            else:
                if status == "offline":
                    oee_avail = 0.0
                elif status == "fault":
                    oee_avail = round(max(0.0, min(100.0, 100.0 - critical * 15.0)), 1)
                elif status == "idle":
                    oee_avail = round(max(0.0, min(100.0, 50.0 - critical * 5.0)), 1)
                else:
                    oee_avail = round(max(0.0, min(100.0, 100.0 - critical * 8.0)), 1)

            prod = prod_by_eq.get(eid, {})
            planned_qty = prod.get("planned", 0)
            actual_qty = prod.get("actual", 0)
            if planned_qty > 0 and actual_qty > 0:
                oee_perf = round(max(0.0, min(100.0, actual_qty / planned_qty * 100.0)), 1)
                defect_qty = prod.get("defect", 0)
                oee_qual = round(max(0.0, min(100.0, (actual_qty - defect_qty) / actual_qty * 100.0)), 1)
            else:
                oee_perf = round(max(0.0, min(100.0, health_score)), 1)
                dr = defect_rate_by_eq.get(eid, 0.0)
                if dr > 0:
                    oee_qual = round(max(0.0, min(100.0, 100.0 - dr)), 1)
                else:
                    oee_qual = round(max(0.0, min(100.0, health_score * 0.85)), 1)

            oee = round(max(0.0, min(100.0, oee_avail * oee_perf * oee_qual / 10000.0)), 1)

        mtbf = mtbf_by_eq.get(eid, mtbf)
        defect_rate = defect_rate_by_eq.get(eid, 0.0)
        completion_rate_val = completion_rate_by_eq.get(eid, 0.0)
        active_wo = wo_by_eq.get(eid, 0)

        sensors_cfg = sensors_by_eq.get(eid, [])
        latest = latest_by_eq.get(eid, {})

        sensors_summary: List[SensorSummary] = []
        for st in sensors_cfg[:4]:
            th = _compute_thresholds(st)
            r = latest.get(st)
            val = float(r["value"]) if r else 0.0
            s = "normal"
            if val >= th["critical_high"] or val <= th["critical_low"]:
                s = "critical"
            elif val >= th["warning_high"] or val <= th["warning_low"]:
                s = "warning"
            sensors_summary.append(SensorSummary(
                sensor_type=st,
                label=th["label"],
                value=val,
                unit=th["unit"],
                status=s,
            ))

        sensor_alarm_counts: Dict[str, int] = {}
        for alarm in eq_alarms:
            code = alarm.get("alarm_code", "")
            for prefix, st in _ALARM_CODE_TO_SENSOR.items():
                if code.startswith(prefix):
                    sensor_alarm_counts[st] = sensor_alarm_counts.get(st, 0) + 1
                    break

        configured_sensors = set(sensors_cfg)
        sensor_alarm_counts = {
            st: cnt for st, cnt in sensor_alarm_counts.items() if st in configured_sensors
        }
        if sensor_alarm_counts:
            top_sensor = max(
                sensor_alarm_counts,
                key=lambda st: (sensor_alarm_counts[st], -_SENSOR_PRIORITY.index(st) if st in _SENSOR_PRIORITY else -99),
            )
        elif sensors_summary:
            top_sensor = next(
                (s.sensor_type for s in sensors_summary if s.status in ("critical", "warning")),
                sensors_summary[0].sensor_type,
            )
        else:
            top_sensor = None

        mini_trend = None
        if top_sensor:
            eq_sensor_data = sensor_trend_by_eq.get(eid, {}).get(top_sensor, [])
            if eq_sensor_data:
                all_ts = [str(r["time"]) for r in eq_sensor_data]
                all_vals = [float(r["value"]) for r in eq_sensor_data]
                ds_ts, ds_vals = _downsample(all_ts, all_vals, 24)
                th = _compute_thresholds(top_sensor)
                mini_trend = MiniTrend(
                    sensor_type=top_sensor,
                    label=th["label"],
                    timestamps=ds_ts,
                    values=ds_vals,
                )

        item = EquipmentOverviewItem(
            equipment_id=eid,
            name=name,
            line_code=lc,
            status=status,
            health_score=round(health_score, 1),
            oee=oee,
            oee_availability=round(oee_avail, 1),
            oee_performance=round(oee_perf, 1),
            oee_quality=round(oee_qual, 1),
            mtbf_hours=mtbf,
            alarms_24h=alarms_24h,
            active_workorders=active_wo,
            defect_rate=defect_rate,
            completion_rate=completion_rate_val,
            sensors_summary=sensors_summary,
            mini_trend=mini_trend,
            top_alarm=top_alarm_desc,
        )
        items.append(item)

        status_counts[status] = status_counts.get(status, 0) + 1
        oee_sum += oee
        mtbf_sum += mtbf
        total_alarms += alarms_24h
        total_active_wo += active_wo

        if lc not in line_map:
            line_map[lc] = {
                "line_code": lc,
                "name": f"产线{lc.split('-')[0]}",
                "equipment_count": 0,
                "oee_sum": 0.0,
                "alarms_24h": 0,
                "active_workorders": 0,
            }
        line_map[lc]["equipment_count"] += 1
        line_map[lc]["oee_sum"] += oee
        line_map[lc]["alarms_24h"] += alarms_24h
        line_map[lc]["active_workorders"] += active_wo

    by_line: List[LineStats] = []
    for lc, ld in line_map.items():
        avg_oee = round(ld["oee_sum"] / ld["equipment_count"], 1) if ld["equipment_count"] > 0 else 0.0
        by_line.append(LineStats(
            line_code=lc,
            name=ld["name"],
            oee=avg_oee,
            equipment_count=ld["equipment_count"],
            alarms_24h=ld["alarms_24h"],
            active_workorders=ld["active_workorders"],
        ))

    sorted_items = sorted(items, key=lambda x: x.health_score)
    risk_ranking: List[RiskRankingItem] = []
    for item in sorted_items[:5]:
        risk_ranking.append(RiskRankingItem(
            equipment_id=item.equipment_id,
            name=item.name,
            line_code=item.line_code,
            health_score=item.health_score,
            health_trend=round(-(100 - item.health_score) * 0.5, 1),
            top_alarm=item.top_alarm,
            alarms_24h=item.alarms_24h,
        ))

    total = len(items)
    summary = OverviewSummary(
        total=total,
        running=status_counts.get("running", 0),
        fault=status_counts.get("fault", 0),
        maintenance=status_counts.get("maintenance", 0),
        idle=status_counts.get("idle", 0),
        oee_avg=round(oee_sum / total, 1) if total > 0 else 0.0,
        alarms_24h=total_alarms,
        active_workorders=total_active_wo,
        mtbf_avg_hours=int(mtbf_sum / total) if total > 0 else 0,
    )

    return EquipmentOverviewResponse(
        summary=summary,
        by_line=by_line,
        risk_ranking=risk_ranking,
        items=items,
    )
