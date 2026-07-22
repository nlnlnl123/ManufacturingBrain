"""Neo4j 知识图谱初始化模块

在 mcp-server 启动时自动执行，确保图谱数据正确初始化。
通过 Bolt 协议（与 query 层同驱动）执行 Cypher 初始化脚本。
幂等设计：使用 MERGE + CREATE CONSTRAINT IF NOT EXISTS，可反复执行。

执行逻辑：
1. 检查是否已初始化（通过标记节点 _InitMarker）
2. 若未初始化，执行 scripts/neo4j/01-init-graph.cypher
3. 忽略注释行和空行，每条 Cypher 语句单独执行
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from .db.neo4j import get_driver

logger = logging.getLogger(__name__)

# 挂载的 Cypher 脚本路径（对应 docker-compose 中 ./scripts/neo4j: 挂载点）
# 开发环境也可能在项目根目录
_CYPHER_CANDIDATES = [
    "/var/lib/neo4j/import/init/01-init-graph.cypher",
    "/app/scripts/neo4j/01-init-graph.cypher",
]

_INIT_MARKER_ID = "_mfgbrain_init_v1"


def _strip_cypher_comments(text: str) -> str:
    """去除 Cypher 注释行和空行"""
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("//"):
            continue
        lines.append(line)
    return "\n".join(lines)


def _split_statements(text: str) -> list[str]:
    """按分号分割 Cypher 语句"""
    raw = _strip_cypher_comments(text)
    stmts = re.split(r";\s*", raw)
    return [s.strip() for s in stmts if s.strip()]


def ensure_graph_initialized(force: bool = False) -> bool:
    """确保知识图谱已初始化。返回 True 表示本次执行了初始化。

    Args:
        force: 是否强制重新初始化（会删标记节点）
    """
    driver = get_driver()
    if not driver:
        logger.warning("Neo4j driver not available, skipping graph init")
        return False

    try:
        # 检查初始化标记
        if not force:
            marker = driver.query_one(
                "MATCH (m:_InitMarker {id: $mid}) RETURN m LIMIT 1",
                {"mid": _INIT_MARKER_ID},
            )
            if marker:
                logger.info("Graph already initialized (marker found)")
                return False

        # 找到 Cypher 脚本
        cypher_path = None
        for path in _CYPHER_CANDIDATES:
            p = Path(path)
            if p.exists():
                cypher_path = p
                break

        if not cypher_path:
            logger.warning("Cypher init script not found at any candidate path: %s", _CYPHER_CANDIDATES)
            return False

        text = cypher_path.read_text(encoding="utf-8")
        statements = _split_statements(text)
        logger.info("Initializing graph from %s (%d statements)", cypher_path, len(statements))

        success = 0
        failed = 0
        for i, stmt in enumerate(statements, 1):
            try:
                driver.execute(stmt, {})
                success += 1
            except Exception as exc:
                # CREATE CONSTRAINT IF NOT EXISTS 在旧版本可能报错，可忽略
                if "EquivalentSchemaRuleAlreadyExists" in str(exc):
                    success += 1
                    continue
                logger.warning("Statement %d failed (non-fatal): %s", i, exc)
                failed += 1

        # 创建初始化标记
        driver.execute(
            "MERGE (m:_InitMarker {id: $mid}) SET m.initialized_at = datetime(), "
            "m.statements_executed = $n, m.statements_failed = $f",
            {"mid": _INIT_MARKER_ID, "n": success, "f": failed},
        )

        if failed:
            logger.warning("Graph init completed with %d failed statements (out of %d)", failed, success + failed)
        else:
            logger.info("Graph init completed successfully: %d statements executed", success)
        return True

    except Exception as exc:
        logger.error("Graph init failed: %s", exc)
        return False
