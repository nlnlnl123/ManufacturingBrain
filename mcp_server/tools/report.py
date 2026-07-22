"""generate_report - 综合日报生成工具

直连 TimescaleDB 并行汇总传感器、报警、工单、质量、能耗数据。
从 mes_mcp.py 迁移。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

from .base import BaseTool, ToolContext, success_response, error_response


class GenerateReportTool(BaseTool):
    TOOL_NAME = "generate_report"
    CACHE_TTL_ATTR = "cache_ttl_default"

    async def _execute(self, **kwargs: Any) -> Dict[str, Any]:
        db = self.ctx.tsdb

        try:
            now = datetime.now(timezone.utc)
            date_str = now.strftime("%Y-%m-%d")
            since = (now - timedelta(hours=24)).isoformat()

            # 并行查询 5 大模块
            sensor_rows, alarm_rows, wo_rows, qual_rows, energy_rows = await asyncio.gather(
                asyncio.to_thread(db.query,
                    "SELECT equipment_id, sensor_type, AVG(value) as avg_val, MAX(value) as max_val, MIN(value) as min_val "
                    "FROM scada_sensor_data WHERE time >= %s GROUP BY equipment_id, sensor_type ORDER BY equipment_id",
                    (since,)),
                asyncio.to_thread(db.query,
                    "SELECT alarm_level, "
                    "  COUNT(*) as cnt, "
                    "  SUM(CASE WHEN status = 'active' THEN 1 ELSE 0 END) as active_cnt, "
                    "  SUM(CASE WHEN status = 'acknowledged' THEN 1 ELSE 0 END) as acknowledged_cnt, "
                    "  SUM(CASE WHEN status = 'cleared' THEN 1 ELSE 0 END) as cleared_cnt "
                    "FROM scada_alarms WHERE time >= %s GROUP BY alarm_level",
                    (since,)),
                asyncio.to_thread(db.query,
                    "SELECT status, COUNT(*) as cnt FROM mes_workorders GROUP BY status",
                    ()),
                asyncio.to_thread(db.query,
                    "SELECT result, COUNT(*) as cnt FROM quality_records WHERE record_time >= %s GROUP BY result",
                    (since,)),
                asyncio.to_thread(db.query,
                    "SELECT equipment_id, SUM(power_kwh) as total_kwh, "
                    "  SUM(compressed_air_m3) as total_air, "
                    "  SUM(cooling_water_l) as total_water "
                    "FROM energy_consumption WHERE record_time >= %s "
                    "GROUP BY equipment_id ORDER BY total_kwh DESC LIMIT 20",
                    (since,)),
            )

            # 汇总
            # alarm_distribution = 各级别「总」报警数（含所有 status）
            # alarm_active_distribution = 各级别「活动(active)」报警数，由 SQL 直接下推，
            #   避免下游 Agent 把 total 计数误读为「活动」计数产生幻觉。
            # !! 键值已从数字代码（1/2/3）转为可读标签（info/warning/critical），
            #    Agent 直接引用标签即可，无需猜测「1=?」映射关系（防 hallucination）。
            _ALARM_LEVEL_LABEL = {"1": "info", "2": "warning", "3": "critical"}
            alarm_distribution = {}
            alarm_active_distribution = {}
            alarm_acknowledged_distribution = {}
            alarm_cleared_distribution = {}
            for r in alarm_rows:
                lvl_code = str(r.get("alarm_level", ""))
                label = _ALARM_LEVEL_LABEL.get(lvl_code)
                if label is None:
                    continue  # 跳过未知等级（不影响累计计数）
                alarm_distribution[label] = int(r.get("cnt", 0) or 0)
                alarm_active_distribution[label] = int(r.get("active_cnt", 0) or 0)
                alarm_acknowledged_distribution[label] = int(r.get("acknowledged_cnt", 0) or 0)
                alarm_cleared_distribution[label] = int(r.get("cleared_cnt", 0) or 0)
            alarm_total = sum(alarm_distribution.values())
            alarm_active_total = sum(alarm_active_distribution.values())
            alarm_acknowledged_total = sum(alarm_acknowledged_distribution.values())
            alarm_cleared_total = sum(alarm_cleared_distribution.values())
            # 活动 critical 总数：level=3 且 status=active 的报警数。
            # 这是「声称检测到活动 critical 报警」幻觉的根因——原 SQL 只返回 total，
            # Agent 拿不到 active 真值，只能把 total critical 数(102)说成「活动」活动报警。
            # 现在由 SQL 预聚合，Agent 逐字引用 active_critical 即可，0 则明确无活动 critical。
            alarm_active_critical = int(alarm_active_distribution.get("critical", 0))
            wo_summary = {r.get("status", "unknown"): r.get("cnt", 0) for r in wo_rows}
            qual_total = sum(r.get("cnt", 0) for r in qual_rows)
            qual_fail = sum(r.get("cnt", 0) for r in qual_rows if r.get("result") == "fail")
            defect_rate = round(qual_fail / qual_total * 100, 2) if qual_total else 0.0

            return success_response({
                "date": date_str,
                "time_range": {
                    "label": "最近24小时",
                    "since": since,
                    "until": now.isoformat(),
                    "timezone": "UTC",
                },
                "sensors": {
                    "monitoring_points": len(sensor_rows),
                    "sensor_types": len(set(r.get("sensor_type", "") for r in sensor_rows)),
                    "note": f"共 {len(set(r.get('sensor_type', '') for r in sensor_rows))} 种传感器类型，分布在 {len(set(r.get('equipment_id', '') for r in sensor_rows))} 台设备上，合计 {len(sensor_rows)} 个监测点",
                    "summary": sensor_rows[:20],
                },
                "alarms": {
                    "distribution": alarm_distribution,
                    "total": alarm_total,
                    # 活动(active)报警计数——幻觉根因的权威真值来源
                    "active_distribution": alarm_active_distribution,
                    "active_total": alarm_active_total,
                    "active_critical": alarm_active_critical,
                    # 其余状态显式拆出，避免「总数 − active」这种隐式差造成误读
                    "acknowledged_distribution": alarm_acknowledged_distribution,
                    "acknowledged_total": alarm_acknowledged_total,
                    "cleared_distribution": alarm_cleared_distribution,
                    "cleared_total": alarm_cleared_total,
                },
                # 安全提醒：仅在确实存在「活动 critical 报警」时由数据驱动生成，
                # 杜绝 Agent 凭 total 计数臆造「检测到活动 critical 报警」的告警幻觉。
                "safety_advisory": (
                    "🛑 安全提醒：检测到 {} 条活动 critical 级别报警，存在紧急安全风险。"
                    "检修前必须先停机挂牌，确认设备已断电，遵循工厂 LOTO 安全规范。".format(
                        alarm_active_critical
                    )
                    if alarm_active_critical > 0 else None
                ),
                "workorders": {"distribution": wo_summary, "total": sum(wo_summary.values())},
                "quality": {"defect_rate": defect_rate, "total": qual_total, "fail": qual_fail},
                "energy": energy_rows,
            }, self.TOOL_NAME)
        except Exception as exc:
            self.logger.error("generate_report failed: %s", exc)
            return error_response(f"日报生成失败: {exc}", self.TOOL_NAME)
