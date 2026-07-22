"""图 Schema 版本迁移

用法:
    from mfgbrain.migrations import MigrationRegistry, GraphMigration
"""
from .base import GraphMigration
from .registry import MigrationRegistry, get_registry

__all__ = ["GraphMigration", "MigrationRegistry", "get_registry"]
