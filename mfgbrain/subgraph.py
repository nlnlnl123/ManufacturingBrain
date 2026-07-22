"""MfgBrain 子图抽取

围绕某个核心节点（设备 / 故障模式）抽取 N 跳子图，转换为前端可视化格式。

支持的输出格式：
- **raw**: 原始 {nodes, edges, truncated}
- **cytoscape**: Cytoscape.js 元素数组
- **vis**: vis.js nodes/edges 格式
- **d3**: D3 force-layout 兼容格式

节点颜色规则（按第一个 label 着色）：
- Equipment: #4A90E2 (蓝)
- AlarmCode: #F5A623 (橙)
- FaultPattern: #D0021B (红)
- SparePart: #7ED321 (绿)
- WorkOrder: #9013FE (紫)
- Workshop: #50E3C2 (青)
- ProductionLine: #B8E986 (浅绿)
- 默认: #9B9B9B (灰)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .config import MfgBrainConfig, get_default_config
from .repository import GraphRepository
from .schema import GraphSchema

logger = logging.getLogger(__name__)


# 标签 -> 颜色 / 形状
_LABEL_VISUALS: Dict[str, Dict[str, str]] = {
    GraphSchema.LABEL_EQUIPMENT:  {"color": "#4A90E2", "shape": "ellipse"},
    GraphSchema.LABEL_ALARM:      {"color": "#F5A623", "shape": "triangle"},
    GraphSchema.LABEL_PATTERN:    {"color": "#D0021B", "shape": "diamond"},
    GraphSchema.LABEL_PART:       {"color": "#7ED321", "shape": "hexagon"},
    GraphSchema.LABEL_WORKORDER:  {"color": "#9013FE", "shape": "rectangle"},
    GraphSchema.LABEL_WORKSHOP:   {"color": "#50E3C2", "shape": "round-rectangle"},
    GraphSchema.LABEL_LINE:       {"color": "#B8E986", "shape": "round-rectangle"},
}

_DEFAULT_VISUAL = {"color": "#9B9B9B", "shape": "dot"}


# ---------------------------------------------------------------------------
# 数据类
# ---------------------------------------------------------------------------

@dataclass
class SubgraphNode:
    id: str
    labels: List[str]
    properties: Dict[str, Any] = field(default_factory=dict)

    def primary_label(self) -> str:
        return self.labels[0] if self.labels else "Unknown"


@dataclass
class SubgraphEdge:
    source: str
    target: str
    type: str
    properties: Dict[str, Any] = field(default_factory=dict)


@dataclass
class SubgraphResult:
    nodes: List[SubgraphNode]
    edges: List[SubgraphEdge]
    truncated: bool = False
    center_id: Optional[str] = None
    center_label: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "center_id": self.center_id,
            "center_label": self.center_label,
            "truncated": self.truncated,
            "stats": {
                "node_count": len(self.nodes),
                "edge_count": len(self.edges),
            },
            "nodes": [
                {"id": n.id, "labels": n.labels, "properties": n.properties}
                for n in self.nodes
            ],
            "edges": [
                {"source": e.source, "target": e.target,
                 "type": e.type, "properties": e.properties}
                for e in self.edges
            ],
        }

    # ---------------------------------------------------------------------
    # 可视化格式转换
    # ---------------------------------------------------------------------

    def to_cytoscape(self) -> Dict[str, Any]:
        """Cytoscape.js 元素数组"""
        elements: List[Dict[str, Any]] = []
        for n in self.nodes:
            visual = _LABEL_VISUALS.get(n.primary_label(), _DEFAULT_VISUAL)
            elements.append({
                "group": "nodes",
                "data": {
                    "id": n.id,
                    "label": n.properties.get("name") or n.properties.get("code") or n.id,
                    "labels": n.labels,
                    **{k: v for k, v in n.properties.items()
                       if isinstance(v, (str, int, float, bool))},
                },
                "style": {
                    "background-color": visual["color"],
                    "shape": visual["shape"],
                },
            })
        for i, e in enumerate(self.edges):
            elements.append({
                "group": "edges",
                "data": {
                    "id": f"e{i}",
                    "source": e.source,
                    "target": e.target,
                    "label": e.type,
                    **{k: v for k, v in e.properties.items()
                       if isinstance(v, (str, int, float, bool))},
                },
            })
        return {"elements": elements, "truncated": self.truncated}

    def to_vis(self) -> Dict[str, Any]:
        """vis.js nodes/edges 格式"""
        nodes = []
        for n in self.nodes:
            visual = _LABEL_VISUALS.get(n.primary_label(), _DEFAULT_VISUAL)
            nodes.append({
                "id": n.id,
                "label": n.properties.get("name") or n.properties.get("code") or n.id,
                "group": n.primary_label(),
                "color": visual["color"],
                "shape": visual["shape"],
                "title": str(n.properties),
            })
        edges = [
            {
                "from": e.source,
                "to": e.target,
                "label": e.type,
                "arrows": "to",
            }
            for e in self.edges
        ]
        return {"nodes": nodes, "edges": edges, "truncated": self.truncated}

    def to_d3(self) -> Dict[str, Any]:
        """D3 force-layout 兼容格式"""
        return {
            "nodes": [
                {
                    "id": n.id,
                    "group": n.primary_label(),
                    "label": n.properties.get("name") or n.properties.get("code") or n.id,
                }
                for n in self.nodes
            ],
            "links": [
                {"source": e.source, "target": e.target, "type": e.type}
                for e in self.edges
            ],
        }


# ---------------------------------------------------------------------------
# SubgraphExtractor
# ---------------------------------------------------------------------------

class SubgraphExtractor:
    """子图抽取器

    用法::

        extractor = SubgraphExtractor(repo)
        sub = extractor.extract_equipment_subgraph("A-03-001", depth=2)
        cytoscape_data = sub.to_cytoscape()
    """

    def __init__(
        self,
        repo: GraphRepository,
        config: Optional[MfgBrainConfig] = None,
    ):
        self.repo = repo
        self.config = config or get_default_config()

    def extract_equipment_subgraph(
        self,
        equipment_id: str,
        depth: Optional[int] = None,
        max_nodes: Optional[int] = None,
    ) -> SubgraphResult:
        """抽取设备为中心的 N 跳子图"""
        depth = depth if depth is not None else self.config.default_subgraph_depth
        max_nodes = max_nodes if max_nodes is not None else self.config.max_subgraph_nodes

        raw = self.repo.get_equipment_subgraph_raw(
            equipment_id=equipment_id,
            depth=depth,
            max_nodes=max_nodes,
        )
        nodes = [SubgraphNode(**n) for n in raw.get("nodes", [])]
        edges = [SubgraphEdge(**e) for e in raw.get("edges", [])]

        # 中心节点 = 查询的 equipment_id
        center_label = GraphSchema.LABEL_EQUIPMENT
        logger.info(
            "Extracted equipment subgraph: id=%s depth=%d nodes=%d edges=%d truncated=%s",
            equipment_id, depth, len(nodes), len(edges), raw.get("truncated"),
        )
        return SubgraphResult(
            nodes=nodes,
            edges=edges,
            truncated=bool(raw.get("truncated")),
            center_id=equipment_id,
            center_label=center_label,
        )

    def extract_pattern_subgraph(
        self,
        pattern_id: str,
        depth: int = 1,
        max_nodes: Optional[int] = None,
    ) -> SubgraphResult:
        """抽取故障模式为中心的子图（含所需备件、相似模式等）"""
        max_nodes = max_nodes if max_nodes is not None else self.config.max_subgraph_nodes
        pattern = self.repo.get_fault_pattern(pattern_id)
        if not pattern:
            return SubgraphResult(
                nodes=[], edges=[], truncated=False,
                center_id=pattern_id, center_label=GraphSchema.LABEL_PATTERN,
            )

        # 中心节点
        nodes: List[SubgraphNode] = [
            SubgraphNode(
                id=pattern_id,
                labels=[GraphSchema.LABEL_PATTERN],
                properties=pattern,
            )
        ]
        edges: List[SubgraphEdge] = []

        # 1 跳：备件 / 相似模式
        for part in self.repo.get_parts_for_pattern(pattern_id):
            pid = part.get("part_id")
            if not pid:
                continue
            nodes.append(SubgraphNode(
                id=pid, labels=[GraphSchema.LABEL_PART], properties=part,
            ))
            edges.append(SubgraphEdge(
                source=pattern_id, target=pid,
                type=GraphSchema.REL_NEEDS_PART,
            ))

        if depth >= 2:
            for similar in self.repo.get_similar_patterns(pattern_id, top_k=5):
                sid = similar.get("pattern_id")
                if not sid:
                    continue
                nodes.append(SubgraphNode(
                    id=sid, labels=[GraphSchema.LABEL_PATTERN], properties=similar,
                ))
                edges.append(SubgraphEdge(
                    source=pattern_id, target=sid,
                    type=GraphSchema.REL_SIMILAR_TO,
                ))

        truncated = len(nodes) > max_nodes
        if truncated:
            nodes = nodes[:max_nodes]

        return SubgraphResult(
            nodes=nodes, edges=edges,
            truncated=truncated,
            center_id=pattern_id,
            center_label=GraphSchema.LABEL_PATTERN,
        )


__all__ = ["SubgraphExtractor", "SubgraphResult", "SubgraphNode", "SubgraphEdge"]
