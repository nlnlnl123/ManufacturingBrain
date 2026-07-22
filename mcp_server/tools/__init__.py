"""MCP 工具集合

所有工具类集中在此导出。细粒度工具（query_equipment_status /
query_sensor_trend / query_alarm_history / query_fault_patterns /
get_equipment_subgraph / analyze_quality 等）被粗粒度工具
（get_equipment_overview / get_equipment_health / get_equipment_quality）
在内部复用。
"""

from __future__ import annotations

from .base import BaseTool, ToolContext, success_response, error_response, parse_datetime, format_item
from .equipment import QueryEquipmentStatusTool, GetEquipmentOverviewTool
from .sensor import QuerySensorTrendTool
from .alarm import QueryAlarmHistoryTool
from .workorder import QueryWorkordersTool, CreateWorkorderTool
from .spare_part import QuerySparePartsTool
from .quality import AnalyzeQualityTool, GetEquipmentQualityTool
from .report import GenerateReportTool
from .fault import QueryFaultPatternsTool
from .subgraph import GetEquipmentSubgraphTool
from .health import GetEquipmentHealthTool

# 所有工具类（有序）
ALL_TOOL_CLASSES: list = [
    # MES 时序数据模块
    QueryEquipmentStatusTool,
    GetEquipmentOverviewTool,
    QuerySensorTrendTool,
    QueryAlarmHistoryTool,
    QueryWorkordersTool,
    CreateWorkorderTool,
    QuerySparePartsTool,
    AnalyzeQualityTool,
    GetEquipmentQualityTool,
    GenerateReportTool,
    # 图谱推理模块
    QueryFaultPatternsTool,
    GetEquipmentSubgraphTool,
    # 粗粒度健康诊断
    GetEquipmentHealthTool,
]

__all__ = [
    # base
    "BaseTool",
    "ToolContext",
    "success_response",
    "error_response",
    "parse_datetime",
    "format_item",
    # MES 工具
    "QueryEquipmentStatusTool",
    "GetEquipmentOverviewTool",
    "QuerySensorTrendTool",
    "QueryAlarmHistoryTool",
    "QueryWorkordersTool",
    "CreateWorkorderTool",
    "QuerySparePartsTool",
    "AnalyzeQualityTool",
    "GetEquipmentQualityTool",
    "GenerateReportTool",
    # 图谱工具
    "QueryFaultPatternsTool",
    "GetEquipmentSubgraphTool",
    # 健康诊断
    "GetEquipmentHealthTool",
    # registry
    "ALL_TOOL_CLASSES",
]
