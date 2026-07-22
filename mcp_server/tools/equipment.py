"""query_equipment_status - 设备状态查询工具

直连 TimescaleDB 查询设备列表/详情。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .base import BaseTool, ToolContext, success_response, error_response

_ALLOWED_EQUIPMENT_STATUSES = {"running", "idle", "fault", "maintenance", "offline"}


def _validate_id(value: Optional[str], field: str, max_len: int = 100) -> None:
    if value is not None and (not value or len(value) > max_len):
        raise ValueError(f"{field} 不能为空且长度不能超过 {max_len}")


def _validate_equipment_filters(
    equipment_id: Optional[str],
    status: Optional[str],
    line_code: Optional[str],
    limit: int,
) -> None:
    _validate_id(equipment_id, "equipment_id")
    _validate_id(line_code, "line_code")
    if status is not None and status not in _ALLOWED_EQUIPMENT_STATUSES:
        raise ValueError(f"status 必须是 {_ALLOWED_EQUIPMENT_STATUSES} 之一")
    if limit < 1 or limit > 200:
        raise ValueError("limit 必须在 1-200 之间")


class QueryEquipmentStatusTool(BaseTool):
    TOOL_NAME = "query_equipment_status"
    CACHE_TTL_ATTR = "cache_ttl_equipment"

    async def _execute(
        self,
        equipment_id: Optional[str] = None,
        status: Optional[str] = None,
        line_code: Optional[str] = None,
        limit: int = 100,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        db = self.ctx.tsdb

        try:
            _validate_equipment_filters(equipment_id, status, line_code, limit)
            if equipment_id:
                eq = db.query_one(
                    "SELECT * FROM equipment_master WHERE equipment_id = %s",
                    (equipment_id,),
                )
                if eq is None:
                    return error_response(
                        f"设备 {equipment_id} 不存在",
                        self.TOOL_NAME,
                        hint=f"请确认设备ID {equipment_id} 是否正确",
                    )
                return success_response(eq, self.TOOL_NAME)

            conditions = []
            params: list = []
            if status:
                conditions.append("status = %s")
                params.append(status)
            if line_code:
                conditions.append("line_code = %s")
                params.append(line_code)

            where = " AND ".join(conditions) if conditions else "1=1"
            # total 取真实全量计数（不受下面 LIMIT 影响），让 Agent 知道还有多少未展示，
            # 避免误以为 equipments 就是全部。LIMIT 同时避免一次性把全表加载进 Python。
            total_rows = db.query(
                f"SELECT COUNT(*) AS cnt FROM equipment_master WHERE {where}",
                tuple(params),
            )
            total = int(total_rows[0].get("cnt", 0)) if total_rows else 0
            rows = db.query(
                f"SELECT * FROM equipment_master WHERE {where} ORDER BY equipment_id LIMIT %s",
                tuple(params + [min(limit, 200)]),
            )
            return success_response({
                "total": total,
                "returned": len(rows),
                "equipments": rows,
                "filters": {"status": status, "line_code": line_code},
            }, self.TOOL_NAME)
        except Exception as exc:
            self.logger.error("query_equipment_status failed: %s", exc)
            return error_response(f"设备状态查询失败: {exc}", self.TOOL_NAME)


# ---------------------------------------------------------------------------
# 粗粒度设备概览工具：内部并行查询状态 + 报警
# ---------------------------------------------------------------------------

import asyncio


class GetEquipmentOverviewTool(BaseTool):
    """合并查询设备状态与告警历史，对外表现为单个工具调用。"""

    TOOL_NAME = "get_equipment_overview"
    CACHE_TTL_ATTR = "cache_ttl_equipment"

    async def _fetch_status(self, equipment_id: str):
        from .equipment import QueryEquipmentStatusTool
        t = QueryEquipmentStatusTool(self.ctx)
        return await t.execute(equipment_id=equipment_id, limit=1)

    async def _fetch_alarm(self, equipment_id: str, alarm_limit: int = 10):
        from .alarm import QueryAlarmHistoryTool
        t = QueryAlarmHistoryTool(self.ctx)
        return await t.execute(equipment_id=equipment_id, limit=alarm_limit)

    async def _execute(
        self,
        equipment_id: str,
        alarm_limit: int = 10,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        try:
            status_task = self._fetch_status(equipment_id)
            alarm_task = self._fetch_alarm(equipment_id, alarm_limit)
            status_res, alarm_res = await asyncio.gather(status_task, alarm_task)

            alarm_data = alarm_res.get("data", {})
            code_summary = alarm_data.get("alarm_code_summary") or {}
            data = {
                "equipment_id": equipment_id,
                "status": status_res.get("data", {}),
                "health_score": None,
                "active_alarms": alarm_data.get("total_active_alarms", 0),
                "alarm_history": alarm_data,
                # 各等级活动报警数（pre-formatted text + dict）：Agent 直接引用 by_level_text，禁止手动加总
                "active_by_level": alarm_data.get("active_by_level", {}),
                "by_level_text": alarm_data.get("by_level_text", ""),
                # 合法报警码白名单：Agent 必须从此列表逐字引用报警码，
                # 禁止根据命名模式（如看到 PRES_LOW_01 就推断 PRES_LOW_02）编造新码。
                "valid_alarm_codes": list(code_summary.keys()),
                # 当前活动报警码列表（SQL 直接聚合 status='active' 得到）：
                # Agent 应逐字引用此列表回答"当前哪个报警在活动"，禁止用历史频次推断。
                "active_alarm_codes": alarm_data.get("active_alarm_codes", []),
                # 逐码点名等级的显式文本：防 judge/agent 把 by_level_text 聚合分布
                # 张冠李戴到具体报警码（如误判 TEMP_HIGH_01=warning）。直接引用本字段。
                "active_alarm_codes_text": alarm_data.get("active_alarm_codes_text", ""),
                "active_alarms_detail": alarm_data.get("active_alarms_detail", {}),
            }
            return success_response(data, self.TOOL_NAME)
        except Exception as exc:
            self.logger.error("get_equipment_overview failed: %s", exc)
            return error_response(f"设备概览查询失败: {exc}", self.TOOL_NAME)
