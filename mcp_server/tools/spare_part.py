"""query_spare_parts - 备件库存查询工具

直连 TimescaleDB 查询备件库存。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .base import BaseTool, ToolContext, success_response, error_response


def _validate_id(value: Optional[str], field: str, max_len: int = 100) -> None:
    if value is not None and (not value or len(value) > max_len):
        raise ValueError(f"{field} 不能为空且长度不能超过 {max_len}")


class QuerySparePartsTool(BaseTool):
    TOOL_NAME = "query_spare_parts"
    CACHE_TTL_ATTR = "cache_ttl_spare_part"

    async def _execute(
        self,
        part_id: Optional[str] = None,
        equipment_id: Optional[str] = None,
        low_stock_only: bool = False,
        limit: int = 50,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        db = self.ctx.tsdb

        try:
            _validate_id(part_id, "part_id")
            _validate_id(equipment_id, "equipment_id")
            if limit < 1 or limit > 500:
                raise ValueError("limit 必须在 1-500 之间")

            if part_id:
                part = db.query_one(
                    "SELECT * FROM spare_parts WHERE part_id = %s",
                    (part_id,),
                )
                if part is None:
                    return error_response(f"备件 {part_id} 不存在", self.TOOL_NAME)
                return success_response({"part": part}, self.TOOL_NAME)

            if low_stock_only:
                rows = db.query(
                    "SELECT * FROM spare_parts WHERE stock_quantity < safety_stock ORDER BY (safety_stock - stock_quantity) DESC LIMIT %s",
                    (limit,),
                )
                return success_response({
                    "total": len(rows),
                    "parts": rows,
                    "low_stock_alert": True,
                }, self.TOOL_NAME)

            conditions = []
            params: list = []
            if equipment_id:
                conditions.append("compatible_equipments ? %s")
                params.append(equipment_id)

            where = " AND ".join(conditions) if conditions else "1=1"
            rows = db.query(
                f"SELECT * FROM spare_parts WHERE {where} ORDER BY part_id LIMIT %s",
                tuple(params + [limit]),
            )
            return success_response({
                "total": len(rows),
                "parts": rows,
                "filters": {"equipment_id": equipment_id},
            }, self.TOOL_NAME)
        except Exception as exc:
            self.logger.error("query_spare_parts failed: %s", exc)
            return error_response(f"备件库存查询失败: {exc}", self.TOOL_NAME)
