"""analyze_quality - 质量分析工具

直连 TimescaleDB 分析质量检测数据，返回不良率、缺陷分布、风险等级。
从 mes_mcp.py 迁移。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .base import BaseTool, ToolContext, success_response, error_response


def _validate_id(value: Optional[str], field: str, max_len: int = 100) -> None:
    if value is not None and (not value or len(value) > max_len):
        raise ValueError(f"{field} 不能为空且长度不能超过 {max_len}")


def _validate_quality_filters(
    equipment_id: Optional[str],
    hours: int,
    limit: int,
) -> None:
    _validate_id(equipment_id, "equipment_id")
    if hours < 1 or hours > 720:
        raise ValueError("hours 必须在 1-720 之间")
    if limit < 1 or limit > 500:
        raise ValueError("limit 必须在 1-500 之间")


class AnalyzeQualityTool(BaseTool):
    TOOL_NAME = "analyze_quality"
    CACHE_TTL_ATTR = "cache_ttl_default"

    async def _execute(
        self,
        equipment_id: Optional[str] = None,
        hours: int = 24,
        limit: int = 200,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        db = self.ctx.tsdb

        try:
            _validate_quality_filters(equipment_id, hours, limit)
            since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
            conditions = ["record_time >= %s"]
            params: list = [since]
            if equipment_id:
                conditions.append("equipment_id = %s")
                params.append(equipment_id)

            where = " AND ".join(conditions)

            # 聚合统计下推到 SQL
            agg_rows = db.query(
                f"""SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN result = 'fail' THEN 1 ELSE 0 END) AS fail_count,
                    ROUND(
                        100.0 * SUM(CASE WHEN result = 'fail' THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0),
                        2
                    ) AS defect_rate
                FROM quality_records
                WHERE {where}""",
                tuple(params),
            )
            agg = agg_rows[0] if agg_rows else {}
            total = int(agg.get("total") or 0)
            fail_count = int(agg.get("fail_count") or 0)
            defect_rate = float(agg.get("defect_rate") or 0.0)

            if total == 0:
                return success_response({
                    "summary": "无质检数据",
                    "count": 0,
                    "defect_rate": 0,
                    "risk_level": "normal",
                }, self.TOOL_NAME)

            # 缺陷分布下推到 SQL
            defect_rows = db.query(
                f"""SELECT defect_type, COUNT(*) AS count
                FROM quality_records
                WHERE {where} AND defect_type IS NOT NULL
                GROUP BY defect_type""",
                tuple(params),
            )
            defect_dist = {r["defect_type"]: int(r["count"]) for r in defect_rows}

            risk_level = "normal"
            if defect_rate > 8:
                risk_level = "critical"
            elif defect_rate > 5:
                risk_level = "warning"

            findings = []
            if risk_level == "critical":
                findings.append(f"整体不良率 {defect_rate}% 超过 8% 临界值")
            elif risk_level == "warning":
                findings.append(f"整体不良率 {defect_rate}% 超过 5% 警告线")
            if defect_dist:
                top = max(defect_dist, key=defect_dist.get)
                findings.append(f"主要缺陷类型：{top}")

            recommendations = []
            if risk_level in ("warning", "critical"):
                recommendations.append("启动质量异常响应流程")
                recommendations.append("加强首件检验频率")

            # 明细只取需要的条数
            rows = db.query(
                f"""SELECT record_id, record_time, equipment_id, defect_type, result, inspection_type
                FROM quality_records
                WHERE {where}
                ORDER BY record_time DESC
                LIMIT %s""",
                tuple(params + [min(limit, 30)]),
            )

            return success_response({
                "summary": f"共分析 {total} 条质检数据，不良率 {defect_rate}%，风险等级 {risk_level}",
                "count": total,
                "defect_rate": defect_rate,
                "risk_level": risk_level,
                "defect_distribution": defect_dist,
                "findings": findings,
                "recommendations": recommendations,
                "records": rows,
            }, self.TOOL_NAME)
        except Exception as exc:
            self.logger.error("analyze_quality failed: %s", exc)
            return error_response(f"质量分析失败: {exc}", self.TOOL_NAME)


class GetEquipmentQualityTool(BaseTool):
    """质量分析粗粒度工具：包装 analyze_quality 并输出统一字段。"""

    TOOL_NAME = "get_equipment_quality"
    CACHE_TTL_ATTR = "cache_ttl_default"

    async def _fetch_quality(self, equipment_id: Optional[str], hours: int, limit: int):
        t = AnalyzeQualityTool(self.ctx)
        return await t.execute(equipment_id=equipment_id, hours=hours, limit=limit)

    async def _execute(
        self,
        equipment_id: Optional[str] = None,
        hours: int = 24,
        limit: int = 200,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        try:
            res = await self._fetch_quality(equipment_id, hours, limit)
            raw = res.get("data", {})
            data = {
                "equipment_id": equipment_id,
                "hours": hours,
                "quality_summary": raw,
                "defect_distribution": raw.get("defect_distribution", {}),
                "risk_level": raw.get("risk_level", "unknown"),
            }
            return success_response(data, self.TOOL_NAME)
        except Exception as exc:
            self.logger.error("get_equipment_quality failed: %s", exc)
            return error_response(f"质量分析失败: {exc}", self.TOOL_NAME)
