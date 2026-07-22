"""get_equipment_health - 设备健康诊断工具"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .base import BaseTool, ToolContext, success_response, error_response

MAX_SENSOR_TYPES = 7
MAX_READINGS_LIMIT = 50


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone(timedelta(hours=8)))
    return result


def _time_range(start_time: Optional[str], end_time: Optional[str]) -> tuple[str, str]:
    end = _parse_time(end_time) or datetime.now(timezone.utc)
    start = _parse_time(start_time) or end - timedelta(hours=24)
    if start > end:
        raise ValueError("start_time 不能晚于 end_time")
    if end - start > timedelta(days=7):
        raise ValueError("get_equipment_health 查询时间范围不能超过 7 天")
    return start.isoformat(), end.isoformat()


class GetEquipmentHealthTool(BaseTool):
    """合并查询传感器趋势、故障模式和知识子图。

    输出体积控制（必读）：
    - depth 对结果体积影响最大：depth=1 约 10-30K 字符，depth=2 可能超过 150K 字符
    - 优先使用 depth=1（默认 depth=2），子图 50 节点已够诊断结论
    - sensor_types 限定传感器类型可进一步缩小体积
    - 如果某次回复被截断，请直接用已有数据作答，不要换参数重试——重试只会多次触发截断循环
    """

    TOOL_NAME = "get_equipment_health"
    CACHE_TTL_ATTR = "cache_ttl_equipment"

    async def _discover_sensor_types(self, equipment_id: str, start_time: str, end_time: str) -> tuple[List[str], bool]:
        rows = self.ctx.tsdb.query(
            """SELECT sensor_type, MAX(time) AS latest_time
            FROM scada_sensor_data
            WHERE equipment_id = %s AND time >= %s AND time <= %s
            GROUP BY sensor_type ORDER BY MAX(time) DESC, sensor_type ASC""",
            (equipment_id, start_time, end_time),
        ) or []
        truncated = len(rows) > MAX_SENSOR_TYPES
        return [row["sensor_type"] for row in rows[:MAX_SENSOR_TYPES]], truncated

    async def _fetch_sensor_trends(
        self, equipment_id: str, sensor_types: Optional[List[str]], start_time: str,
        end_time: str, include_readings: bool, readings_limit: int,
    ) -> Dict[str, Any]:
        from .sensor import QuerySensorTrendTool
        types = list(dict.fromkeys(sensor_types or []))
        truncated = False
        if not types:
            types, truncated = await self._discover_sensor_types(equipment_id, start_time, end_time)
        tool = QuerySensorTrendTool(self.ctx)
        results = await asyncio.gather(*[
            tool.execute(equipment_id=equipment_id, sensor_type=sensor_type,
                         start_time=start_time, end_time=end_time,
                         limit=readings_limit, include_readings=include_readings)
            for sensor_type in types
        ])
        return {"success": all(result.get("success", False) for result in results), "data": [result.get("data", {}) for result in results], "results": results, "truncated": truncated}

    async def _fetch_fault_patterns(self, equipment_id: str):
        from .fault import QueryFaultPatternsTool
        return await QueryFaultPatternsTool(self.ctx).execute(equipment_id=equipment_id)

    async def _fetch_subgraph(self, equipment_id: str, depth: int = 2):
        from .subgraph import GetEquipmentSubgraphTool
        # 限制子图节点数，避免单次返回超 100K 字符触发 Hermes 落盘 → Agent 看不到数据反复重试
        return await GetEquipmentSubgraphTool(self.ctx).execute(
            equipment_id=equipment_id, depth=depth, max_nodes=50
        )

    async def _execute(
        self, equipment_id: str, sensor_types: Optional[List[str]] = None,
        depth: int = 1, start_time: Optional[str] = None,
        end_time: Optional[str] = None, detail_level: str = "summary",
        readings_limit: int = 20, **kwargs: Any,
    ) -> Dict[str, Any]:
        try:
            if detail_level not in {"summary", "readings"}:
                raise ValueError("detail_level 必须是 summary 或 readings")
            if not isinstance(readings_limit, int) or isinstance(readings_limit, bool) or not 1 <= readings_limit <= MAX_READINGS_LIMIT:
                raise ValueError("readings_limit 必须是 1-50 的整数")
            types = list(dict.fromkeys(sensor_types or []))
            if len(types) > MAX_SENSOR_TYPES:
                raise ValueError("sensor_types 最多支持 7 种")
            start, end = _time_range(start_time, end_time)
            sensor_task = self._fetch_sensor_trends(equipment_id, types, start, end, detail_level == "readings", readings_limit)
            fault_task = self._fetch_fault_patterns(equipment_id)
            subgraph_task = self._fetch_subgraph(equipment_id, depth)
            sensor_res, fault_res, subgraph_res = await asyncio.gather(sensor_task, fault_task, subgraph_task)
            warnings: list[dict[str, Any]] = []
            if sensor_res.get("truncated"):
                warnings.append({"scope": "sensor_trends", "message": "自动发现的传感器类型超过 7 种，结果已截断", "retryable": False, "hint": "请显式指定 sensor_types"})
            for result in sensor_res.get("results", []):
                if not result.get("success", False):
                    warnings.append({"scope": "sensor_trends", "message": result.get("error", "传感器趋势查询失败"), "retryable": True, "hint": "可重试或缩小时间范围"})
            if not subgraph_res.get("success", False):
                warnings.append({"scope": "subgraph", "message": "设备子图查询失败", "retryable": True, "hint": "可稍后重试"})
            fault_ok = fault_res.get("success", False)
            if not fault_ok:
                warnings.append({"scope": "fault_patterns", "message": "故障模式查询失败", "retryable": True, "hint": "可稍后重试"})
            partial = bool(warnings)
            data = {"equipment_id": equipment_id, "sensor_trends": sensor_res.get("data", []), "fault_patterns": fault_res.get("data", {}), "subgraph": subgraph_res.get("data", {})}
            result = success_response(data, self.TOOL_NAME)
            result["partial"] = partial
            result["warnings"] = warnings
            if not fault_ok:
                result["success"] = False
            return result
        except Exception as exc:
            self.logger.error("get_equipment_health failed: %s", exc)
            result = error_response(f"设备健康诊断失败: {exc}", self.TOOL_NAME)
            result["partial"] = False
            result["warnings"] = []
            return result
