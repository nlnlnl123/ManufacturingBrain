"""迁移注册表"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from .base import GraphMigration

logger = logging.getLogger(__name__)


class MigrationRegistry:
    """迁移注册表

    管理所有已注册的迁移，支持查询待执行的迁移。
    """

    def __init__(self) -> None:
        self._migrations: Dict[int, GraphMigration] = {}

    def register(self, migration: GraphMigration) -> None:
        """注册一个迁移"""
        if migration.version in self._migrations:
            raise ValueError(
                f"Migration v{migration.version} already registered: "
                f"{self._migrations[migration.version]}"
            )
        self._migrations[migration.version] = migration

    def get_pending(self, current_version: int) -> List[GraphMigration]:
        """获取待执行的迁移（按版本号排序）"""
        return sorted(
            [m for m in self._migrations.values() if m.version > current_version],
            key=lambda m: m.version,
        )

    def get_all(self) -> List[GraphMigration]:
        """获取所有已注册的迁移（按版本号排序）"""
        return sorted(self._migrations.values(), key=lambda m: m.version)

    def get_latest_version(self) -> int:
        """获取最新版本号"""
        if not self._migrations:
            return 0
        return max(self._migrations.keys())


# 全局注册表
_global_registry = MigrationRegistry()


def get_registry() -> MigrationRegistry:
    """获取全局迁移注册表"""
    return _global_registry
