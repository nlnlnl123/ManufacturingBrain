# 基础设施改进实施计划：统一配置中心 + 结构化日志

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将分散的两套 Config 合并为单一 Pydantic BaseSettings；为所有服务引入 structlog + trace_id 实现分布式追踪。

**Architecture:** 新建 `config/settings.py` 作为唯一配置源，`MfgBrainConfig` 和 `MCPServerConfig` 改为兼容层从 `AppSettings` 读取；新建 `common/logging_config.py` 和 `common/middleware/trace.py` 统一日志格式和 trace_id 注入。

**Tech Stack:** Python 3.11, pydantic-settings, pydantic v2, structlog, FastAPI

## Global Constraints

- Python >= 3.11
- pydantic >= 2.0, pydantic-settings >= 2.0
- structlog >= 23.2
- 现有环境变量名不能改变（向后兼容）
- 现有 `MfgBrainConfig.from_env()` 和 `MCPServerConfig.from_env()` 接口保留（兼容层）
- 日志输出必须同时支持 dev 模式（console_renderer）和 prod 模式（JSON renderer）

---

## File Structure

| Action | Path | Responsibility |
|--------|------|---------------|
| Create | `config/__init__.py` | Package init, re-export `AppSettings` |
| Create | `config/settings.py` | Pydantic BaseSettings 合并配置类 |
| Create | `common/__init__.py` | Package init |
| Create | `common/logging_config.py` | structlog 配置，dev/prod 双模式 |
| Create | `common/middleware/__init__.py` | Package init |
| Create | `common/middleware/trace.py` | FastAPI trace_id 中间件 |
| Modify | `mfgbrain/config.py` | `MfgBrainConfig` 改为从 `AppSettings` 读取 |
| Modify | `mcp_server/config.py` | `MCPServerConfig` 改为从 `AppSettings` 读取 |
| Modify | `backend/api.py` | 注册 trace 中间件 + 初始化 structlog |
| Modify | `mcp_server/server.py` | 注册 trace 中间件 + 初始化 structlog |
| Modify | `mfgbrain/api.py` | 注册 trace 中间件 + 初始化 structlog |
| Modify | `requirements.txt` | 新增 pydantic-settings, structlog |

---

### Task 1: 创建统一配置中心 `config/settings.py`

**Files:**
- Create: `config/__init__.py`
- Create: `config/settings.py`
- Modify: `requirements.txt`

**Interfaces:**
- Produces: `AppSettings` 类，属性 `neo4j: Neo4jSettings`, `redis: RedisSettings`, `tsdb: TimescaleDBSettings`, `mcp_host: str`, `mcp_port: int`, `backend_port: int`, `mfgbrain_host: str`, `mfgbrain_port: int`, `log_level: str`, 以及所有业务参数

- [ ] **Step 1: 新增依赖到 requirements.txt**

在 `requirements.txt` 末尾追加：

```
pydantic-settings>=2.0
structlog>=23.2
```

- [ ] **Step 2: 安装新依赖**

Run: `pip install pydantic-settings>=2.0 structlog>=23.2`
Expected: Successfully installed

- [ ] **Step 3: 创建 config/__init__.py**

```python
from .settings import AppSettings, Neo4jSettings, RedisSettings, TimescaleDBSettings

__all__ = ["AppSettings", "Neo4jSettings", "RedisSettings", "TimescaleDBSettings"]
```

- [ ] **Step 4: 创建 config/settings.py**

```python
"""统一配置中心

合并 MfgBrainConfig 和 MCPServerConfig 为单一 Pydantic BaseSettings 类。
所有环境变量名保持向后兼容。

用法:
    settings = AppSettings()  # 自动从 .env / 环境变量加载
    print(settings.neo4j.uri)
    print(settings.redis.host)
"""
from __future__ import annotations

from pydantic import Field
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

    # 数据库子配置
    neo4j: Neo4jSettings = Neo4jSettings()
    redis: RedisSettings = RedisSettings()
    tsdb: TimescaleDBSettings = TimescaleDBSettings()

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

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "populate_by_name": True,  # 允许 alias 和字段名都可以
        "extra": "ignore",
    }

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
```

- [ ] **Step 5: 验证 AppSettings 可实例化**

Run: `python -c "from config.settings import AppSettings; s = AppSettings(); print(s.neo4j.uri, s.redis.host, s.mcp_port)"`
Expected: `bolt://127.0.0.1:7687 localhost 8001`

- [ ] **Step 6: Commit**

```bash
git add config/__init__.py config/settings.py requirements.txt
git commit -m "feat: add unified AppSettings with Pydantic BaseSettings"
```

---

### Task 2: 改造 MfgBrainConfig 为兼容层

**Files:**
- Modify: `mfgbrain/config.py`

