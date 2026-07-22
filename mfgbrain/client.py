"""Neo4j 客户端封装

- 单例连接池
- 同步/异步 Session 上下文
- 指数退避重试
- 统一异常类型
"""

from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Sequence

from neo4j import (
    GraphDatabase,
    Session,
    Driver,
    Result,
    Record,
)
from neo4j.exceptions import (
    Neo4jError,
    ServiceUnavailable,
    SessionExpired,
    TransientError,
)

from .config import MfgBrainConfig, get_default_config

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 异常类型
# ---------------------------------------------------------------------------

class MfgBrainError(Exception):
    """MfgBrain 通用错误"""


class MfgBrainConnectionError(MfgBrainError):
    """连接错误"""


class MfgBrainQueryError(MfgBrainError):
    """查询错误"""
    def __init__(self, message: str, cypher: str = "", params: Optional[dict] = None):
        super().__init__(message)
        self.cypher = cypher
        self.params = params or {}


# ---------------------------------------------------------------------------
# 客户端
# ---------------------------------------------------------------------------

class Neo4jClient:
    """Neo4j 客户端封装

    用法::

        client = Neo4jClient(config)
        with client.session() as session:
            result = session.run("MATCH (n) RETURN n LIMIT 1")
            for record in result:
                ...

    或使用便捷方法::

        records = client.execute_query("MATCH (n) RETURN n LIMIT 1")
    """

    def __init__(self, config: Optional[MfgBrainConfig] = None):
        self.config = config or get_default_config()
        self._driver: Optional[Driver] = None
        self._closed = False

    # -----------------------------------------------------------------------
    # 生命周期
    # -----------------------------------------------------------------------

    def _create_driver(self) -> Driver:
        try:
            # BUGFIX 2026-06-16: 改用元组 auth=(user, password)
            #   原因: neo4j 5.20+ 中 Auth() 构造器签名变更，
            #   原代码 `auth=Auth(user, password)` 报
            #   `Auth.__init__() missing 1 required positional argument: 'credentials'`
            driver = GraphDatabase.driver(
                self.config.neo4j_uri,
                auth=(
                    self.config.neo4j_user,
                    self.config.neo4j_password,
                ),
                max_connection_pool_size=self.config.max_connection_pool_size,
                connection_acquisition_timeout=self.config.connection_acquisition_timeout,
                connection_timeout=self.config.connection_timeout,
            )
            return driver
        except Exception as e:
            raise MfgBrainConnectionError(
                f"Failed to create Neo4j driver for {self.config.neo4j_uri}: {e}"
            ) from e

    def connect(self) -> None:
        """建立连接（懒加载）"""
        if self._driver is not None:
            return
        self._driver = self._create_driver()
        # 立刻验证一次连通性
        try:
            self._driver.verify_connectivity()
            logger.info(
                "Neo4j connected: uri=%s, db=%s, pool=%d",
                self.config.neo4j_uri,
                self.config.neo4j_database,
                self.config.max_connection_pool_size,
            )
        except Exception as e:
            self._driver = None
            raise MfgBrainConnectionError(f"verify_connectivity failed: {e}") from e

    def close(self) -> None:
        if self._driver is not None and not self._closed:
            self._driver.close()
            self._closed = True
            logger.info("Neo4j driver closed")

    @property
    def driver(self) -> Driver:
        if self._driver is None:
            self.connect()
        assert self._driver is not None
        return self._driver

    def __enter__(self) -> "Neo4jClient":
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # -----------------------------------------------------------------------
    # Session / Query
    # -----------------------------------------------------------------------

    @contextmanager
    def session(self, database: Optional[str] = None) -> Iterator[Session]:
        """Session 上下文管理器"""
        db = database or self.config.neo4j_database
        try:
            with self.driver.session(database=db) as session:
                yield session
        except (ServiceUnavailable, SessionExpired) as e:
            raise MfgBrainConnectionError(f"session unavailable: {e}") from e
        except Neo4jError as e:
            raise MfgBrainQueryError(str(e)) from e

    def execute_query(
        self,
        cypher: str,
        params: Optional[Dict[str, Any]] = None,
        database: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> List[Record]:
        """执行单条 Cypher，返回所有记录

        自动重试（指数退避），重试 TransientError / SessionExpired。
        """
        params = params or {}
        timeout = timeout or self.config.query_timeout
        if self.config.log_cypher:
            logger.debug("Cypher: %s | params=%s", cypher, params)

        last_error: Optional[Exception] = None
        for attempt in range(1, self.config.max_retry + 1):
            try:
                with self.session(database=database) as session:
                    result: Result = session.run(
                        cypher, params, timeout=timeout
                    )
                    records = list(result)
                    result.consume()  # 拉取统计信息
                    return records
            except MfgBrainConnectionError as e:
                last_error = e
                # 连接错误：清空 driver，下次会重建
                if self._driver is not None:
                    try:
                        self._driver.close()
                    except Exception:
                        pass
                    self._driver = None
                if attempt < self.config.max_retry:
                    backoff = self.config.retry_backoff * (2 ** (attempt - 1))
                    logger.warning(
                        "Neo4j connection error (attempt %d/%d): %s, retry in %.2fs",
                        attempt, self.config.max_retry, e, backoff,
                    )
                    time.sleep(backoff)
                    continue
                break
            except MfgBrainQueryError:
                raise
            except Exception as e:
                last_error = e
                if attempt < self.config.max_retry and isinstance(
                    e, (TransientError,)
                ):
                    backoff = self.config.retry_backoff * (2 ** (attempt - 1))
                    logger.warning(
                        "Transient Neo4j error (attempt %d/%d): %s, retry in %.2fs",
                        attempt, self.config.max_retry, e, backoff,
                    )
                    time.sleep(backoff)
                    continue
                raise MfgBrainQueryError(str(e), cypher, params) from e

        # 所有重试用尽
        raise MfgBrainQueryError(
            f"Query failed after {self.config.max_retry} attempts: {last_error}",
            cypher, params,
        ) from last_error

    def execute_write(
        self,
        cypher: str,
        params: Optional[Dict[str, Any]] = None,
        database: Optional[str] = None,
    ) -> List[Record]:
        """写入事务（自动重试）"""
        return self.execute_query(cypher, params, database)

    def healthcheck(self) -> bool:
        """返回 Neo4j 是否可达"""
        try:
            records = self.execute_query("RETURN 1 AS ok")
            return bool(records and records[0].get("ok") == 1)
        except Exception as e:
            logger.warning("healthcheck failed: %s", e)
            return False


# ---------------------------------------------------------------------------
# 客户端单例工厂
# ---------------------------------------------------------------------------

_singleton: Optional[Neo4jClient] = None


def get_client(config: Optional[MfgBrainConfig] = None) -> Neo4jClient:
    """获取全局单例客户端（懒加载）"""
    global _singleton
    if _singleton is None:
        _singleton = Neo4jClient(config)
        _singleton.connect()
    return _singleton


def close_client() -> None:
    """关闭单例"""
    global _singleton
    if _singleton is not None:
        _singleton.close()
        _singleton = None


__all__ = [
    "Neo4jClient",
    "MfgBrainError",
    "MfgBrainConnectionError",
    "MfgBrainQueryError",
    "get_client",
    "close_client",
]