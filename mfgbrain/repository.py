"""MfgBrain 图谱仓库层

封装常用 Cypher 查询，作为算法层 (PatternMatcher / SubgraphExtractor / FeedbackLoop)
与底层客户端之间的中间层。

设计原则：
- 每个方法只做一次 Cypher 调用，避免过度封装
- 统一返回 Dict（便于序列化），上层按需转 Pydantic 模型
- 所有 Cypher 使用参数化查询，避免字符串拼接注入
- 节点/关系键值集中在 ``_NODE_KEY_FIELDS`` 中，避免拼写错误
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from .client import Neo4jClient
from .schema import GraphSchema

logger = logging.getLogger(__name__)


# 节点标签 -> 唯一键字段（与 EntityImporter 保持一致）
_NODE_KEY_FIELDS: Dict[str, str] = {
    GraphSchema.LABEL_EQUIPMENT: "equipment_id",
    GraphSchema.LABEL_ALARM: "code",
    GraphSchema.LABEL_PATTERN: "pattern_id",
    GraphSchema.LABEL_PART: "part_id",
    GraphSchema.LABEL_WORKORDER: "workorder_id",
    GraphSchema.LABEL_WORKSHOP: "code",
    GraphSchema.LABEL_LINE: "line_code",
}


def _coerce_value(v: Any) -> Any:
    """将 date/datetime 转 ISO 字符串（Neo4j 返回时的反序列化）"""
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    return v


def _record_to_dict(record: Any) -> Dict[str, Any]:
    """将 neo4j Record 转普通 dict（递归处理嵌套）"""
    out: Dict[str, Any] = {}
    for k in record.keys():
        v = record[k]
        if hasattr(v, "items"):  # Node / Relationship
            out[k] = dict(v)
        elif isinstance(v, list):
            out[k] = [_coerce_value(x) if not hasattr(x, "items") else dict(x) for x in v]
        else:
            out[k] = _coerce_value(v)
    return out


class GraphRepository:
    """MfgBrain 图谱仓库

    用法::

        repo = GraphRepository(client)
        eq = repo.get_equipment("A-03-001")
        patterns = repo.find_patterns_by_symptom("温度过高", top_k=5)
    """

    def __init__(self, client: Neo4jClient):
        self.client = client

    # =======================================================================
    # Equipment
    # =======================================================================

    def get_equipment(self, equipment_id: str) -> Optional[Dict[str, Any]]:
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_EQUIPMENT} {{equipment_id: $eid}})
        RETURN n
        """
        records = self.client.execute_query(cypher, {"eid": equipment_id})
        if not records:
            return None
        return dict(records[0]["n"])

    def list_equipments(
        self,
        status: Optional[str] = None,
        line_code: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        conditions = []
        params: Dict[str, Any] = {"limit": limit}
        if status:
            conditions.append("n.status = $status")
            params["status"] = status
        if line_code:
            conditions.append("n.line_code = $line_code")
            params["line_code"] = line_code
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_EQUIPMENT})
        {where}
        RETURN n
        ORDER BY n.equipment_id
        LIMIT $limit
        """
        records = self.client.execute_query(cypher, params)
        return [dict(r["n"]) for r in records]

    def update_equipment_health(self, equipment_id: str, health_score: float) -> bool:
        if not 0.0 <= health_score <= 100.0:
            raise ValueError(f"health_score must be in [0, 100], got {health_score}")
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_EQUIPMENT} {{equipment_id: $eid}})
        SET n.health_score = $score, n.updated_at = datetime()
        RETURN n
        """
        records = self.client.execute_write(cypher, {"eid": equipment_id, "score": health_score})
        return bool(records)

    def update_equipment_status(self, equipment_id: str, status: str) -> bool:
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_EQUIPMENT} {{equipment_id: $eid}})
        SET n.status = $status, n.updated_at = datetime()
        RETURN n
        """
        records = self.client.execute_write(
            cypher, {"eid": equipment_id, "status": status}
        )
        return bool(records)

    # =======================================================================
    # AlarmCode
    # =======================================================================

    def get_alarm(self, code: str) -> Optional[Dict[str, Any]]:
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_ALARM} {{code: $code}})
        RETURN n
        """
        records = self.client.execute_query(cypher, {"code": code})
        if not records:
            return None
        return dict(records[0]["n"])

    def list_alarms_by_equipment(self, equipment_id: str) -> List[Dict[str, Any]]:
        cypher = f"""
        MATCH (e:{GraphSchema.LABEL_EQUIPMENT} {{equipment_id: $eid}})
              -[:{GraphSchema.REL_HAS_ALARM}]->(a:{GraphSchema.LABEL_ALARM})
        RETURN a
        ORDER BY a.code
        """
        records = self.client.execute_query(cypher, {"eid": equipment_id})
        return [dict(r["a"]) for r in records]

    # =======================================================================
    # FaultPattern
    # =======================================================================

    def get_fault_pattern(self, pattern_id: str) -> Optional[Dict[str, Any]]:
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_PATTERN} {{pattern_id: $pid}})
        RETURN n
        """
        records = self.client.execute_query(cypher, {"pid": pattern_id})
        if not records:
            return None
        return dict(records[0]["n"])

    def list_fault_patterns(
        self,
        min_confidence: float = 0.0,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_PATTERN})
        WHERE coalesce(n.confidence, 0.0) >= $min_conf
        RETURN n
        ORDER BY n.confidence DESC, n.frequency_30d DESC
        LIMIT $limit
        """
        records = self.client.execute_query(
            cypher, {"min_conf": min_confidence, "limit": limit}
        )
        return [dict(r["n"]) for r in records]

    def find_patterns_by_symptom(
        self,
        symptom: str,
        top_k: int = 5,
        min_confidence: float = 0.0,
    ) -> List[Dict[str, Any]]:
        """根据症状关键词模糊匹配（APOC Levenshtein 相似度）

        优先使用 APOC apoc.text.levenshteinSimilarity 进行模糊召回，
        APOC 不可用时回退到 CONTAINS 精确子串匹配。
        """
        # 先尝试 APOC 模糊匹配
        try:
            cypher = f"""
            MATCH (n:{GraphSchema.LABEL_PATTERN})
            WHERE coalesce(n.confidence, 0.0) >= $min_conf
            WITH n, [s IN coalesce(n.symptoms, []) WHERE
                apoc.text.levenshteinSimilarity(toLower($symptom), toLower(s)) > 0.4
            ] AS matched_symptoms
            WHERE size(matched_symptoms) > 0
            RETURN n, size(matched_symptoms) AS hits,
                   reduce(acc = 0.0, s IN matched_symptoms |
                       acc + apoc.text.levenshteinSimilarity(toLower($symptom), toLower(s))
                   ) / size(matched_symptoms) AS avg_similarity
            ORDER BY avg_similarity DESC, n.confidence DESC
            LIMIT $top_k
            """
            records = self.client.execute_query(cypher, {
                "symptom": symptom,
                "min_conf": min_confidence,
                "top_k": top_k,
            })
            return [dict(r["n"]) for r in records]
        except Exception as e:
            # APOC 不可用 → 回退到 CONTAINS
            logger.warning("APOC not available, falling back to CONTAINS: %s", e)
            return self._find_patterns_by_symptom_contains(symptom, top_k, min_confidence)

    def _find_patterns_by_symptom_contains(
        self,
        symptom: str,
        top_k: int = 5,
        min_confidence: float = 0.0,
    ) -> List[Dict[str, Any]]:
        """CONTAINS 回退实现（APOC 不可用时使用）"""
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_PATTERN})
        WHERE any(s IN coalesce(n.symptoms, []) WHERE toLower(s) CONTAINS toLower($symptom))
          AND coalesce(n.confidence, 0.0) >= $min_conf
        RETURN n,
               size([s IN coalesce(n.symptoms, []) WHERE toLower(s) CONTAINS toLower($symptom)]) AS hits
        ORDER BY hits DESC, n.confidence DESC
        LIMIT $top_k
        """
        records = self.client.execute_query(cypher, {
            "symptom": symptom,
            "min_conf": min_confidence,
            "top_k": top_k,
        })
        return [dict(r["n"]) for r in records]

    def find_patterns_by_alarms(
        self,
        alarm_codes: List[str],
        top_k: int = 5,
    ) -> List[Dict[str, Any]]:
        """根据报警码集合匹配: 包含越多的报警码的模式越相关"""
        if not alarm_codes:
            return []
        cypher = f"""
        MATCH (e:{GraphSchema.LABEL_EQUIPMENT})
              -[:{GraphSchema.REL_HAS_ALARM}]->(a:{GraphSchema.LABEL_ALARM})
              <-[:{GraphSchema.REL_MATCHES_PATTERN}]-(p:{GraphSchema.LABEL_PATTERN})
        WHERE a.code IN $codes
        WITH p, count(DISTINCT a) AS matched_alarms
        RETURN p, matched_alarms
        ORDER BY matched_alarms DESC, p.confidence DESC
        LIMIT $top_k
        """
        records = self.client.execute_query(
            cypher, {"codes": alarm_codes, "top_k": top_k}
        )
        return [dict(r["p"]) for r in records]

    def update_pattern_confidence(self, pattern_id: str, confidence: float) -> bool:
        if not 0.0 <= confidence <= 1.0:
            raise ValueError(f"confidence must be in [0, 1], got {confidence}")
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_PATTERN} {{pattern_id: $pid}})
        SET n.confidence = $conf, n.updated_at = datetime()
        RETURN n
        """
        records = self.client.execute_write(
            cypher, {"pid": pattern_id, "conf": confidence}
        )
        return bool(records)

    def increment_pattern_frequency(self, pattern_id: str, delta: int = 1) -> bool:
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_PATTERN} {{pattern_id: $pid}})
        SET n.frequency_30d = coalesce(n.frequency_30d, 0) + $delta,
            n.last_occurrence = date(),
            n.updated_at = datetime()
        RETURN n
        """
        records = self.client.execute_write(
            cypher, {"pid": pattern_id, "delta": delta}
        )
        return bool(records)

    # =======================================================================
    # SparePart
    # =======================================================================

    def get_spare_part(self, part_id: str) -> Optional[Dict[str, Any]]:
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_PART} {{part_id: $pid}})
        RETURN n
        """
        records = self.client.execute_query(cypher, {"pid": part_id})
        if not records:
            return None
        return dict(records[0]["n"])

    def list_low_stock_parts(self) -> List[Dict[str, Any]]:
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_PART})
        WHERE n.stock_quantity < n.safety_stock
        RETURN n
        ORDER BY (n.safety_stock - n.stock_quantity) DESC
        """
        records = self.client.execute_query(cypher)
        return [dict(r["n"]) for r in records]

    def get_parts_for_pattern(self, pattern_id: str) -> List[Dict[str, Any]]:
        """获取故障模式所需的备件"""
        cypher = f"""
        MATCH (p:{GraphSchema.LABEL_PATTERN} {{pattern_id: $pid}})
              -[:{GraphSchema.REL_NEEDS_PART}]->(part:{GraphSchema.LABEL_PART})
        RETURN part
        ORDER BY part.part_id
        """
        records = self.client.execute_query(cypher, {"pid": pattern_id})
        return [dict(r["part"]) for r in records]

    # =======================================================================
    # WorkOrder
    # =======================================================================

    def get_workorder(self, workorder_id: str) -> Optional[Dict[str, Any]]:
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_WORKORDER} {{workorder_id: $wid}})
        RETURN n
        """
        records = self.client.execute_query(cypher, {"wid": workorder_id})
        if not records:
            return None
        return dict(records[0]["n"])

    def list_workorders_by_equipment(
        self,
        equipment_id: str,
        status: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        params: Dict[str, Any] = {"eid": equipment_id, "limit": limit}
        where = ""
        if status:
            where = "AND n.status = $status"
            params["status"] = status
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_WORKORDER} {{equipment_id: $eid}})
        WHERE true {where}
        RETURN n
        ORDER BY n.planned_start DESC, n.workorder_id
        LIMIT $limit
        """
        records = self.client.execute_query(cypher, params)
        return [dict(r["n"]) for r in records]

    def create_workorder(
        self,
        workorder: Dict[str, Any],
        alarm_code: Optional[str] = None,
        pattern_id: Optional[str] = None,
    ) -> str:
        """创建工单并关联设备、报警、故障模式 (upsert)"""
        props = {k: v for k, v in workorder.items() if v is not None}
        cypher = f"""
        MERGE (w:{GraphSchema.LABEL_WORKORDER} {{workorder_id: $wid}})
        ON CREATE SET w += $props, w.created_at = datetime()
        ON MATCH SET w += $props
        WITH w
        MATCH (e:{GraphSchema.LABEL_EQUIPMENT} {{equipment_id: $eid}})
        MERGE (e)-[r:{GraphSchema.REL_HAS_WORKORDER}]->(w)
        ON CREATE SET r += $rel_props, r.created_at = datetime()
        """
        rel_props = props.pop("relationship_properties", {})
        params: Dict[str, Any] = {
            "wid": props["workorder_id"],
            "eid": props["equipment_id"],
            "props": props,
            "rel_props": rel_props,
        }

        if alarm_code:
            cypher += f"""
        WITH w
        MATCH (a:{GraphSchema.LABEL_ALARM} {{code: $alarm_code}})
        MERGE (w)-[r_alarm:{GraphSchema.REL_TRIGGERED_BY}]->(a)
        ON CREATE SET r_alarm.created_at = datetime()
        """
            params["alarm_code"] = alarm_code

        if pattern_id:
            cypher += f"""
        WITH w
        MATCH (p:{GraphSchema.LABEL_PATTERN} {{pattern_id: $pattern_id}})
        MERGE (w)-[r_pattern:{GraphSchema.REL_ADDRESSES}]->(p)
        ON CREATE SET r_pattern.created_at = datetime()
        """
            params["pattern_id"] = pattern_id

        cypher += " RETURN w.workorder_id AS workorder_id"

        records = self.client.execute_write(cypher, params)
        return records[0]["workorder_id"] if records else props["workorder_id"]

    def create_maintenance_record(self, record: Dict[str, Any]) -> str:
        """创建维修记录节点并关联设备、工单、故障模式、备件 (upsert)"""
        props = {k: v for k, v in record.items() if v is not None}
        record_id = props["record_id"]
        equipment_id = props.get("equipment_id")
        workorder_id = props.get("workorder_id")
        fault_pattern_id = props.get("fault_pattern_id")
        parts_used = props.get("parts_used") or []

        cypher = f"""
        MERGE (m:{GraphSchema.LABEL_MAINTENANCE_RECORD} {{record_id: $rid}})
        ON CREATE SET m += $props, m.created_at = datetime()
        ON MATCH SET m += $props
        WITH m
        MATCH (e:{GraphSchema.LABEL_EQUIPMENT} {{equipment_id: $eid}})
        MERGE (e)-[r1:{GraphSchema.REL_HAS_MAINTENANCE}]->(m)
        ON CREATE SET r1.created_at = datetime()
        """
        params: Dict[str, Any] = {
            "rid": record_id,
            "eid": equipment_id,
            "props": props,
        }

        if workorder_id:
            cypher += f"""
        WITH m
        MATCH (w:{GraphSchema.LABEL_WORKORDER} {{workorder_id: $wid}})
        MERGE (m)-[r2:{GraphSchema.REL_RECORDED_FOR}]->(w)
        ON CREATE SET r2.created_at = datetime()
        """
            params["wid"] = workorder_id

        if fault_pattern_id:
            cypher += f"""
        WITH m
        MATCH (p:{GraphSchema.LABEL_PATTERN} {{pattern_id: $pid}})
        MERGE (m)-[r3:{GraphSchema.REL_RESOLVED_BY}]->(p)
        ON CREATE SET r3.created_at = datetime()
        """
            params["pid"] = fault_pattern_id

        for idx, part_id in enumerate(parts_used):
            cypher += f"""
        WITH m
        MATCH (part{idx}:{GraphSchema.LABEL_PART} {{part_id: $part_id_{idx}}})
        MERGE (m)-[r_part{idx}:{GraphSchema.REL_USES_PART}]->(part{idx})
        ON CREATE SET r_part{idx}.created_at = datetime()
        """
            params[f"part_id_{idx}"] = part_id

        cypher += " RETURN m.record_id AS record_id"

        records = self.client.execute_write(cypher, params)
        return records[0]["record_id"] if records else record_id

    # =======================================================================
    # Subgraph / Pattern Chain
    # =======================================================================

    def get_equipment_alarm_chain(self, equipment_id: str) -> List[Dict[str, Any]]:
        """设备 -> 报警 -> 故障模式 链路"""
        cypher = f"""
        MATCH (e:{GraphSchema.LABEL_EQUIPMENT} {{equipment_id: $eid}})
              -[:{GraphSchema.REL_HAS_ALARM}]-(a:{GraphSchema.LABEL_ALARM})
              -[:{GraphSchema.REL_MATCHES_PATTERN}]-(p:{GraphSchema.LABEL_PATTERN})
        RETURN a.code AS alarm_code,
               a.name AS alarm_name,
               p.pattern_id AS pattern_id,
               p.name AS pattern_name,
               p.confidence AS confidence
        ORDER BY p.confidence DESC
        """
        records = self.client.execute_query(cypher, {"eid": equipment_id})
        return [_record_to_dict(r) for r in records]

    def get_similar_patterns(self, pattern_id: str, top_k: int = 3) -> List[Dict[str, Any]]:
        """通过 SIMILAR_TO 关系找相似故障模式"""
        cypher = f"""
        MATCH (p:{GraphSchema.LABEL_PATTERN} {{pattern_id: $pid}})
              -[r:{GraphSchema.REL_SIMILAR_TO}]->(other:{GraphSchema.LABEL_PATTERN})
        RETURN other, r.weight AS weight
        ORDER BY r.weight DESC
        LIMIT $top_k
        """
        records = self.client.execute_query(cypher, {"pid": pattern_id, "top_k": top_k})
        return [dict(r["other"]) for r in records]

    def get_solutions_for_pattern(self, pattern_id: str) -> List[str]:
        cypher = f"""
        MATCH (p:{GraphSchema.LABEL_PATTERN} {{pattern_id: $pid}})
        RETURN coalesce(p.solutions, []) AS solutions
        """
        records = self.client.execute_query(cypher, {"pid": pattern_id})
        if not records:
            return []
        return list(records[0].get("solutions") or [])

    # -----------------------------------------------------------------------
    # 批量查询接口（用于消除 N+1）
    # -----------------------------------------------------------------------

    def batch_get_patterns(
        self, pattern_ids: List[str]
    ) -> Dict[str, Dict[str, Any]]:
        """一次性批量读取多个 FaultPattern"""
        if not pattern_ids:
            return {}
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_PATTERN})
        WHERE n.pattern_id IN $pids
        RETURN n
        """
        records = self.client.execute_query(cypher, {"pids": pattern_ids})
        return {
            r["n"]["pattern_id"]: dict(r["n"])
            for r in records
            if "pattern_id" in r.get("n", {})
        }

    def batch_get_alarms(
        self, codes: List[str]
    ) -> Dict[str, Dict[str, Any]]:
        """一次性批量读取多个 AlarmCode"""
        if not codes:
            return {}
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_ALARM})
        WHERE n.code IN $codes
        RETURN n
        """
        records = self.client.execute_query(cypher, {"codes": codes})
        return {
            r["n"]["code"]: dict(r["n"])
            for r in records
            if "code" in r.get("n", {})
        }

    def batch_get_solutions(
        self, pattern_ids: List[str]
    ) -> Dict[str, List[str]]:
        """一次性批量读取多个故障模式的解决方案"""
        if not pattern_ids:
            return {}
        cypher = f"""
        MATCH (p:{GraphSchema.LABEL_PATTERN})
        WHERE p.pattern_id IN $pids
        RETURN p.pattern_id AS pid, coalesce(p.solutions, []) AS solutions
        """
        records = self.client.execute_query(cypher, {"pids": pattern_ids})
        return {
            r["pid"]: list(r.get("solutions") or [])
            for r in records
            if r.get("pid")
        }

    def batch_get_parts(
        self, pattern_ids: List[str]
    ) -> Dict[str, List[Dict[str, Any]]]:
        """一次性批量读取多个故障模式所需的备件"""
        if not pattern_ids:
            return {}
        cypher = f"""
        MATCH (p:{GraphSchema.LABEL_PATTERN})-[:{GraphSchema.REL_NEEDS_PART}]->(part:{GraphSchema.LABEL_PART})
        WHERE p.pattern_id IN $pids
        RETURN p.pattern_id AS pid, collect(part) AS parts
        """
        records = self.client.execute_query(cypher, {"pids": pattern_ids})
        return {
            r["pid"]: [dict(p) for p in r.get("parts", [])]
            for r in records
            if r.get("pid")
        }

    # =======================================================================
    # Subgraph Extraction (核心，供 SubgraphExtractor 使用)
    # =======================================================================

    def get_equipment_subgraph_raw(
        self,
        equipment_id: str,
        depth: int = 2,
        max_nodes: int = 500,
    ) -> Dict[str, Any]:
        """提取设备为中心的 N 跳子图（原始节点/边）

        返回格式::
            {
                "nodes": [{"id": str, "labels": List[str], "properties": dict}, ...],
                "edges": [{"source": str, "target": str, "type": str, "properties": dict}, ...],
                "truncated": bool
            }

        节点 ID 规则：
        - Equipment/WorkOrder -> 唯一键字段
        - 其他 -> "<label>:<key_field>:<value>" 合成
        """
        if depth < 1:
            depth = 1
        if max_nodes < 1:
            max_nodes = 1

        # 第一步：收集节点（限制 max_nodes，超出标记 truncated）
        cypher_nodes = f"""
        MATCH path = (e:{GraphSchema.LABEL_EQUIPMENT} {{equipment_id: $eid}})
              -[*1..{int(depth)}]-(m)
        WITH collect(distinct m) AS raw_nodes, e AS root
        WITH [n IN raw_nodes] + [root] AS all_nodes
        WITH all_nodes[0..{int(max_nodes)}] AS limited,
             size(all_nodes) > {int(max_nodes)} AS truncated,
             all_nodes
        UNWIND limited AS n
        RETURN
            coalesce(n.equipment_id,
                     n.code,
                     n.pattern_id,
                     n.part_id,
                     n.workorder_id,
                     n.line_code,
                     toString(id(n))) AS node_id,
            labels(n) AS labels,
            properties(n) AS props,
            truncated
        """
        records = self.client.execute_query(cypher_nodes, {"eid": equipment_id})
        if not records:
            return {"nodes": [], "edges": [], "truncated": False}

        truncated = bool(records[0].get("truncated"))
        nodes = [
            {
                "id": r["node_id"],
                "labels": list(r["labels"] or []),
                "properties": dict(r["props"] or {}),
            }
            for r in records
        ]
        node_ids = [n["id"] for n in nodes]

        # 第二步：收集这些节点之间的边
        cypher_edges = f"""
        MATCH (a)-[r]->(b)
        WHERE
            (coalesce(a.equipment_id, a.code, a.pattern_id, a.part_id,
                      a.workorder_id, a.line_code, toString(id(a)))
             IN $ids)
          AND
            (coalesce(b.equipment_id, b.code, b.pattern_id, b.part_id,
                      b.workorder_id, b.line_code, toString(id(b)))
             IN $ids)
        RETURN
            coalesce(a.equipment_id, a.code, a.pattern_id, a.part_id,
                     a.workorder_id, a.line_code, toString(id(a))) AS source,
            coalesce(b.equipment_id, b.code, b.pattern_id, b.part_id,
                     b.workorder_id, b.line_code, toString(id(b))) AS target,
            type(r) AS rel_type,
            properties(r) AS props
        """
        edge_records = self.client.execute_query(cypher_edges, {"ids": node_ids})
        edges = [
            {
                "source": r["source"],
                "target": r["target"],
                "type": r["rel_type"],
                "properties": dict(r["props"] or {}),
            }
            for r in edge_records
        ]

        return {"nodes": nodes, "edges": edges, "truncated": truncated}

    # =======================================================================
    # 统计
    # =======================================================================

    def stats(self) -> Dict[str, int]:
        """图中各标签的节点数量"""
        cypher = """
        MATCH (n)
        UNWIND labels(n) AS lbl
        RETURN lbl, count(*) AS cnt
        """
        records = self.client.execute_query(cypher)
        return {r["lbl"]: r["cnt"] for r in records}


__all__ = ["GraphRepository"]