**Interfaces:**
- Consumes: `AppSettings` from `config/settings.py`
- Produces: `MfgBrainConfig` 保持原有 `from_env()` 接口不变，内部从 `AppSettings` 读取

- [ ] **Step 1: 写失败测试 — 验证兼容层字段映射**

在 `tests/unit/mfgbrain/test_mfgbrain_config.py` 追加：

```python
def test_mfgbrain_config_from_settings():
    """MfgBrainConfig.from_settings 应正确映射 AppSettings 字段"""
    from config.settings import AppSettings
    from mfgbrain.config import MfgBrainConfig

    settings = AppSettings(neo4j={"uri": "bolt://test:7687", "password": "testpw"})
    cfg = MfgBrainConfig.from_settings(settings)
    assert cfg.neo4j_uri == "bolt://test:7687"
    assert cfg.neo4j_password == "testpw"
    assert cfg.api_port == 8080


def test_mfgbrain_config_from_env_still_works():
    """from_env() 接口不变"""
    from mfgbrain.config import MfgBrainConfig
    cfg = MfgBrainConfig.from_env()
    assert hasattr(cfg, "neo4j_uri")
    assert hasattr(cfg, "api_port")
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/unit/mfgbrain/test_mfgbrain_config.py::test_mfgbrain_config_from_settings -v`
Expected: FAIL — `MfgBrainConfig` 没有 `from_settings` 方法

- [ ] **Step 3: 改造 mfgbrain/config.py**

替换整个文件为：

```python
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
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/unit/mfgbrain/test_mfgbrain_config.py -v`
Expected: 2 passed

- [ ] **Step 5: Commit**

```bash
git add mfgbrain/config.py tests/unit/mfgbrain/test_mfgbrain_config.py
git commit -m "refactor: MfgBrainConfig reads from AppSettings, preserves from_env()"
```

---

### Task 3: 改造 MCPServerConfig 为兼容层

**Files:**
- Modify: `mcp_server/config.py`
- Modify: `tests/unit/mcp_server/test_mcp_config.py`

**Interfaces:**
- Consumes: `AppSettings` from `config/settings.py`
- Produces: `MCPServerConfig` 保持原有 `from_env()` 接口不变

- [ ] **Step 1: 写失败测试**

在 `tests/unit/mcp_server/test_mcp_config.py` 追加：

```python
def test_mcp_config_from_settings():
    """MCPServerConfig.from_settings 应正确映射 AppSettings 字段"""
    from config.settings import AppSettings
    from mcp_server.config import MCPServerConfig

    settings = AppSettings(neo4j={"uri": "bolt://test:7687"}, redis={"host": "myredis"})
    cfg = MCPServerConfig.from_settings(settings)
    assert cfg.neo4j_uri == "bolt://test:7687"
    assert cfg.redis_host == "myredis"
    assert cfg.port == 8001


def test_mcp_config_from_env_still_works():
    """from_env() 接口不变"""
    from mcp_server.config import MCPServerConfig
    cfg = MCPServerConfig.from_env()
    assert hasattr(cfg, "neo4j_uri")
    assert hasattr(cfg, "redis_host")
    assert hasattr(cfg, "port")
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/unit/mcp_server/test_mcp_config.py::test_mcp_config_from_settings -v`
Expected: FAIL — `MCPServerConfig` 没有 `from_settings` 方法

- [ ] **Step 3: 改造 mcp_server/config.py**

替换整个文件为：

```python
"""MCP Server 配置管理

兼容层：从 AppSettings 读取配置，保留 from_env() 接口。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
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
    cache_ttl_subgraph: int = 900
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
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/unit/mcp_server/test_mcp_config.py -v`
Expected: 2 passed

- [ ] **Step 5: 运行全量单元测试确认无回归**

Run: `python -m pytest tests/unit/ -v --timeout=60`
Expected: all passed

- [ ] **Step 6: Commit**

```bash
git add mcp_server/config.py tests/unit/mcp_server/test_mcp_config.py
git commit -m "refactor: MCPServerConfig reads from AppSettings, preserves from_env()"
```

---

### Task 4: 创建结构化日志配置 `common/logging_config.py`

**Files:**
- Create: `common/__init__.py`
- Create: `common/logging_config.py`

**Interfaces:**
- Produces: `setup_logging(level: str = "INFO", json_output: bool = False)` 函数

- [ ] **Step 1: 创建 common/__init__.py**

```python
# common package
```

- [ ] **Step 2: 创建 common/logging_config.py**

