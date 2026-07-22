"""实体导入器

支持：
- 批量 upsert（避免大量 MERGE 死锁）
- 单元事务分批提交
- 进度回调
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Iterable, List, Optional, Type, Union

from pydantic import BaseModel

from .client import Neo4jClient
from .models import (
    AlarmCode,
    Equipment,
    FaultPattern,
    GraphNode,
    GraphRelationship,
    MaintenanceRecord,
    ProductionLine,
    RelType,
    SparePart,
    WorkOrder,
    Workshop,
)

logger = logging.getLogger(__name__)

# 实体类型 -> 节点标签
_ENTITY_TO_LABEL: Dict[str, str] = {
    "Equipment": "Equipment",
    "AlarmCode": "AlarmCode",
    "FaultPattern": "FaultPattern",
    "SparePart": "SparePart",
    "WorkOrder": "WorkOrder",
    "MaintenanceRecord": "MaintenanceRecord",
    "Workshop": "Workshop",
    "ProductionLine": "ProductionLine",
}

# 实体类型 -> 唯一键字段
_ENTITY_KEY_FIELD: Dict[str, str] = {
    "Equipment": "equipment_id",
    "AlarmCode": "code",
    "FaultPattern": "pattern_id",
    "SparePart": "part_id",
    "WorkOrder": "workorder_id",
    "MaintenanceRecord": "record_id",
    "Workshop": "code",
    "ProductionLine": "line_code",
}


ProgressCallback = Callable[[int, int, str], None]
"""进度回调: (current, total, message)"""


class ImportResult:
    """导入结果"""
    def __init__(self):
        self.nodes_created = 0
        self.nodes_updated = 0
        self.rels_created = 0
        self.failed: List[Dict[str, Any]] = []

    @property
    def total(self) -> int:
        return self.nodes_created + self.nodes_updated + self.rels_created

    def summary(self) -> str:
        return (
            f"nodes: created={self.nodes_created}, updated={self.nodes_updated}; "
            f"relationships: created={self.rels_created}; failed={len(self.failed)}"
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "nodes_created": self.nodes_created,
            "nodes_updated": self.nodes_updated,
            "rels_created": self.rels_created,
            "failed_count": len(self.failed),
            "failed_sample": self.failed[:3],
        }


class EntityImporter:
    """实体批量导入器

    用法::

        importer = EntityImporter(client)
        result = importer.import_entities(equipments)
        result = importer.import_relationships([
            {"from_label": "Equipment", "from_key": "A-03-001",
             "to_label": "AlarmCode", "to_key": "TEMP_HIGH_01",
             "rel_type": "HAS_ALARM", "properties": {...}},
        ])
    """

    def __init__(
        self,
        client: Neo4jClient,
        batch_size: int = 200,
        progress_cb: Optional[ProgressCallback] = None,
    ):
        self.client = client
        self.batch_size = batch_size
        self.progress_cb = progress_cb

    # -----------------------------------------------------------------------
    # 节点导入
    # -----------------------------------------------------------------------

    def import_entity(
        self,
        entity: Union[BaseModel, GraphNode, Dict[str, Any]],
        entity_type: Optional[str] = None,
    ) -> str:
        """导入单个实体

        Returns:
            "created" | "updated" | "skipped"
        """
        node, label, key_field, props = self._normalize_node(entity, entity_type)
        if not props:
            return "skipped"

        cypher = f"""
        MERGE (n:{label} {{ {key_field}: $key_value }})
        ON CREATE SET n += $props
        ON MATCH SET n += $props
        RETURN
            CASE WHEN n.{key_field} = $key_value AND exists((n)) THEN 'created' ELSE 'updated' END AS action
        """
        # 上面 CASE 永远会返回 'created'，改为通过 created_at 判断
        cypher = f"""
        MERGE (n:{label} {{ {key_field}: $key_value }})
        ON CREATE SET n += $props, n.created_at = coalesce(n.created_at, datetime())
        ON MATCH SET n += $props
        WITH n, n.created_at = datetime() AS just_created
        RETURN CASE WHEN just_created THEN 'created' ELSE 'updated' END AS action
        """
        records = self.client.execute_write(cypher, {
            "key_value": props[key_field],
            "props": props,
        })
        if records:
            return records[0].get("action", "updated")
        return "skipped"

    def import_entities(
        self,
        entities: Iterable[Union[BaseModel, GraphNode, Dict[str, Any]]],
        entity_type: Optional[str] = None,
    ) -> ImportResult:
        """批量导入实体"""
        result = ImportResult()
        entities = list(entities)
        total = len(entities)
        for i, ent in enumerate(entities, 1):
            try:
                action = self.import_entity(ent, entity_type)
                if action == "created":
                    result.nodes_created += 1
                elif action == "updated":
                    result.nodes_updated += 1
            except Exception as e:
                result.failed.append({"entity": str(ent)[:200], "error": str(e)})
            if self.progress_cb and i % 50 == 0:
                self.progress_cb(i, total, f"import {entity_type or 'entity'}")
        logger.info("Imported %d %s: %s", total, entity_type or "entities", result.summary())
        return result

    def import_entities_batched(
        self,
        entities: List[Union[BaseModel, Dict[str, Any]]],
        entity_type: str,
    ) -> ImportResult:
        """使用 UNWIND 的高效批量导入

        当 entity 数量 >= batch_size 时建议使用此方法。
        """
        if entity_type not in _ENTITY_TO_LABEL:
            raise ValueError(f"Unknown entity_type: {entity_type}")
        label = _ENTITY_TO_LABEL[entity_type]
        key_field = _ENTITY_KEY_FIELD[entity_type]

        result = ImportResult()
        total = len(entities)
        for batch_start in range(0, total, self.batch_size):
            batch = entities[batch_start:batch_start + self.batch_size]
            rows: List[Dict[str, Any]] = []
            for ent in batch:
                _, _, _, props = self._normalize_node(ent, entity_type)
                if props:
                    rows.append(props)
            if not rows:
                continue

            cypher = f"""
            UNWIND $rows AS row
            MERGE (n:{label} {{ {key_field}: row.{key_field} }})
            ON CREATE SET n += row, n.created_at = coalesce(n.created_at, datetime())
            ON MATCH SET n += row
            WITH n, n.created_at = datetime() AS just_created
            WITH count(n) AS total,
                 sum(CASE WHEN just_created THEN 1 ELSE 0 END) AS created_count
            RETURN total, created_count
            """
            try:
                records = self.client.execute_write(cypher, {"rows": rows})
                if records:
                    r = records[0]
                    result.nodes_created += r.get("created_count", 0) or 0
                    result.nodes_updated += (r.get("total", 0) or 0) - (r.get("created_count", 0) or 0)
            except Exception as e:
                result.failed.append({
                    "batch": batch_start,
                    "error": str(e)[:200],
                    "sample": str(batch[0])[:100] if batch else None,
                })

            if self.progress_cb:
                self.progress_cb(
                    min(batch_start + len(batch), total),
                    total,
                    f"batched {entity_type}",
                )

        logger.info("Batched imported %d %s: %s", total, entity_type, result.summary())
        return result

    # -----------------------------------------------------------------------
    # 关系导入
    # -----------------------------------------------------------------------

    def import_relationship(
        self,
        from_label: str,
        from_key_value: Any,
        to_label: str,
        to_key_value: Any,
        rel_type: str,
        from_key_field: Optional[str] = None,
        to_key_field: Optional[str] = None,
        properties: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """导入单条关系"""
        from_kf = from_key_field or _ENTITY_KEY_FIELD.get(from_label)
        to_kf = to_key_field or _ENTITY_KEY_FIELD.get(to_label)
        if not from_kf or not to_kf:
            raise ValueError(
                f"Unknown entity: from={from_label}, to={to_label}. "
                f"Please specify key fields explicitly."
            )

        props = properties or {}
        cypher = f"""
        MATCH (a:{from_label} {{ {from_kf}: $from_val }})
        MATCH (b:{to_label} {{ {to_kf}: $to_val }})
        MERGE (a)-[r:{rel_type}]->(b)
        ON CREATE SET r += $props, r.created_at = datetime()
        ON MATCH SET r += $props
        RETURN r
        """
        records = self.client.execute_write(cypher, {
            "from_val": from_key_value,
            "to_val": to_key_value,
            "props": props,
        })
        return bool(records)

    def import_relationships(
        self,
        relationships: List[GraphRelationship],
        spec: Optional[Dict[str, str]] = None,
    ) -> ImportResult:
        """批量导入关系

        GraphRelationship 的 properties 需包含 from_* / to_* 引用，spec 决定如何匹配。

        spec 格式: ``{"from": "Equipment.equipment_id", "to": "AlarmCode.code"}``
        """
        result = ImportResult()
        for rel in relationships:
            try:
                props = rel.properties
                if spec is None:
                    raise ValueError(
                        "spec is required to determine from/to key fields"
                    )
                # 解析 spec
                from_part, from_kf = spec["from"].split(".")
                to_part, to_kf = spec["to"].split(".")
                self.import_relationship(
                    from_label=from_part,
                    from_key_value=props.pop(f"from_{from_kf}", props.get("from_value")),
                    to_label=to_part,
                    to_key_value=props.pop(f"to_{to_kf}", props.get("to_value")),
                    rel_type=rel.type,
                    from_key_field=from_kf,
                    to_key_field=to_kf,
                    properties=props,
                )
                result.rels_created += 1
            except Exception as e:
                result.failed.append({"rel": str(rel), "error": str(e)})
        return result

    def import_relationships_batched(
        self,
        rels: List[Dict[str, Any]],
    ) -> ImportResult:
        """批量关系导入

        每条 rel 字典格式::

            {
                "from_label": "Equipment",
                "from_key": "A-03-001",
                "from_field": "equipment_id",
                "to_label": "AlarmCode",
                "to_key": "TEMP_HIGH_01",
                "to_field": "code",
                "rel_type": "HAS_ALARM",
                "properties": {"frequency_30d": 3},
            }
        """
        result = ImportResult()
        total = len(rels)
        for batch_start in range(0, total, self.batch_size):
            batch = rels[batch_start:batch_start + self.batch_size]
            # 按 rel_type 分桶（同 type 用同一 UNWIND）
            by_type: Dict[str, List[Dict[str, Any]]] = {}
            for r in batch:
                by_type.setdefault(r["rel_type"], []).append(r)

            for rel_type, items in by_type.items():
                # 取首个 item 的字段
                first = items[0]
                from_label = first["from_label"]
                to_label = first["to_label"]
                from_field = first["from_field"]
                to_field = first["to_field"]
                cypher = f"""
                UNWIND $rows AS row
                MATCH (a:{from_label} {{ {from_field}: row.from_key }})
                MATCH (b:{to_label} {{ {to_field}: row.to_key }})
                MERGE (a)-[r:{rel_type}]->(b)
                ON CREATE SET r += coalesce(row.properties, {{}}), r.created_at = datetime()
                ON MATCH SET r += coalesce(row.properties, {{}})
                RETURN count(r) AS cnt
                """
                rows = [
                    {
                        "from_key": it["from_key"],
                        "to_key": it["to_key"],
                        "properties": it.get("properties") or {},
                    }
                    for it in items
                ]
                try:
                    records = self.client.execute_write(cypher, {"rows": rows})
                    if records:
                        result.rels_created += records[0].get("cnt", 0) or 0
                except Exception as e:
                    result.failed.append({
                        "rel_type": rel_type,
                        "batch": batch_start,
                        "error": str(e)[:200],
                    })
            if self.progress_cb:
                self.progress_cb(
                    min(batch_start + len(batch), total),
                    total,
                    "batched rels",
                )
        return result

    # -----------------------------------------------------------------------
    # 辅助
    # -----------------------------------------------------------------------

    def _normalize_node(
        self,
        entity: Union[BaseModel, GraphNode, Dict[str, Any]],
        entity_type: Optional[str] = None,
    ):
        """归一化为 (label, key_field, props)"""
        if isinstance(entity, BaseModel):
            et = entity_type or entity.__class__.__name__
            if et not in _ENTITY_TO_LABEL:
                raise ValueError(f"Unknown model: {et}")
            label = _ENTITY_TO_LABEL[et]
            key_field = _ENTITY_KEY_FIELD[et]
            # 调用模型的 to_cypher_props
            props = entity.to_cypher_props()
        elif isinstance(entity, GraphNode):
            if not entity.labels:
                raise ValueError("GraphNode must have labels")
            label = entity.labels[0]
            key_field = _ENTITY_KEY_FIELD.get(label, "id")
            props = dict(entity.properties)
        elif isinstance(entity, dict):
            et = entity_type or entity.get("__type__")
            if not et or et not in _ENTITY_TO_LABEL:
                raise ValueError(f"dict must specify __type__ or pass entity_type")
            label = _ENTITY_TO_LABEL[et]
            key_field = _ENTITY_KEY_FIELD[et]
            props = {k: v for k, v in entity.items() if v is not None and k != "__type__"}
        else:
            raise TypeError(f"Unsupported entity type: {type(entity)}")
        return entity, label, key_field, props


__all__ = [
    "EntityImporter",
    "ImportResult",
]
