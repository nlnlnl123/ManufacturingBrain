"""backend/routers/export.py — 数据导出端点（CSV / XLSX）"""
import csv
import io
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from backend.deps import _query
from backend.auth import get_current_user, UserInfo

try:
    from openpyxl import Workbook
    HAS_OPENPYXL = True
except ImportError:
    HAS_OPENPYXL = False

router = APIRouter()


@router.get("/api/v1/export/sensors")
async def export_sensors(
    format: str = Query(default="csv", pattern="^(csv|xlsx)$"),
    equipment_id: Optional[str] = None,
    hours: int = Query(default=24, ge=1, le=720),
    user: UserInfo = Depends(get_current_user),
):
    """导出传感器历史数据"""
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    conditions = ["time >= %s"]
    params: list = [since.isoformat()]
    if equipment_id:
        conditions.append("equipment_id = %s")
        params.append(equipment_id)
    where = " AND ".join(conditions)

    rows = await _query(
        f"SELECT time, equipment_id, sensor_type, value, unit, quality_code "
        f"FROM scada_sensor_data WHERE {where} ORDER BY time DESC LIMIT 20000",
        tuple(params),
    )

    if format == "csv":
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["时间", "设备编号", "传感器类型", "数值", "单位", "质量码"])
        for r in rows:
            writer.writerow([
                str(r["time"]), r["equipment_id"], r["sensor_type"],
                float(r["value"]), r["unit"], r.get("quality_code", 0),
            ])
        output.seek(0)
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv; charset=utf-8-sig",
            headers={
                "Content-Disposition":
                    f"attachment; filename=sensors_{datetime.now():%Y%m%d_%H%M}.csv"
            },
        )

    elif format == "xlsx":
        if not HAS_OPENPYXL:
            raise HTTPException(status_code=501, detail="openpyxl not installed")
        wb = Workbook()
        ws = wb.active
        ws.title = "传感器数据"
        ws.append(["时间", "设备编号", "传感器类型", "数值", "单位", "质量码"])
        for r in rows:
            ws.append([
                str(r["time"]), r["equipment_id"], r["sensor_type"],
                float(r["value"]), r["unit"], r.get("quality_code", 0),
            ])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition":
                    f"attachment; filename=sensors_{datetime.now():%Y%m%d_%H%M}.xlsx"
            },
        )

    raise HTTPException(status_code=400, detail=f"Unsupported format: {format}")


@router.get("/api/v1/export/alarms")
async def export_alarms(
    format: str = Query(default="csv", pattern="^(csv|xlsx)$"),
    hours: int = Query(default=168, ge=1, le=720),
    user: UserInfo = Depends(get_current_user),
):
    """导出报警历史数据"""
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    rows = await _query(
        "SELECT time, equipment_id, alarm_code, alarm_level, description "
        "FROM scada_alarms WHERE time >= %s ORDER BY time DESC LIMIT 10000",
        (since.isoformat(),),
    )

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["报警时间", "设备编号", "报警代码", "报警级别", "详情"])
    for r in rows:
        writer.writerow([
            str(r["time"]), r["equipment_id"],
            r["alarm_code"], r["alarm_level"], r.get("description", ""),
        ])
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8-sig",
        headers={
            "Content-Disposition":
                f"attachment; filename=alarms_{datetime.now():%Y%m%d_%H%M}.csv"
        },
    )
