"""query_sensor_trend - 传感器趋势查询工具"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from .base import BaseTool, success_response, error_response

TREND_STABLE_RELATIVE_THRESHOLD = 0.05
MAX_READINGS = 50


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone(timedelta(hours=8)))
    return parsed


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone(timedelta(hours=8)))
        return value.isoformat()
    return str(value)


def _round(value: Any) -> Optional[float]:
    return None if value is None else round(float(value), 2)


class QuerySensorTrendTool(BaseTool):
    TOOL_NAME = "query_sensor_trend"
    CACHE_TTL_ATTR = "cache_ttl_sensor"

    async def _execute(
        self,
        equipment_id: str,
        sensor_type: Optional[str] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        limit: int = 100,
        include_readings: bool = True,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        try:
            if not equipment_id or len(equipment_id) > 100:
                raise ValueError("equipment_id 不能为空且长度不能超过 100")
            if sensor_type is not None and (not sensor_type or len(sensor_type) > 50):
                raise ValueError("sensor_type 不能为空且长度不能超过 50")
            if limit < 1 or limit > 500:
                raise ValueError("limit 必须在 1-500 之间")
            start = _parse_time(start_time)
            end = _parse_time(end_time)
            if start and end and start > end:
                raise ValueError("start_time 不能晚于 end_time")

            db = self.ctx.tsdb
            conditions = ["equipment_id = %s"]
            params: list[Any] = [equipment_id]
            if sensor_type:
                conditions.append("sensor_type = %s")
                params.append(sensor_type)
            if start_time:
                conditions.append("time >= %s")
                params.append(start_time)
            if end_time:
                conditions.append("time <= %s")
                params.append(end_time)
            where = " AND ".join(conditions)
            midpoint = start + (end - start) / 2 if start and end else None
            valid_where = f"{where} AND quality_code = 0"
            stats_row = (db.query(
                f"""SELECT COUNT(*) AS count,
                    COUNT(*) FILTER (WHERE quality_code = 0) AS valid_count,
                    COUNT(*) FILTER (WHERE quality_code <> 0) AS anomaly_count,
                    AVG(value) FILTER (WHERE quality_code = 0) AS avg,
                    MAX(value) FILTER (WHERE quality_code = 0) AS max,
                    MIN(value) FILTER (WHERE quality_code = 0) AS min,
                    MIN(time) FILTER (WHERE quality_code <> 0) AS abnormal_first,
                    MAX(time) FILTER (WHERE quality_code <> 0) AS abnormal_last,
                    MAX(unit) AS unit
                FROM scada_sensor_data WHERE {where}""", tuple(params)) or [{}])[0]
            latest_valid = (db.query(
                f"SELECT value, time, unit FROM scada_sensor_data WHERE {valid_where} ORDER BY time DESC LIMIT 1", tuple(params)) or [{}])[0]
            latest_raw = (db.query(
                f"SELECT quality_code, time FROM scada_sensor_data WHERE {where} ORDER BY time DESC LIMIT 1", tuple(params)) or [{}])[0]
            first_avg = second_avg = None
            first_count = second_count = 0
            if midpoint:
                first = db.query(f"SELECT AVG(value) AS avg, COUNT(*) AS count FROM scada_sensor_data WHERE {valid_where} AND time < %s", tuple(params + [midpoint])) or [{}]
                second = db.query(f"SELECT AVG(value) AS avg, COUNT(*) AS count FROM scada_sensor_data WHERE {valid_where} AND time >= %s", tuple(params + [midpoint])) or [{}]
                first_avg, first_count = first[0].get("avg"), int(first[0].get("count") or 0)
                second_avg, second_count = second[0].get("avg"), int(second[0].get("count") or 0)
            trend = "unknown"
            relative_change = None
            if first_count and second_count:
                delta = float(second_avg) - float(first_avg)
                if float(first_avg) == 0:
                    trend = "stable" if float(second_avg) == 0 else ("rising" if delta > 0 else "falling")
                else:
                    relative_change = abs(delta) / abs(float(first_avg))
                    trend = "stable" if relative_change < TREND_STABLE_RELATIVE_THRESHOLD else ("rising" if delta > 0 else "falling")
            span_hours = (end - start).total_seconds() / 3600 if start and end else None
            signed_change = None
            if first_count and second_count and first_avg is not None and second_avg is not None and first_avg != 0:
                signed_change = (float(second_avg) - float(first_avg)) / abs(float(first_avg))
            slope = ((float(second_avg) - float(first_avg)) / span_hours) if first_count and second_count and span_hours else None
            data = {
                "equipment_id": equipment_id,
                "sensor_type": sensor_type,
                "count": int(stats_row.get("count") or 0),
                "valid_count": int(stats_row.get("valid_count") or 0),
                "anomaly_count": int(stats_row.get("anomaly_count") or 0),
                "stats": {"avg": _round(stats_row.get("avg")), "max": _round(stats_row.get("max")), "min": _round(stats_row.get("min"))},
                "latest_value": _round(latest_valid.get("value")),
                "latest_time": _iso(latest_valid.get("time")),
                "latest_quality_code": latest_raw.get("quality_code"),
                "latest_raw_time": _iso(latest_raw.get("time")),
                "unit": latest_valid.get("unit") or stats_row.get("unit"),
                "slope": _round(slope),
                "slope_unit": f"{latest_valid.get('unit') or stats_row.get('unit')}/hour" if (latest_valid.get("unit") or stats_row.get("unit")) else None,
                "trend": trend,
                "trend_baseline": {"first_window_avg": _round(first_avg), "first_window_count": first_count, "second_window_avg": _round(second_avg), "second_window_count": second_count, "relative_change": round(signed_change, 4) if signed_change is not None else None, "window_hours": span_hours / 2 if span_hours else None},
                "abnormal_time_range": {"first_time": _iso(stats_row.get("abnormal_first")), "last_time": _iso(stats_row.get("abnormal_last")), "count": int(stats_row.get("anomaly_count") or 0)} if stats_row.get("abnormal_first") is not None else None,
            }
            if include_readings:
                data["readings"] = db.query(f"SELECT time, equipment_id, sensor_type, value, unit, quality_code FROM scada_sensor_data WHERE {where} ORDER BY time DESC LIMIT %s", tuple(params + [min(limit, MAX_READINGS)]))
            return success_response(data, self.TOOL_NAME)
        except Exception as exc:
            self.logger.error("query_sensor_trend failed: %s", exc)
            return error_response(f"传感器趋势查询失败: {exc}", self.TOOL_NAME)
