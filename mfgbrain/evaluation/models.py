"""评估核心数据模型

定义评估体系中所有数据结构：EvaluationCase、AgentRun、ToolCallEvent 等。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class GroundTruth:
    """标注真实答案"""
    pattern_ids: List[str]       # 期望命中的故障模式，按优先级排序
    root_causes: List[str]       # 期望根因关键词
    alarm_codes: List[str]       # 关联报警码


@dataclass
class ExpectedToolCall:
    """期望的工具调用"""
    tool_name: str
    required_params: Dict[str, Any] = field(default_factory=dict)
    optional_params: List[str] = field(default_factory=list)


@dataclass
class EvaluationCase:
    """一条评估用例"""
    case_id: str
    equipment_id: str
    scenario_id: str
    user_prompt: str
    ground_truth: GroundTruth
    expected_tool_chain: List[ExpectedToolCall]


@dataclass
class ToolCallEvent:
    """Agent 发出的工具调用事件"""
    id: str
    name: str
    args: Dict[str, Any]
    kind: str       # mcp_call | kg_query
    timestamp: float


@dataclass
class ToolResultEvent:
    """工具返回结果事件"""
    id: str
    name: str
    result: Any
    timestamp: float


@dataclass
class AgentRun:
    """一次 Agent 运行的完整记录"""
    case_id: str
    final_text: str
    tool_calls: List[ToolCallEvent]
    tool_results: List[ToolResultEvent]
    thinking_chunks: List[str]
    latency_ms: int
    input_tokens: int = 0
    output_tokens: int = 0
    error: Optional[str] = None


@dataclass
class MetricResult:
    """单项评估指标结果"""
    name: str
    value: float
    details: Dict[str, Any] = field(default_factory=dict)
