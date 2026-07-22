"""get_equipment_subgraph - 设备知识子图工具

直连 Neo4j 抽取设备关联的知识子图。
从 mfgbrain/subgraph.py 迁移核心逻辑。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from .base import BaseTool, ToolContext, success_response, error_response

logger = logging.getLogger(__name__)

_VALID_FORMATS = ("json", "cytoscape", "vis", "d3")

_LABEL_VISUALS = {
    "Equipment": {"color": "#4A90E2", "shape": "ellipse"},
    "AlarmCode": {"color": "#F5A623", "shape": "triangle"},
    "FaultPattern": {"color": "#D0021B", "shape": "diamond"},
    "SparePart": {"color": "#7ED321", "shape": "hexagon"},
    "WorkOrder": {"color": "#9013FE", "shape": "rectangle"},
}
_DEFAULT_VISUAL = {"color": "#9B9B9B", "shape": "dot"}


class GetEquipmentSubgraphTool(BaseTool):
    TOOL_NAME = "get_equipment_subgraph"
    CACHE_TTL_ATTR = "cache_ttl_subgraph"

    async def _execute(
        self,
        equipment_id: str,
        depth: int = 2,
        max_nodes: int = 200,
        format: str = "json",
        **kwargs: Any,
    ) -> Dict[str, Any]:
        db = self.ctx.neo4j

        if not equipment_id:
            return error_response("equipment_id 不能为空", self.TOOL_NAME)
        if format not in _VALID_FORMATS:
            return error_response(f"format '{format}' 不合法，可选: {', '.join(_VALID_FORMATS)}", self.TOOL_NAME)
        if not (1 <= depth <= 5):
            return error_response("depth 必须在 1-5 之间", self.TOOL_NAME)
        if not (10 <= max_nodes <= 2000):
            return error_response("max_nodes 必须在 10-2000 之间", self.TOOL_NAME)

        try:
            # 收集节点（参数化查询，避免 Cypher 注入）
            node_records = db.query(
                f"""MATCH path = (e:Equipment {{equipment_id: $eid}})-[*1..{depth}]-(m)
                WITH collect(distinct m) AS raw_nodes, e AS root
                WITH [n IN raw_nodes] + [root] AS all_nodes
                WITH all_nodes[0..{max_nodes}] AS limited,
                     size(all_nodes) > {max_nodes} AS truncated,
                     all_nodes
                UNWIND limited AS n
                RETURN
                    coalesce(n.equipment_id, n.code, n.pattern_id, n.part_id,
                             n.workorder_id, n.line_code, toString(id(n))) AS node_id,
                    labels(n) AS labels,
                    properties(n) AS props,
                    truncated""",
                {"eid": equipment_id},
            )

            if not node_records:
                return success_response({
                    "equipment_id": equipment_id,
                    "nodes": [],
                    "edges": [],
                    "truncated": False,
                }, self.TOOL_NAME)

            truncated = bool(node_records[0].get("truncated"))
            nodes = [
                {"id": r["node_id"], "labels": list(r["labels"] or []),
                 "properties": dict(r["props"] or {})}
                for r in node_records
            ]
            node_ids = [n["id"] for n in nodes]

            # 收集边
            edge_records = db.query(
                """MATCH (a)-[r]->(b)
                WHERE coalesce(a.equipment_id, a.code, a.pattern_id, a.part_id,
                               a.workorder_id, a.line_code, toString(id(a))) IN $ids
                  AND coalesce(b.equipment_id, b.code, b.pattern_id, b.part_id,
                               b.workorder_id, b.line_code, toString(id(b))) IN $ids
                RETURN
                    coalesce(a.equipment_id, a.code, a.pattern_id, a.part_id,
                             a.workorder_id, a.line_code, toString(id(a))) AS source,
                    coalesce(b.equipment_id, b.code, b.pattern_id, b.part_id,
                             b.workorder_id, b.line_code, toString(id(b))) AS target,
                    type(r) AS rel_type,
                    properties(r) AS props""",
                {"ids": node_ids},
            )
            edges = [
                {"source": r["source"], "target": r["target"],
                 "type": r["rel_type"], "properties": dict(r["props"] or {})}
                for r in edge_records
            ]

            # 格式转换
            subgraph_data = {"nodes": nodes, "edges": edges, "truncated": truncated}
            if format == "cytoscape":
                subgraph_data = self._to_cytoscape(nodes, edges, truncated)
            elif format == "vis":
                subgraph_data = self._to_vis(nodes, edges, truncated)
            elif format == "d3":
                subgraph_data = self._to_d3(nodes, edges, truncated)

            return success_response({
                "equipment_id": equipment_id,
                "depth": depth,
                "format": format,
                "subgraph": subgraph_data,
            }, self.TOOL_NAME)
        except Exception as exc:
            self.logger.error("get_equipment_subgraph failed: %s", exc)
            return error_response(
                f"知识子图查询失败: {exc}", self.TOOL_NAME,
                hint="请检查 Neo4j 服务是否正常运行，或尝试减小 depth/max_nodes 参数",
            )

    @staticmethod
    def _to_cytoscape(nodes, edges, truncated):
        elements = []
        for n in nodes:
            visual = _LABEL_VISUALS.get(n["labels"][0] if n["labels"] else "", _DEFAULT_VISUAL)
            elements.append({
                "group": "nodes",
                "data": {"id": n["id"], "label": n["properties"].get("name") or n["id"], "labels": n["labels"]},
                "style": {"background-color": visual["color"], "shape": visual["shape"]},
            })
        for i, e in enumerate(edges):
            elements.append({"group": "edges", "data": {"id": f"e{i}", "source": e["source"], "target": e["target"], "label": e["type"]}})
        return {"elements": elements, "truncated": truncated}

    @staticmethod
    def _to_vis(nodes, edges, truncated):
        vis_nodes = []
        for n in nodes:
            visual = _LABEL_VISUALS.get(n["labels"][0] if n["labels"] else "", _DEFAULT_VISUAL)
            vis_nodes.append({"id": n["id"], "label": n["properties"].get("name") or n["id"], "group": n["labels"][0] if n["labels"] else "", "color": visual["color"], "shape": visual["shape"]})
        vis_edges = [{"from": e["source"], "to": e["target"], "label": e["type"], "arrows": "to"} for e in edges]
        return {"nodes": vis_nodes, "edges": vis_edges, "truncated": truncated}

    @staticmethod
    def _to_d3(nodes, edges, truncated):
        return {
            "nodes": [{"id": n["id"], "group": n["labels"][0] if n["labels"] else "", "label": n["properties"].get("name") or n["id"]} for n in nodes],
            "links": [{"source": e["source"], "target": e["target"], "type": e["type"]} for e in edges],
            "truncated": truncated,
        }
