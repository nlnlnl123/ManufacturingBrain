"""MfgBrain 图模型与 Schema 定义

封装 7 类实体、9 类关系、约束、索引。
提供：
- `GraphSchema.ensure_all(client)` 一键初始化
- 集中维护所有 Cypher DDL，避免在多个文件里散落
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from .client import Neo4jClient

logger = logging.getLogger(__name__)


class GraphSchema:
    """MfgBrain 图 Schema 定义"""

    # -----------------------------------------------------------------------
    # 节点标签
    # -----------------------------------------------------------------------

    LABEL_EQUIPMENT = "Equipment"
    LABEL_ALARM = "AlarmCode"
    LABEL_PATTERN = "FaultPattern"
    LABEL_PART = "SparePart"
    LABEL_WORKORDER = "WorkOrder"
    LABEL_MAINTENANCE_RECORD = "MaintenanceRecord"
    LABEL_WORKSHOP = "Workshop"
    LABEL_LINE = "ProductionLine"

    ALL_NODE_LABELS = [
        LABEL_EQUIPMENT,
        LABEL_ALARM,
        LABEL_PATTERN,
        LABEL_PART,
        LABEL_WORKORDER,
        LABEL_MAINTENANCE_RECORD,
        LABEL_WORKSHOP,
        LABEL_LINE,
    ]

    # -----------------------------------------------------------------------
    # 关系类型
    # -----------------------------------------------------------------------

    REL_BELONGS_TO_LINE = "BELONGS_TO_LINE"
    REL_LOCATED_IN = "LOCATED_IN"
    REL_HAS_ALARM = "HAS_ALARM"
    REL_MATCHES_PATTERN = "MATCHES_PATTERN"
    REL_NEEDS_PART = "NEEDS_PART"
    REL_USES_PART = "USES_PART"
    REL_HAS_WORKORDER = "HAS_WORKORDER"
    REL_TRIGGERED_BY = "TRIGGERED_BY"
    REL_ADDRESSES = "ADDRESSES"
    REL_RECORDED_FOR = "RECORDED_FOR"
    REL_RESOLVED_BY = "RESOLVED_BY"
    REL_HAS_MAINTENANCE = "HAS_MAINTENANCE"
    REL_SOLVED_BY = "SOLVED_BY"
    REL_SIMILAR_TO = "SIMILAR_TO"
    REL_REQUIRES_ACTION = "REQUIRES_ACTION"

    ALL_REL_TYPES = [
        REL_BELONGS_TO_LINE,
        REL_LOCATED_IN,
        REL_HAS_ALARM,
        REL_MATCHES_PATTERN,
        REL_NEEDS_PART,
        REL_USES_PART,
        REL_HAS_WORKORDER,
        REL_TRIGGERED_BY,
        REL_ADDRESSES,
        REL_RECORDED_FOR,
        REL_RESOLVED_BY,
        REL_HAS_MAINTENANCE,
        REL_SOLVED_BY,
        REL_SIMILAR_TO,
        REL_REQUIRES_ACTION,
    ]

    # -----------------------------------------------------------------------
    # 约束（唯一性）
    # -----------------------------------------------------------------------

    CONSTRAINTS: List[str] = [
        # 唯一性约束
        f"CREATE CONSTRAINT equipment_id IF NOT EXISTS FOR (n:{LABEL_EQUIPMENT}) REQUIRE n.equipment_id IS UNIQUE",
        f"CREATE CONSTRAINT alarm_code IF NOT EXISTS FOR (n:{LABEL_ALARM}) REQUIRE n.code IS UNIQUE",
        f"CREATE CONSTRAINT fault_pattern_id IF NOT EXISTS FOR (n:{LABEL_PATTERN}) REQUIRE n.pattern_id IS UNIQUE",
        f"CREATE CONSTRAINT spare_part_id IF NOT EXISTS FOR (n:{LABEL_PART}) REQUIRE n.part_id IS UNIQUE",
        f"CREATE CONSTRAINT workorder_id IF NOT EXISTS FOR (n:{LABEL_WORKORDER}) REQUIRE n.workorder_id IS UNIQUE",
        f"CREATE CONSTRAINT maintenance_record_id IF NOT EXISTS FOR (n:{LABEL_MAINTENANCE_RECORD}) REQUIRE n.record_id IS UNIQUE",
        f"CREATE CONSTRAINT workshop_code IF NOT EXISTS FOR (n:{LABEL_WORKSHOP}) REQUIRE n.code IS UNIQUE",
        f"CREATE CONSTRAINT production_line_code IF NOT EXISTS FOR (n:{LABEL_LINE}) REQUIRE n.line_code IS UNIQUE",
    ]

    # -----------------------------------------------------------------------
    # 索引（性能）
    # -----------------------------------------------------------------------

    INDEXES: List[str] = [
        # Equipment
        f"CREATE INDEX eq_status IF NOT EXISTS FOR (n:{LABEL_EQUIPMENT}) ON (n.status)",
        f"CREATE INDEX eq_health IF NOT EXISTS FOR (n:{LABEL_EQUIPMENT}) ON (n.health_score)",
        f"CREATE INDEX eq_line IF NOT EXISTS FOR (n:{LABEL_EQUIPMENT}) ON (n.line_code)",
        # AlarmCode
        f"CREATE INDEX alarm_category IF NOT EXISTS FOR (n:{LABEL_ALARM}) ON (n.category)",
        f"CREATE INDEX alarm_level IF NOT EXISTS FOR (n:{LABEL_ALARM}) ON (n.level)",
        # FaultPattern
        f"CREATE INDEX pattern_source IF NOT EXISTS FOR (n:{LABEL_PATTERN}) ON (n.source)",
        f"CREATE INDEX pattern_confidence IF NOT EXISTS FOR (n:{LABEL_PATTERN}) ON (n.confidence)",
        # WorkOrder
        f"CREATE INDEX wo_status IF NOT EXISTS FOR (n:{LABEL_WORKORDER}) ON (n.status)",
        f"CREATE INDEX wo_equipment IF NOT EXISTS FOR (n:{LABEL_WORKORDER}) ON (n.equipment_id)",
        f"CREATE INDEX wo_type IF NOT EXISTS FOR (n:{LABEL_WORKORDER}) ON (n.type)",
        # MaintenanceRecord
        f"CREATE INDEX mr_equipment IF NOT EXISTS FOR (n:{LABEL_MAINTENANCE_RECORD}) ON (n.equipment_id)",
        f"CREATE INDEX mr_status IF NOT EXISTS FOR (n:{LABEL_MAINTENANCE_RECORD}) ON (n.status)",
        # SparePart
        f"CREATE INDEX part_category IF NOT EXISTS FOR (n:{LABEL_PART}) ON (n.category)",
        f"CREATE INDEX part_stock IF NOT EXISTS FOR (n:{LABEL_PART}) ON (n.stock_quantity)",
    ]

    # -----------------------------------------------------------------------
    # 版本管理
    # -----------------------------------------------------------------------

    CURRENT_SCHEMA_VERSION: int = 1

    @classmethod
    def _get_schema_version(cls, client: Any) -> int:
        """获取当前图 Schema 版本号"""
        try:
            records = client.execute_query(
                "MERGE (m:SchemaVersion {key: 'current'}) "
                "ON CREATE SET m.version = 0 "
                "RETURN m.version AS version"
            )
            if records:
                return int(records[0].get("version", 0))
        except Exception as e:
            logger.warning("Failed to get schema version: %s", e)
        return 0

    @classmethod
    def _set_schema_version(cls, client: Any, version: int) -> None:
        """设置当前图 Schema 版本号"""
        client.execute_write(
            "MERGE (m:SchemaVersion {key: 'current'}) "
            "SET m.version = $version, m.applied_at = datetime()",
            {"version": version},
        )
        logger.info("Schema version set to %d", version)

    # -----------------------------------------------------------------------
    # 初始化
    # -----------------------------------------------------------------------

    @classmethod
    def ensure_all(cls, client: Neo4jClient) -> Dict[str, Any]:
        """一键初始化：版本迁移 + 约束 + 索引

        流程：
        1. 检查当前 Schema 版本
        2. 如果版本 < 1，执行 v1 基线（约束+索引）
        3. 应用所有待执行的迁移
        4. 更新版本号

        Returns:
            包含 version / migrations_applied / constraints / indexes 数量的字典
        """
        from .migrations import get_registry

        # Import migration modules to register them in the global registry.
        # pylint: disable=unused-import
        from .migrations import m002_add_maintenance_record  # noqa: F401

        current_version = cls._get_schema_version(client)

        # v1 基线
        migrations_applied = 0
        if current_version < 1:
            created_c, existing_c = 0, 0
            for stmt in cls.CONSTRAINTS:
                try:
                    client.execute_write(stmt)
                    created_c += 1
                except Exception as e:
                    if "already exists" in str(e).lower() or "equivalent" in str(e).lower():
                        existing_c += 1
                    else:
                        logger.warning("Constraint failed: %s | %s", stmt, e)

            created_i, existing_i = 0, 0
            for stmt in cls.INDEXES:
                try:
                    client.execute_write(stmt)
                    created_i += 1
                except Exception as e:
                    if "already exists" in str(e).lower() or "equivalent" in str(e).lower():
                        existing_i += 1
                    else:
                        logger.warning("Index failed: %s | %s", stmt, e)

            cls._set_schema_version(client, 1)
            current_version = 1
            logger.info("Schema v1 baseline applied: constraints=%d, indexes=%d", created_c + existing_c, created_i + existing_i)
        else:
            created_c, existing_c = 0, 0
            created_i, existing_i = 0, 0

        # 应用后续迁移
        registry = get_registry()
        pending = registry.get_pending(current_version)
        for migration in pending:
            try:
                migration.up(client)
                cls._set_schema_version(client, migration.version)
                migrations_applied += 1
                logger.info("Applied migration v%d: %s", migration.version, migration.description)
            except Exception as e:
                logger.error("Migration v%d failed: %s", migration.version, e)
                break

        result = {
            "version": current_version + migrations_applied,
            "migrations_applied": migrations_applied,
            "constraints": {"created": created_c, "existing": existing_c},
            "indexes": {"created": created_i, "existing": existing_i},
        }
        logger.info("Schema initialized: %s", result)
        return result

    # -----------------------------------------------------------------------
    # 查询辅助
    # -----------------------------------------------------------------------

    @classmethod
    def graph_stats(cls, client: Neo4jClient) -> Dict[str, int]:
        """统计图中各类型节点/关系的数量"""
        cypher = """
        MATCH (n)
        OPTIONAL MATCH (n)-[r]->(m)
        WITH labels(n) AS lbls, type(r) AS rel_type, count(DISTINCT n) AS nc, count(DISTINCT r) AS rc
        RETURN lbls, rel_type, nc, rc
        """
        try:
            records = client.execute_query(cypher)
        except Exception as e:
            logger.warning("graph_stats failed: %s", e)
            return {}

        node_counts: Dict[str, int] = {}
        rel_counts: Dict[str, int] = {}
        for r in records:
            lbls = r.get("lbls") or []
            rel_type = r.get("rel_type")
            for lbl in lbls:
                node_counts[lbl] = node_counts.get(lbl, 0) + (r.get("nc") or 0)
            if rel_type:
                rel_counts[rel_type] = rel_counts.get(rel_type, 0) + (r.get("rc") or 0)
        return {"nodes": node_counts, "relationships": rel_counts}

    @classmethod
    def drop_all(cls, client: Neo4jClient) -> int:
        """删除所有数据（危险操作，开发测试用）"""
        records = client.execute_write("MATCH (n) DETACH DELETE n RETURN count(n) AS deleted")
        if records:
            return records[0].get("deleted", 0)
        return 0


__all__ = ["GraphSchema"]