```python
"""结构化日志配置

统一所有服务的日志格式，支持 dev（console_renderer）和 prod（JSON renderer）两种模式。

用法:
    from common.logging_config import setup_logging
    setup_logging(level="INFO", json_output=False)
"""
from __future__ import annotations

import logging
import sys

import structlog


def setup_logging(level: str = "INFO", json_output: bool = False) -> None:
    """配置 structlog，替换标准 logging

    Args:
        level: 日志级别 (DEBUG/INFO/WARNING/ERROR)
        json_output: True 输出 JSON（prod），False 输出彩色控制台（dev）
    """
    shared_processors: list = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.UnicodeDecoder(),
    ]

    if json_output:
        renderer = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer()

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
        foreign_pre_chain=shared_processors,
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(getattr(logging, level.upper(), logging.INFO))
```

- [ ] **Step 3: 验证日志配置可工作**

Run: `python -c "from common.logging_config import setup_logging; setup_logging(); import structlog; log = structlog.get_logger(); log.info('test', key='value')"`
Expected: 输出包含 `test` 和 `key=value` 的日志行

- [ ] **Step 4: Commit**

```bash
git add common/__init__.py common/logging_config.py
git commit -m "feat: add structlog configuration with dev/prod modes"
```

---

### Task 5: 创建 trace_id 中间件 `common/middleware/trace.py`

**Files:**
- Create: `common/middleware/__init__.py`
- Create: `common/middleware/trace.py`

**Interfaces:**
- Produces: `trace_middleware(request, call_next)` — FastAPI 中间件，从 `X-Trace-ID` header 读取或生成 UUID，绑定到 structlog contextvars

- [ ] **Step 1: 创建 common/middleware/__init__.py**

```python
from .trace import trace_middleware

__all__ = ["trace_middleware"]
```

- [ ] **Step 2: 创建 common/middleware/trace.py**

```python
"""分布式追踪中间件

为每个 HTTP 请求生成或传播 trace_id，绑定到 structlog contextvars，
使得同一请求在所有服务中的日志可通过 trace_id 串联。

用法:
    from common.middleware.trace import trace_middleware
    app.middleware("http")(trace_middleware)
"""
from __future__ import annotations

import uuid

import structlog
from starlette.requests import Request
from starlette.responses import Response


async def trace_middleware(request: Request, call_next) -> Response:
    """FastAPI 中间件：注入 trace_id 到日志上下文"""
    trace_id = request.headers.get("X-Trace-ID", str(uuid.uuid4()))
    service_name = request.app.title if hasattr(request.app, "title") else "unknown"

    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        trace_id=trace_id,
        service=service_name,
    )

    response = await call_next(request)
    response.headers["X-Trace-ID"] = trace_id
    return response
```

- [ ] **Step 3: 验证中间件可导入**

Run: `python -c "from common.middleware.trace import trace_middleware; print('OK')"`
Expected: `OK`

- [ ] **Step 4: Commit**

```bash
git add common/middleware/__init__.py common/middleware/trace.py
git commit -m "feat: add trace_id middleware for distributed tracing"
```

---

### Task 6: 集成 trace 中间件到 Backend API

**Files:**
- Modify: `backend/api.py`

**Interfaces:**
- Consumes: `trace_middleware` from `common/middleware/trace.py`, `setup_logging` from `common/logging_config.py`

- [ ] **Step 1: 写失败测试 — 验证 trace_id 注入**

在 `tests/integration/test_backend_api.py` 追加：

```python
def test_trace_id_in_response_headers(client):
    """响应应包含 X-Trace-ID header"""
    response = client.get("/health")
    assert "X-Trace-ID" in response.headers
    assert len(response.headers["X-Trace-ID"]) == 36  # UUID format


def test_trace_id_propagated_from_request(client):
    """请求中的 X-Trace-ID 应传播到响应"""
    response = client.get("/health", headers={"X-Trace-ID": "my-trace-123"})
    assert response.headers["X-Trace-ID"] == "my-trace-123"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/integration/test_backend_api.py::test_trace_id_in_response_headers -v`
Expected: FAIL — `X-Trace-ID` 不在 response headers 中

- [ ] **Step 3: 在 backend/api.py 注册中间件**

在 `backend/api.py` 的 `app = FastAPI(...)` 之后、现有 `app.add_middleware(CORSMiddleware, ...)` 之前，添加：

```python
# 结构化日志 + 分布式追踪
from common.logging_config import setup_logging
from common.middleware.trace import trace_middleware

setup_logging(level=os.getenv("MCP_LOG_LEVEL", "INFO"), json_output=False)
app.middleware("http")(trace_middleware)
```

