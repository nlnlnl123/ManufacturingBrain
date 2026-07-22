"""MfgBrain - 制造业知识图谱引擎

核心职责：
- 知识图谱 CRUD（Cypher 封装）
- 故障模式匹配（基于症状/报警的相似度计算）
- 子图抽取与可视化
- 反馈闭环（置信度动态调整）

架构：
    ┌─────────────┐
    │  FastAPI    │  ←─ HTTP API (:8080)
    └──────┬──────┘
           │
    ┌──────▼──────┐
    │  Services   │  PatternMatcher / SubgraphExtractor / FeedbackLoop
    └──────┬──────┘
           │
    ┌──────▼──────┐
    │ Repository  │  Cypher 模板封装
    └──────┬──────┘
           │
    ┌──────▼──────┐
    │ Neo4j Client│  驱动 + 连接池
    └─────────────┘
"""

from __future__ import annotations

__version__ = "0.1.0"

# 延迟导入，避免在不可用环境下拉起全部依赖
def __getattr__(name):
    if name == "Neo4jClient":
        from .client import Neo4jClient
        return Neo4jClient
    if name in ("MfgBrainError", "MfgBrainConnectionError", "MfgBrainQueryError"):
        from .client import (
            MfgBrainError,
            MfgBrainConnectionError,
            MfgBrainQueryError,
        )
        return {
            "MfgBrainError": MfgBrainError,
            "MfgBrainConnectionError": MfgBrainConnectionError,
            "MfgBrainQueryError": MfgBrainQueryError,
        }[name]
    if name == "MfgBrainConfig":
        from .config import MfgBrainConfig
        return MfgBrainConfig
    if name == "get_default_config":
        from .config import get_default_config
        return get_default_config
    if name in ("Equipment", "AlarmCode", "FaultPattern", "SparePart", "WorkOrder"):
        from .models import (
            Equipment,
            AlarmCode,
            FaultPattern,
            SparePart,
            WorkOrder,
        )
        return {
            "Equipment": Equipment,
            "AlarmCode": AlarmCode,
            "FaultPattern": FaultPattern,
            "SparePart": SparePart,
            "WorkOrder": WorkOrder,
        }[name]
    if name == "GraphSchema":
        from .schema import GraphSchema
        return GraphSchema
    if name == "EntityImporter":
        from .importer import EntityImporter
        return EntityImporter
    if name == "GraphRepository":
        from .repository import GraphRepository
        return GraphRepository
    if name == "PatternMatcher":
        from .pattern_matcher import PatternMatcher
        return PatternMatcher
    if name == "SubgraphExtractor":
        from .subgraph import SubgraphExtractor
        return SubgraphExtractor
    if name == "FeedbackLoop":
        from .feedback import FeedbackLoop
        return FeedbackLoop
    if name in ("create_app", "app"):
        from .api import create_app, app
        return create_app if name == "create_app" else app
    raise AttributeError(f"module 'mfgbrain' has no attribute {name!r}")


__all__ = [
    "__version__",
    "Neo4jClient",
    "MfgBrainError",
    "MfgBrainConnectionError",
    "MfgBrainQueryError",
    "MfgBrainConfig",
    "get_default_config",
    "Equipment",
    "AlarmCode",
    "FaultPattern",
    "SparePart",
    "WorkOrder",
    "GraphSchema",
    "EntityImporter",
    "GraphRepository",
    "PatternMatcher",
    "SubgraphExtractor",
    "FeedbackLoop",
    "create_app",
    "app",
]