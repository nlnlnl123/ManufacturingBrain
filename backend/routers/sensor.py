"""backend/routers/sensor.py — 传感器趋势 / 异常分段 / 多传感器对比路由"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from backend.deps import (
    _compute_thresholds,
    _downsample,
    _query,
    limiter,
    AnomalyEvent,
    AnomalySegment,
    BaselineSeries,
    SensorCompareResponse,
    SensorCompareSeries,
    SensorTrend,
)
from backend.auth import get_current_user, UserInfo

router = APIRouter()


@router.get("/api/v1/sensors/trend", response_model=SensorTrend)
@limiter.limit("30/minute")
async def sensor_trend(
    request: Request,
    equipment_id: str,
    sensor_type: str,
    hours: int = Query(default=24, ge=1, le=168),
    operation_mode: str = Query(default="normal"),
    user: UserInfo = Depends(get_current_user),
):
    """查询传感器历史趋势"""
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    rows = await _query(
        "SELECT time, value, quality_code FROM scada_sensor_data "
        "WHERE equipment_id = %s AND sensor_type = %s AND operation_mode = %s AND time >= %s "
        "ORDER BY time ASC LIMIT 5000",
        (equipment_id, sensor_type, operation_mode, since.isoformat()),
    )
    if not rows:
        raise HTTPException(status_code=404, detail="No sensor data found")

    th = _compute_thresholds(sensor_type)
    return SensorTrend(
        equipment_id=equipment_id,
        sensor_type=sensor_type,
        unit=th["unit"],
        operation_mode=operation_mode,
        threshold=th["warning_high"],
        critical_high=th["critical_high"],
        warning_high=th["warning_high"],
        warning_low=th["warning_low"],
        critical_low=th["critical_low"],
        timestamps=[str(r["time"]) for r in rows],
        values=[float(r["value"]) for r in rows],
        quality_codes=[int(r.get("quality_code", 0)) for r in rows],
    )


@router.get("/api/v1/sensors/anomalies", response_model=List[AnomalySegment])
async def sensor_anomalies(
    equipment_id: str,
    sensor_type: str,
    hours: int = Query(default=24, ge=1, le=168),
    operation_mode: str = Query(default="normal"),
    user: UserInfo = Depends(get_current_user),
):
    """返回某设备某传感器在指定时间范围内的异常分段详情"""
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    rows = await _query(
        "SELECT time, value FROM scada_sensor_data "
        "WHERE equipment_id = %s AND sensor_type = %s AND operation_mode = %s AND time >= %s "
        "ORDER BY time ASC",
        (equipment_id, sensor_type, operation_mode, since.isoformat()),
    )
    if not rows:
        raise HTTPException(status_code=404, detail="No sensor data found")

    threshold = _compute_thresholds(sensor_type)["warning_high"]
    segments: List[AnomalySegment] = []
    start_idx: int | None = None

    for i, r in enumerate(rows):
        v = float(r["value"])
        if v >= threshold:
            if start_idx is None:
                start_idx = i
        elif start_idx is not None:
            vals = [float(rows[j]["value"]) for j in range(start_idx, i)]
            segments.append(
                AnomalySegment(
                    start_time=str(rows[start_idx]["time"]),
                    end_time=str(rows[i - 1]["time"]),
                    duration_minutes=i - start_idx,
                    peak_value=max(vals),
                    avg_value=sum(vals) / len(vals),
                    threshold=threshold,
                )
            )
            start_idx = None

    if start_idx is not None:
        vals = [float(rows[j]["value"]) for j in range(start_idx, len(rows))]
        segments.append(
            AnomalySegment(
                start_time=str(rows[start_idx]["time"]),
                end_time=str(rows[-1]["time"]),
                duration_minutes=len(rows) - start_idx,
                peak_value=max(vals),
                avg_value=sum(vals) / len(vals),
                threshold=threshold,
            )
        )

    return segments


@router.get("/api/v1/sensors/compare", response_model=SensorCompareResponse)
@limiter.limit("120/minute")
async def sensors_compare(
    request: Request,
    equipment_id: str,
    sensor_types: str = Query(description="逗号分隔的传感器类型列表，如 temperature,vibration,current"),
    hours: int = Query(default=24, ge=1, le=168),
    operation_mode: str = Query(default="normal"),
    include_baseline: bool = Query(default=True),
    user: UserInfo = Depends(get_current_user),
):
    """多传感器对比接口：同设备多传感器叠加趋势 + 基线对比 + 异常时间线 + 相关性矩阵"""
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    st_list = [s.strip() for s in sensor_types.split(",") if s.strip()]
    if not st_list:
        raise HTTPException(status_code=400, detail="sensor_types cannot be empty")
    if len(st_list) > 6:
        raise HTTPException(status_code=400, detail="Maximum 6 sensor types allowed")

    placeholders = ",".join(["%s"] * len(st_list))
    rows = await _query(
        f"SELECT time, sensor_type, value FROM scada_sensor_data "
        f"WHERE equipment_id = %s AND sensor_type IN ({placeholders}) AND operation_mode = %s AND time >= %s "
        f"ORDER BY time ASC LIMIT 10000",
        (equipment_id, *st_list, operation_mode, since.isoformat()),
    )

    now = datetime.now(timezone.utc)

    data_by_type: Dict[str, Dict[str, Any]] = {}
    color_palette = ["#3b82f6", "#ef4444", "#10b981", "#f59e0b", "#8b5cf6", "#ec4899"]
    anomalies: List[AnomalyEvent] = []

    for idx, st in enumerate(st_list):
        th = _compute_thresholds(st)
        ts_list: List[str] = []
        vals: List[float] = []
        for r in rows:
            if r["sensor_type"] == st:
                ts_list.append(str(r["time"]))
                v = float(r["value"])
                vals.append(v)
                if v >= th["warning_high"]:
                    anomalies.append(AnomalyEvent(
                        time=str(r["time"]),
                        equipment_id=equipment_id,
                        sensor_type=st,
                        value=v,
                        threshold=th["warning_high"],
                        type="high",
                        description=f"{st} 超过预警值",
                    ))
                elif v <= th["warning_low"]:
                    anomalies.append(AnomalyEvent(
                        time=str(r["time"]),
                        equipment_id=equipment_id,
                        sensor_type=st,
                        value=v,
                        threshold=th["warning_low"],
                        type="low",
                        description=f"{st} 低于预警值",
                    ))

        ds_ts, ds_vals = _downsample(ts_list, vals, max_points=200) if len(ts_list) > 200 else (ts_list, vals)

        label_map = {"temperature": "温度", "vibration": "振动", "current": "电流",
                     "pressure": "压力", "flow": "流量", "speed": "转速"}
        data_by_type[st] = {
            "equipment_id": equipment_id,
            "sensor_type": st,
            "label": label_map.get(st, st),
            "unit": th["unit"],
            "color": color_palette[idx % len(color_palette)],
            "timestamps": ds_ts,
            "values": ds_vals,
            "avg": round(sum(vals) / len(vals), 2) if vals else 0.0,
            "max": round(max(vals), 2) if vals else 0.0,
            "min": round(min(vals), 2) if vals else 0.0,
            "warning_high": th["warning_high"],
            "warning_low": th["warning_low"],
        }

    series = [SensorCompareSeries(**data_by_type[st]) for st in st_list if st in data_by_type]

    baseline = None
    if include_baseline and st_list:
        first_st = st_list[0]
        th = _compute_thresholds(first_st)
        avg_val = data_by_type.get(first_st, {}).get("avg", (th["warning_high"] + th["warning_low"]) / 2)
        ts = data_by_type.get(first_st, {}).get("timestamps", [])
        baseline_vals = [avg_val] * len(ts)
        band_width = (th["warning_high"] - th["warning_low"]) * 0.3
        upper = [avg_val + band_width] * len(ts)
        lower = [avg_val - band_width] * len(ts)
        baseline = BaselineSeries(
            sensor_type=first_st + "_baseline",
            label="基线 (正常运行)",
            unit=th["unit"],
            timestamps=ts,
            values=baseline_vals,
            avg=avg_val,
            upper_band=upper,
            lower_band=lower,
        )

    n = len(series)
    corr_matrix = [[0.0] * n for _ in range(n)]
    for i in range(n):
        corr_matrix[i][i] = 1.0
    for i in range(n):
        for j in range(i + 1, n):
            si = series[i]
            sj = series[j]
            min_len = min(len(si.values), len(sj.values))
            if min_len > 5:
                vi = si.values[:min_len]
                vj = sj.values[:min_len]
                mi = sum(vi) / min_len
                mj = sum(vj) / min_len
                num = sum((vi[k] - mi) * (vj[k] - mj) for k in range(min_len))
                di = (sum((v - mi) ** 2 for v in vi)) ** 0.5
                dj = (sum((v - mj) ** 2 for v in vj)) ** 0.5
                if di > 0 and dj > 0:
                    c = num / (di * dj)
                    corr_matrix[i][j] = round(c, 3)
                    corr_matrix[j][i] = round(c, 3)

    anomalies.sort(key=lambda x: x.time)

    return SensorCompareResponse(
        time_range={"start": since.isoformat(), "end": now.isoformat()},
        series=series,
        baseline=baseline,
        anomalies=anomalies[:50],
        correlation_matrix=corr_matrix,
    )
