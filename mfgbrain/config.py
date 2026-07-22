"""MfgBrain 配置管理

兼容层：从 AppSettings 读取配置，保留 from_env() 接口。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class MfgBrainConfig:
    """MfgBrain 服务配置（兼容层）

    通过 from_env() 或 from_settings() 构建。
    """

    # Neo4j 连接
    neo4j_uri: str = "bolt://127.0.0.1:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "devpassword"
    neo4j_database: str = "neo4j"

    # 连接池
    max_connection_pool_size: int = 50
    connection_acquisition_timeout: float = 30.0
    connection_timeout: float = 5.0

    # 查询行为
    query_timeout: float = 10.0
    max_retry: int = 3
    retry_backoff: float = 0.5

    # MfgBrain 服务端口
    api_host: str = "0.0.0.0"
    api_port: int = 8080
    api_prefix: str = "/api/v1"

    # 业务参数
    default_subgraph_depth: int = 2
    max_subgraph_nodes: int = 500
    default_match_top_k: int = 5
    feedback_learning_rate: float = 0.05
    confidence_floor: float = 0.1
    confidence_ceiling: float = 0.99

    # 调试
    log_cypher: bool = False

    @classmethod
    def from_settings(cls, settings: "AppSettings") -> "MfgBrainConfig":
        """从统一 AppSettings 构建"""
        return cls(
            neo4j_uri=settings.neo4j.uri,
            neo4j_user=settings.neo4j.user,
            neo4j_password=settings.neo4j.password,
            neo4j_database=settings.neo4j.database,
            max_connection_pool_size=settings.neo4j.max_pool_size,
            connection_acquisition_timeout=settings.neo4j.acquisition_timeout,
            connection_timeout=settings.neo4j.connection_timeout,
            query_timeout=settings.mfgbrain_query_timeout,
            max_retry=settings.mfgbrain_max_retry,
            retry_backoff=settings.mfgbrain_retry_backoff,
            api_host=settings.mfgbrain_host,
            api_port=settings.mfgbrain_port,
            api_prefix=settings.mfgbrain_api_prefix,
            default_subgraph_depth=settings.mfgbrain_subgraph_depth,
            max_subgraph_nodes=settings.mfgbrain_max_subgraph_nodes,
            default_match_top_k=settings.mfgbrain_match_top_k,
            feedback_learning_rate=settings.mfgbrain_feedback_lr,
            confidence_floor=settings.mfgbrain_conf_floor,
            confidence_ceiling=settings.mfgbrain_conf_ceil,
            log_cypher=settings.mfgbrain_log_cypher,
        )

    @classmethod
    def from_env(cls) -> "MfgBrainConfig":
        """从环境变量构建（向后兼容）"""
        from config.settings import AppSettings
        return cls.from_settings(AppSettings())

    def masked(self) -> dict:
        """用于日志：脱敏密码"""
        d = self.__dict__.copy()
        d["neo4j_password"] = "***"
        return d


# 全局默认配置（延迟初始化）
_default_config: Optional[MfgBrainConfig] = None


def get_default_config() -> MfgBrainConfig:
    """获取或创建默认配置"""
    global _default_config
    if _default_config is None:
        _default_config = MfgBrainConfig.from_env()
        logger.info("Loaded MfgBrainConfig: %s", _default_config.masked())
    return _default_config
