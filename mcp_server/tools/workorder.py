"""query_workorders - 工单查询与创建工具

直连 TimescaleDB 查询/创建/更新工单。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import uuid4

from .base import BaseTool, ToolContext, success_response, error_response

_ALLOWED_STATUSES = {"pending", "planned", "in_progress", "completed", "delayed", "cancelled"}
_ALLOWED_STATUS_MAP = {
    "pending": "planned",  # Agent 自然语言"待处理"→ 数据库配对的"planned"
}


def _validate_iso_datetime(value: str, field: str) -> None:
    """校验时间字符串是否为合法 ISO 8601 格式。"""
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} 必须是合法 ISO 8601 时间格式") from exc


def _validate_workorder_filters(
    status: Optional[str],
    equipment_id: Optional[str],
    start_time: Optional[str],
    end_time: Optional[str],
    limit: int,
) -> None:
    if status is not None and status not in _ALLOWED_STATUSES:
        raise ValueError(f"status 必须是 {_ALLOWED_STATUSES} 之一")
    if equipment_id is not None and (not equipment_id or len(equipment_id) > 100):
        raise ValueError("equipment_id 不能为空且长度不能超过 100")
    if start_time:
        _validate_iso_datetime(start_time, "start_time")
    if end_time:
        _validate_iso_datetime(end_time, "end_time")
    if limit < 1 or limit > 500:
        raise ValueError("limit 必须在 1-500 之间")


def _compute_overdue(row: Dict[str, Any], now: datetime) -> float | None:
    """计算工单的逾期小时数（正=已超时，负=尚未到期，None=无法计算）。"""
    planned_end = row.get("planned_end_time")
    if not planned_end:
        return None
    try:
        end_str = str(planned_end).replace("Z", "+00:00") if isinstance(planned_end, str) else str(planned_end)
        end_dt = datetime.fromisoformat(end_str)
        # 确保两个 datetime 都是 timezone-aware
        if end_dt.tzinfo is None:
            end_dt = end_dt.replace(tzinfo=timezone.utc)
        return round((now - end_dt).total_seconds() / 3600, 1)
    except (ValueError, TypeError):
        return None


class QueryWorkordersTool(BaseTool):
    TOOL_NAME = "query_workorders"
    CACHE_TTL_ATTR = "cache_ttl_workorder"

    async def _execute(
        self,
        status: Optional[str] = None,
        equipment_id: Optional[str] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        limit: int = 50,
        include_summary: bool = True,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        db = self.ctx.tsdb

        try:
            _validate_workorder_filters(status, equipment_id, start_time, end_time, limit)
            # 将 Agent 自然语言的 status 映射为数据库实际值
            if status:
                status = _ALLOWED_STATUS_MAP.get(status.strip().lower(), status)
            conditions = []
            params: list = []
            if status:
                conditions.append("status = %s")
                params.append(status)
            if equipment_id:
                conditions.append("equipment_id = %s")
                params.append(equipment_id)
            if start_time:
                conditions.append("planned_start_time >= %s")
                params.append(start_time)
            if end_time:
                conditions.append("planned_start_time <= %s")
                params.append(end_time)

            where = " AND ".join(conditions) if conditions else "1=1"

            # 1) 主查询：按时间倒序取 limit 条
            rows = db.query(
                f"SELECT * FROM mes_workorders WHERE {where} ORDER BY planned_start_time DESC LIMIT %s",
                tuple(params + [limit]),
            )

            # 1.5) 精确计算每条工单的逾期小时数（工具精确计算，避免 Agent LLM 算术误差）
            _now = datetime.now(timezone.utc)
            for row in rows:
                row["overdue_hours"] = _compute_overdue(row, _now)

            # 状态分布
            status_dist = {}
            for r in rows:
                s = r.get("status", "unknown")
                status_dist[s] = status_dist.get(s, 0) + 1

            result: Dict[str, Any] = {
                "total": len(rows),
                "status_distribution": status_dist,
                "workorders": rows[:50],
            }

            # 2) 按描述类型聚合统计（不限 limit，精确计数）
            if include_summary:
                summary_rows = db.query(
                    f"""SELECT
                        SPLIT_PART(description, ' - ', 1) AS base_type,
                        COUNT(*) AS count
                    FROM mes_workorders
                    WHERE {where}
                    GROUP BY base_type
                    ORDER BY count DESC""",
                    tuple(params),
                )
                desc_summary = {}
                for sr in summary_rows:
                    bt = sr.get("base_type", "其他")
                    desc_summary[bt] = int(sr.get("count", 0))
                result["description_summary"] = desc_summary

                # 3) 按优先级+状态交叉统计
                # ⚠️ 不再从独立 SQL 查询，而是从 rows（主查询结果）计算。
                # 避免 priority_status_summary 与 status_distribution 因独立查询产生数据不一致。
                ps_summary: Dict[str, Dict[str, int]] = {}
                for r in rows:
                    p = str(r.get("priority", "?"))
                    s = r.get("status", "unknown")
                    inner = ps_summary.setdefault(p, {})
                    inner[s] = inner.get(s, 0) + 1
                result["priority_status_summary"] = ps_summary

            return success_response(result, self.TOOL_NAME)
        except Exception as exc:
            self.logger.error("query_workorders failed: %s", exc)
            return error_response(f"工单查询失败: {exc}", self.TOOL_NAME)


def _resolve_product_code(db: Any, equipment_id: str) -> str:
    """从 equipment_status_log 自动推断设备的最近 product_code。

    Args:
        db: 数据库连接对象
        equipment_id: 设备 ID

    Returns:
        最近的产品编码；无记录时回退为 PROD-{equipment_id}
    """
    try:
        rows = db.query(
            "SELECT product_code FROM equipment_status_log "
            "WHERE equipment_id = %s AND product_code IS NOT NULL AND product_code != '' "
            "ORDER BY record_time DESC LIMIT 1",
            (equipment_id,),
        )
        if rows and rows[0].get("product_code"):
            return rows[0]["product_code"]
    except Exception:
        pass
    return f"PROD-{equipment_id}"


class CreateWorkorderTool(BaseTool):
    TOOL_NAME = "create_workorder"
    CACHE_TTL_ATTR = None  # 写操作禁用缓存

    # priority 字符串到数据库 INTEGER 的映射（DB schema: 1=highest, 5=lowest）
    _PRIORITY_MAP = {
        "urgent": 1,
        "high": 2,
        "medium": 3,
        "low": 5,
    }

    async def _execute(
        self,
        equipment_id: str,
        work_type: str,
        description: str,
        priority: str = "medium",
        assigned_to: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        db = self.ctx.tsdb

        try:
            workorder_id = f"WO-{uuid4().hex[:8].upper()}"
            now = datetime.now(timezone.utc).isoformat()
            # 将字符串优先级映射为数据库 INTEGER
            priority_int = self._PRIORITY_MAP.get(priority.strip().lower(), 3)

            # 自动填充 product_code：查询设备最近生产的产品
            product_code = _resolve_product_code(db, equipment_id)

            db.execute(
                """INSERT INTO mes_workorders
                   (workorder_id, equipment_id, product_code, description, priority, assigned_to, status, planned_start_time, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, 'planned', %s, %s)""",
                (workorder_id, equipment_id, product_code, f"[{work_type}] {description}", priority_int, assigned_to, now, now),
            )

            # 创建工单后失效工单查询缓存，避免读到旧列表
            if self.ctx.cache:
                self.ctx.cache.invalidate("query_workorders")

            return success_response({
                "workorder_id": workorder_id,
                "equipment_id": equipment_id,
                "type": work_type,
                "priority": priority,
                "status": "planned",
            }, self.TOOL_NAME)
        except Exception as exc:
            self.logger.error("create_workorder failed: %s", exc)
            return error_response(f"工单创建失败: {exc}", self.TOOL_NAME)