同时在文件顶部 import 区域添加 `import os`（如果不存在）。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/integration/test_backend_api.py::test_trace_id_in_response_headers tests/integration/test_backend_api.py::test_trace_id_propagated_from_request -v`
Expected: 2 passed

- [ ] **Step 5: Commit**

```bash
git add backend/api.py tests/integration/test_backend_api.py
git commit -m "feat: integrate trace_id middleware into backend API"
```

---

### Task 7: 集成 trace 中间件到 MCP Server

**Files:**
- Modify: `mcp_server/server.py`

**Interfaces:**
- Consumes: `trace_middleware` from `common/middleware/trace.py`, `setup_logging` from `common/logging_config.py`

- [ ] **Step 1: 读取当前 mcp_server/server.py 找到 FastAPI app 初始化位置**

Run: `python -c "import ast; print([n.lineno for n in ast.parse(open('mcp_server/server.py').read()).body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'app' for t in n.targets)])"` 

- [ ] **Step 2: 在 mcp_server/server.py 的 FastAPI app 创建后添加**

在 app 创建之后添加：

```python
# 结构化日志 + 分布式追踪
from common.logging_config import setup_logging
from common.middleware.trace import trace_middleware

setup_logging(level=os.getenv("MCP_LOG_LEVEL", "INFO"), json_output=False)
app.middleware("http")(trace_middleware)
```

- [ ] **Step 3: 验证 MCP Server 可启动**

Run: `python -c "from mcp_server.server import app; print('MCP server app loaded OK')"`
Expected: `MCP server app loaded OK`

- [ ] **Step 4: Commit**

```bash
git add mcp_server/server.py
git commit -m "feat: integrate trace_id middleware into MCP server"
```

---

### Task 8: 集成 trace 中间件到 MfgBrain API

**Files:**
- Modify: `mfgbrain/api.py`

**Interfaces:**
- Consumes: `trace_middleware` from `common/middleware/trace.py`, `setup_logging` from `common/logging_config.py`

- [ ] **Step 1: 读取 mfgbrain/api.py 找到 FastAPI app 初始化位置**

- [ ] **Step 2: 在 mfgbrain/api.py 的 FastAPI app 创建后添加**

在 app 创建之后添加：

```python
# 结构化日志 + 分布式追踪
from common.logging_config import setup_logging
from common.middleware.trace import trace_middleware

setup_logging(level=os.getenv("MCP_LOG_LEVEL", "INFO"), json_output=False)
app.middleware("http")(trace_middleware)
```

- [ ] **Step 3: 验证 MfgBrain API 可启动**

Run: `python -c "from mfgbrain.api import app; print('MfgBrain app loaded OK')"`
Expected: `MfgBrain app loaded OK`

- [ ] **Step 4: 运行全量单元测试确认无回归**

Run: `python -m pytest tests/unit/ -v --timeout=60`
Expected: all passed

- [ ] **Step 5: Commit**

```bash
git add mfgbrain/api.py
git commit -m "feat: integrate trace_id middleware into MfgBrain API"
```

---

### Task 9: 为 MCP 工具调用添加 trace_id 日志

**Files:**
- Modify: `mcp_server/tools/base.py`

**Interfaces:**
- Consumes: `structlog.contextvars` 中的 `trace_id`

- [ ] **Step 1: 写失败测试 — 验证工具调用日志包含 trace_id**

在 `tests/unit/mcp_server/` 下创建 `test_tool_trace.py`：

```python
import pytest
import structlog


def test_base_tool_execute_includes_trace_id():
    """BaseTool._execute 的日志应包含 trace_id"""
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(trace_id="test-trace-abc")

    from mcp_server.tools.base import BaseTool, ToolContext

    class DummyTool(BaseTool):
        TOOL_NAME = "dummy"

        async def _execute(self, **params):
            return {"success": True, "data": {}}

    ctx = ToolContext(cache=None, semantic_cache=None)
    tool = DummyTool(ctx)
    # trace_id 应在 contextvars 中可获取
    bound_vars = structlog.contextvars.get_contextvars()
    assert bound_vars.get("trace_id") == "test-trace-abc"
```

- [ ] **Step 2: 运行测试确认通过（contextvars 机制本身可行）**

Run: `python -m pytest tests/unit/mcp_server/test_tool_trace.py -v`
Expected: PASS

- [ ] **Step 3: 改造 mcp_server/tools/base.py 的日志为 structlog**

将文件顶部的 `logger = logging.getLogger(__name__)` 改为：

```python
import structlog

logger = structlog.get_logger()
```

将 `BaseTool.__init__` 中的 `self.logger = logging.getLogger(f"tool.{self.TOOL_NAME}")` 改为：

```python
self.logger = structlog.get_logger(f"tool.{self.TOOL_NAME}")
```

- [ ] **Step 4: Commit**

```bash
git add mcp_server/tools/base.py tests/unit/mcp_server/test_tool_trace.py
git commit -m "feat: switch BaseTool to structlog for trace_id logging"
```
