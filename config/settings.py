"""统一配置中心

合并 MfgBrainConfig 和 MCPServerConfig 为单一 Pydantic BaseSettings 类。
所有环境变量名保持向后兼容。

用法:
    settings = AppSettings()  # 自动从 .env / 环境变量加载
    print(settings.neo4j.uri)
    print(settings.redis.host)
"""
from __future__ import annotations

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings


class Neo4jSettings(BaseSettings):
    """Neo4j 连接配置"""
    uri: str = "bolt://127.0.0.1:7687"
    user: str = "neo4j"
    password: str = "devpassword"
    database: str = "neo4j"
    max_pool_size: int = 50
    acquisition_timeout: float = 30.0
    connection_timeout: float = 5.0

    model_config = {"env_prefix": "NEO4J_"}


class RedisSettings(BaseSettings):
    """Redis 缓存配置"""
    host: str = "localhost"
    port: int = 6379
    db: int = 0
    password: str | None = None
    enabled: bool = True

    model_config = {"env_prefix": "REDIS_"}


class TimescaleDBSettings(BaseSettings):
    """TimescaleDB 连接配置"""
    host: str = "localhost"
    port: int = 5432
    user: str = "postgres"
    password: str = "devpassword"
    database: str = "manufacturing"

    model_config = {"env_prefix": "TIMESCALEDB_"}


class AppSettings(BaseSettings):
    """应用全局配置

    合并了原 MfgBrainConfig 和 MCPServerConfig 的所有字段。
    环境变量名与原有两套 Config 完全兼容。
    """

    # 数据库子配置（延迟实例化，在 model_validator 中构建）
    neo4j: Neo4jSettings | None = None
    redis: RedisSettings | None = None
    tsdb: TimescaleDBSettings | None = None

    # MCP Server
    mcp_host: str = Field("0.0.0.0", alias="MCP_HOST")
    mcp_port: int = Field(8001, alias="MCP_SERVER_PORT")
    mcp_server_name: str = Field("hermes-manufacturing-mcp", alias="MCP_SERVER_NAME")
    mcp_server_version: str = Field("0.1.0", alias="MCP_SERVER_VERSION")

    # Backend
    backend_port: int = Field(8002, alias="BACKEND_PORT")

    # MfgBrain
    mfgbrain_host: str = Field("0.0.0.0", alias="MFGBRAIN_HOST")
    mfgbrain_port: int = Field(8080, alias="MFGBRAIN_PORT")
    mfgbrain_api_prefix: str = Field("/api/v1", alias="MFGBRAIN_API_PREFIX")
    mfgbrain_query_timeout: float = Field(10.0, alias="MFGBRAIN_QUERY_TIMEOUT")
    mfgbrain_max_retry: int = Field(3, alias="MFGBRAIN_MAX_RETRY")
    mfgbrain_retry_backoff: float = Field(0.5, alias="MFGBRAIN_RETRY_BACKOFF")
    mfgbrain_subgraph_depth: int = Field(2, alias="MFGBRAIN_SUBGRAPH_DEPTH")
    mfgbrain_max_subgraph_nodes: int = Field(500, alias="MFGBRAIN_MAX_SUBGRAPH_NODES")
    mfgbrain_match_top_k: int = Field(5, alias="MFGBRAIN_MATCH_TOP_K")
    mfgbrain_feedback_lr: float = Field(0.05, alias="MFGBRAIN_FEEDBACK_LR")
    mfgbrain_conf_floor: float = Field(0.1, alias="MFGBRAIN_CONF_FLOOR")
    mfgbrain_conf_ceil: float = Field(0.99, alias="MFGBRAIN_CONF_CEIL")
    mfgbrain_log_cypher: bool = Field(False, alias="MFGBRAIN_LOG_CYPHER")

    # 日志
    log_level: str = Field("INFO", alias="MCP_LOG_LEVEL")

    # 缓存 TTL（秒）
    cache_ttl_equipment: int = Field(60, alias="CACHE_TTL_EQUIPMENT")
    cache_ttl_sensor: int = Field(30, alias="CACHE_TTL_SENSOR")
    cache_ttl_workorder: int = Field(120, alias="CACHE_TTL_WORKORDER")
    cache_ttl_alarm: int = Field(60, alias="CACHE_TTL_ALARM")
    cache_ttl_spare_part: int = Field(600, alias="CACHE_TTL_SPARE_PART")
    cache_ttl_fault_pattern: int = Field(1800, alias="CACHE_TTL_FAULT_PATTERN")
    cache_ttl_subgraph: int = Field(900, alias="CACHE_TTL_SUBGRAPH")
    cache_ttl_default: int = Field(120, alias="CACHE_TTL_DEFAULT")

    # 熔断器
    circuit_failure_threshold: int = Field(5, alias="CIRCUIT_FAILURE_THRESHOLD")
    circuit_recovery_timeout: int = Field(30, alias="CIRCUIT_RECOVERY_TIMEOUT")

    # 重试
    retry_max_attempts: int = Field(3, alias="RETRY_MAX_ATTEMPTS")
    retry_wait_min: float = Field(2.0, alias="RETRY_WAIT_MIN")
    retry_wait_max: float = Field(10.0, alias="RETRY_WAIT_MAX")

    # Adapter 兼容
    adapter_mode: str = Field("direct", alias="ADAPTER_MODE")
    mfgbrain_base_url: str = Field("http://localhost:8080", alias="MFGBRAIN_BASE_URL")
    mfgbrain_timeout: float = Field(10.0, alias="MFGBRAIN_TIMEOUT")

    # 工具启停
    enable_equipment_tool: bool = Field(True, alias="ENABLE_EQUIPMENT_TOOL")
    enable_sensor_tool: bool = Field(True, alias="ENABLE_SENSOR_TOOL")
    enable_workorder_tool: bool = Field(True, alias="ENABLE_WORKORDER_TOOL")
    enable_alarm_tool: bool = Field(True, alias="ENABLE_ALARM_TOOL")
    enable_fault_pattern_tool: bool = Field(True, alias="ENABLE_FAULT_PATTERN_TOOL")
    enable_spare_part_tool: bool = Field(True, alias="ENABLE_SPARE_PART_TOOL")
    enable_create_workorder_tool: bool = Field(True, alias="ENABLE_CREATE_WORKORDER_TOOL")
    enable_subgraph_tool: bool = Field(True, alias="ENABLE_SUBGRAPH_TOOL")

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "populate_by_name": True,
        "extra": "ignore",
    }

    @model_validator(mode="after")
    def _init_nested_settings(self) -> "AppSettings":
        """延迟实例化嵌套配置，确保环境变量在 AppSettings() 调用时才读取"""
        if self.neo4j is None:
            self.neo4j = Neo4jSettings()
        if self.redis is None:
            self.redis = RedisSettings()
        if self.tsdb is None:
            self.tsdb = TimescaleDBSettings()
        return self

    def masked(self) -> dict:
        """脱敏后的配置字典（用于日志）"""
        d = self.model_dump()
        for key in ("password",):
            if "neo4j" in d and d["neo4j"].get(key):
                d["neo4j"][key] = "***"
            if "redis" in d and d["redis"].get(key):
                d["redis"][key] = "***"
            if "tsdb" in d and d["tsdb"].get(key):
                d["tsdb"][key] = "***"
        return d
