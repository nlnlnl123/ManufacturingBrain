"""迁移基类"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class GraphMigration(ABC):
    """图 Schema 迁移的抽象基类

    每个迁移需定义：
    - version: 正整数版本号
    - description: 人类可读描述
    - up(): 升级逻辑
    - down(): 回滚逻辑
    """

    version: int = 0
    description: str = ""

    @abstractmethod
    def up(self, client: Any) -> None:
        """执行升级

        Args:
            client: Neo4jClient 实例
        """

    @abstractmethod
    def down(self, client: Any) -> None:
        """执行回滚

        Args:
            client: Neo4jClient 实例
        """

    def __repr__(self) -> str:
        return f"<Migration v{self.version}: {self.description}>"
