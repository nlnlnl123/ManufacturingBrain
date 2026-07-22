"""mfgbrain/schemas.py — Pydantic 请求 / 响应模型

所有 FastAPI 路由使用的 Pydantic 模型集中定义于此，避免 api.py 过度膨胀。
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator


class HealthResponse(BaseModel):
    """健康检查响应（始终 200）"""
    status: Literal["ok"] = "ok"
    version: str = "0.1.0"
    service: str = "mfgbrain"


class ReadyResponse(BaseModel):
    """就绪检查响应（含依赖状态）"""
    status: Literal["ready", "degraded", "unavailable"]
    neo4j: bool
    message: str = ""


class EquipmentSummary(BaseModel):
    """设备摘要（列表用）"""
    equipment_id: str
    name: str
    model: Optional[str] = None
    line_code: Optional[str] = None
    status: str = "running"
    health_score: float = 100.0
    critical_level: int = 2


class DiagnoseRequest(BaseModel):
    """故障诊断请求"""
    symptoms: List[str] = Field(
        default_factory=list,
        description="症状描述关键词列表，如 ['温度过高', '异响']",
    )
    alarm_codes: List[str] = Field(
        default_factory=list,
        description="当前设备报警代码列表，如 ['ALM-001', 'ALM-005']",
    )
    equipment_id: Optional[str] = Field(
        default=None,
        description="设备 ID（可选，提供后会查询该设备专属的故障模式）",
    )
    top_k: int = Field(
        default=5,
        ge=1,
        le=20,
        description="返回前 K 个候选模式",
    )

    @field_validator("symptoms", "alarm_codes")
    @classmethod
    def _strip(cls, v: List[str]) -> List[str]:
        return [s.strip() for s in v if s and s.strip()]


class DiagnoseResponse(BaseModel):
    """故障诊断响应"""
    query: Dict[str, Any]
    matches: List[Dict[str, Any]]
    count: int


class FeedbackRequest(BaseModel):
    """反馈提交请求"""
    pattern_id: str = Field(..., min_length=1, description="被反馈的故障模式 ID")
    accepted: bool = Field(..., description="True=确认命中, False=误判")
    actual_pattern_id: Optional[str] = Field(
        default=None,
        description="误判时用户标注的真实模式 ID",
    )
    note: Optional[str] = Field(default=None, description="用户备注")
    operator: Optional[str] = Field(default=None, description="反馈人")


class FeedbackResponse(BaseModel):
    """反馈应用结果"""
    changes: Dict[str, Dict[str, float]]
    total: int
    pattern_id: str
    accepted: bool


class SubgraphFormat(BaseModel):
    """子图响应（默认格式为通用 dict）"""
    center_id: Optional[str] = None
    center_label: Optional[str] = None
    truncated: bool = False
    stats: Dict[str, int]
    nodes: List[Dict[str, Any]]
    edges: List[Dict[str, Any]]


class KnowledgeGraphQueryRequest(BaseModel):
    """知识图谱 Cypher 查询请求"""
    query: str = Field(..., min_length=1, description="Cypher 只读查询语句")


class KnowledgeGraphNode(BaseModel):
    """知识图谱节点"""
    id: str
    labels: List[str]
    properties: Dict[str, Any]


class KnowledgeGraphLink(BaseModel):
    """知识图谱关系"""
    source: str
    target: str
    type: str
    properties: Dict[str, Any]


class KnowledgeGraphResponse(BaseModel):
    """知识图谱查询响应"""
    nodes: List[KnowledgeGraphNode]
    links: List[KnowledgeGraphLink]


class DiagnoseTraceRequest(BaseModel):
    """故障溯源请求"""
    equipment_id: str = Field(..., description="设备ID")
    symptoms: List[str] = Field(default_factory=list, description="症状关键词列表")
    alarm_codes: List[str] = Field(default_factory=list, description="报警代码列表")
    top_k: int = Field(default=5, ge=1, le=20, description="返回前K个候选模式")


class DiagnoseTraceMatch(BaseModel):
    """故障溯源匹配项"""
    pattern_id: str
    pattern_name: str
    confidence: float
    rank: int
    summary: str
    path_node_ids: List[str]
    root_cause: str
    solutions: List[Dict[str, Any]]
    required_parts: List[Dict[str, Any]]


class DiagnoseTraceGraph(BaseModel):
    """故障溯源图数据"""
    nodes: List[KnowledgeGraphNode]
    links: List[KnowledgeGraphLink]
    highlight_paths: List[List[str]]


class DiagnoseTraceResponse(BaseModel):
    """故障溯源响应"""
    query: Dict[str, Any]
    center_node: KnowledgeGraphNode
    matches: List[DiagnoseTraceMatch]
    graph: DiagnoseTraceGraph


class ImpactAnalysisResponse(BaseModel):
    """影响分析响应"""
    equipment_id: str
    equipment_name: str
    direction: str
    upstream: Dict[str, Any]
    downstream: Dict[str, Any]
    graph: Dict[str, Any]


class IncidentSyncRequest(BaseModel):
    """事件同步到知识图谱请求"""
    correlation_id: Optional[str] = None
    equipment_id: str
    workorder_id: Optional[str] = None
    maintenance_id: Optional[str] = None
    alarm_code: Optional[str] = None
    pattern_id: Optional[str] = None
