"""MCP Server 配置管理

兼容层：从 AppSettings 读取配置，保留 from_env() 接口。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class MCPServerConfig:
    """MCP Server 全部配置项（兼容层）

    通过 ``MCPServerConfig.from_env()`` 或 ``from_settings()`` 构建。
    """

    # 服务自身
    host: str = "0.0.0.0"
    port: int = 8001
    server_name: str = "hermes-manufacturing-mcp"
    server_version: str = "0.1.0"
    log_level: str = "INFO"

    # Redis 缓存
    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_db: int = 0
    redis_password: Optional[str] = None
    redis_enabled: bool = True

    # 缓存 TTL
    cache_ttl_equipment: int = 60
    cache_ttl_sensor: int = 30
    cache_ttl_workorder: int = 120
    cache_ttl_alarm: int = 60
    cache_ttl_spare_part: int = 600
    cache_ttl_fault_pattern: int = 1800
    cache_ttl_subgraph: int = 3600  # 1h,设备拓扑几乎不变
    cache_ttl_default: int = 120

    # MfgBrain 下游（兼容）
    mfgbrain_base_url: str = "http://localhost:8080"
    mfgbrain_timeout: float = 10.0

    # Adapter（兼容）
    adapter_mode: str = "direct"

    # TimescaleDB
    tsdb_host: str = "localhost"
    tsdb_port: int = 5432
    tsdb_user: str = "postgres"
    tsdb_password: str = "devpassword"
    tsdb_database: str = "manufacturing"

    # Neo4j
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "devpassword"
    neo4j_database: str = "neo4j"
    neo4j_max_pool_size: int = 50

    # 熔断器
    circuit_failure_threshold: int = 5
    circuit_recovery_timeout: int = 30

    # 重试
    retry_max_attempts: int = 3
    retry_wait_min: float = 2.0
    retry_wait_max: float = 10.0

    # 工具启停
    enable_equipment_tool: bool = True
    enable_sensor_tool: bool = True
    enable_workorder_tool: bool = True
    enable_alarm_tool: bool = True
    enable_fault_pattern_tool: bool = True
    enable_spare_part_tool: bool = True
    enable_create_workorder_tool: bool = True
    enable_subgraph_tool: bool = True

    @classmethod
    def from_settings(cls, settings: "AppSettings") -> "MCPServerConfig":
        """从统一 AppSettings 构建"""
        return cls(
            host=settings.mcp_host,
            port=settings.mcp_port,
            server_name=settings.mcp_server_name,
            server_version=settings.mcp_server_version,
            log_level=settings.log_level,
            redis_host=settings.redis.host,
            redis_port=settings.redis.port,
            redis_db=settings.redis.db,
            redis_password=settings.redis.password,
            redis_enabled=settings.redis.enabled,
            cache_ttl_equipment=settings.cache_ttl_equipment,
            cache_ttl_sensor=settings.cache_ttl_sensor,
            cache_ttl_workorder=settings.cache_ttl_workorder,
            cache_ttl_alarm=settings.cache_ttl_alarm,
            cache_ttl_spare_part=settings.cache_ttl_spare_part,
            cache_ttl_fault_pattern=settings.cache_ttl_fault_pattern,
            cache_ttl_subgraph=settings.cache_ttl_subgraph,
            cache_ttl_default=settings.cache_ttl_default,
            mfgbrain_base_url=settings.mfgbrain_base_url,
            mfgbrain_timeout=settings.mfgbrain_timeout,
            adapter_mode=settings.adapter_mode,
            tsdb_host=settings.tsdb.host,
            tsdb_port=settings.tsdb.port,
            tsdb_user=settings.tsdb.user,
            tsdb_password=settings.tsdb.password,
            tsdb_database=settings.tsdb.database,
            neo4j_uri=settings.neo4j.uri,
            neo4j_user=settings.neo4j.user,
            neo4j_password=settings.neo4j.password,
            neo4j_database=settings.neo4j.database,
            neo4j_max_pool_size=settings.neo4j.max_pool_size,
            circuit_failure_threshold=settings.circuit_failure_threshold,
            circuit_recovery_timeout=settings.circuit_recovery_timeout,
            retry_max_attempts=settings.retry_max_attempts,
            retry_wait_min=settings.retry_wait_min,
            retry_wait_max=settings.retry_wait_max,
            # Tool toggles
            enable_equipment_tool=settings.enable_equipment_tool,
            enable_sensor_tool=settings.enable_sensor_tool,
            enable_workorder_tool=settings.enable_workorder_tool,
            enable_alarm_tool=settings.enable_alarm_tool,
            enable_fault_pattern_tool=settings.enable_fault_pattern_tool,
            enable_spare_part_tool=settings.enable_spare_part_tool,
            enable_create_workorder_tool=settings.enable_create_workorder_tool,
            enable_subgraph_tool=settings.enable_subgraph_tool,
        )

    @classmethod
    def from_env(cls) -> "MCPServerConfig":
        """从环境变量构建（向后兼容）"""
        from config.settings import AppSettings
        return cls.from_settings(AppSettings())

    def masked(self) -> dict:
        """脱敏后的配置字典"""
        d = self.__dict__.copy()
        for k in ("redis_password", "tsdb_password", "neo4j_password"):
            if d.get(k):
                d[k] = "***"
        return d


_default_config: Optional[MCPServerConfig] = None


def get_default_config() -> MCPServerConfig:
    """获取或创建默认配置（延迟初始化）"""
    global _default_config
    if _default_config is None:
        _default_config = MCPServerConfig.from_env()
        logger.info("Loaded MCPServerConfig: %s", _default_config.masked())
    return _default_config


def reset_default_config() -> None:
    """重置单例（测试用）"""
    global _default_config
    _default_config = None
