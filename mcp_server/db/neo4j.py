"""Neo4j 连接池与查询封装

全局 Neo4j driver，延迟初始化，供所有图谱工具复用。
从 mfgbrain/client.py 提取核心逻辑。
"""

from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional

from neo4j import GraphDatabase, Driver, Session, Result, Record
from neo4j.exceptions import Neo4jError, ServiceUnavailable, SessionExpired, TransientError

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

_NEO4J_CONFIG: Dict[str, Any] = {}


def _load_config() -> Dict[str, Any]:
    global _NEO4J_CONFIG
    if not _NEO4J_CONFIG:
        _NEO4J_CONFIG = {
            "uri": os.getenv("NEO4J_URI", "bolt://localhost:7687"),
            "user": os.getenv("NEO4J_USER", "neo4j"),
            "password": os.getenv("NEO4J_PASSWORD", "devpassword"),
            "database": os.getenv("NEO4J_DATABASE", "neo4j"),
            "max_pool_size": int(os.getenv("NEO4J_MAX_POOL_SIZE", "50")),
            "connection_timeout": float(os.getenv("NEO4J_CONNECTION_TIMEOUT", "30.0")),
        }
    return _NEO4J_CONFIG


# ---------------------------------------------------------------------------
# Driver 单例
# ---------------------------------------------------------------------------

_driver: Optional[Driver] = None
_driver_lock = threading.Lock()
_driver_needs_reset = False


def get_driver() -> Driver:
    """获取或创建 Neo4j driver（线程安全的延迟初始化）"""
    global _driver, _driver_needs_reset
    if _driver is None or _driver_needs_reset:
        with _driver_lock:
            if _driver is None or _driver_needs_reset:
                if _driver is not None:
                    try:
                        _driver.close()
                    except Exception:
                        pass
                cfg = _load_config()
                _driver = GraphDatabase.driver(
                    cfg["uri"],
                    auth=(cfg["user"], cfg["password"]),
                    max_connection_pool_size=cfg["max_pool_size"],
                    connection_timeout=cfg["connection_timeout"],
                )
                _driver.verify_connectivity()
                _driver_needs_reset = False
                logger.info("Neo4j driver created: %s", cfg["uri"])
    return _driver


def close_driver() -> None:
    """关闭 driver"""
    global _driver
    if _driver is not None:
        _driver.close()
        _driver = None


# ---------------------------------------------------------------------------
# Session 上下文
# ---------------------------------------------------------------------------

@contextmanager
def session(database: Optional[str] = None) -> Iterator[Session]:
    """Session 上下文管理器"""
    cfg = _load_config()
    db = database or cfg["database"]
    driver = get_driver()
    try:
        with driver.session(database=db) as s:
            yield s
    except (ServiceUnavailable, SessionExpired) as e:
        raise ConnectionError(f"Neo4j session unavailable: {e}") from e


# ---------------------------------------------------------------------------
# 查询接口
# ---------------------------------------------------------------------------

def query(cypher: str, params: Optional[Dict[str, Any]] = None,
          max_retries: int = 3, backoff: float = 1.0) -> List[Dict[str, Any]]:
    """执行 Cypher READ 查询，返回字典列表

    自动重试 TransientError / 连接错误。
    """
    params = params or {}
    last_error: Optional[Exception] = None

    for attempt in range(1, max_retries + 1):
        try:
            with session() as s:
                result: Result = s.run(cypher, params)
                records = list(result)
                result.consume()
                return [_record_to_dict(r) for r in records]
        except ConnectionError as e:
            last_error = e
            global _driver_needs_reset
            _driver_needs_reset = True
            if attempt < max_retries:
                wait = backoff * (2 ** (attempt - 1))
                logger.warning("Neo4j connection error (attempt %d/%d): %s, retry in %.1fs",
                               attempt, max_retries, e, wait)
                time.sleep(wait)
                continue
        except TransientError as e:
            last_error = e
            if attempt < max_retries:
                wait = backoff * (2 ** (attempt - 1))
                logger.warning("Neo4j transient error (attempt %d/%d): %s, retry in %.1fs",
                               attempt, max_retries, e, wait)
                time.sleep(wait)
                continue
        except Neo4jError as e:
            raise RuntimeError(f"Neo4j query error: {e}") from e

    raise RuntimeError(f"Neo4j query failed after {max_retries} attempts: {last_error}") from last_error


def execute(cypher: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """执行 Cypher WRITE 查询，返回结果"""
    params = params or {}
    last_error: Optional[Exception] = None
    cfg = _load_config()
    db = cfg["database"]

    for attempt in range(1, 4):
        try:
            with session(db) as s:
                result: Result = s.run(cypher, params)
                records = list(result)
                result.consume()
                return [_record_to_dict(r) for r in records]
        except ConnectionError as e:
            last_error = e
            global _driver_needs_reset
            _driver_needs_reset = True
            if attempt < 3:
                wait = 1.0 * (2 ** (attempt - 1))
                logger.warning("Neo4j write connection error (attempt %d/%d): %s, retry in %.1fs",
                               attempt, 3, e, wait)
                time.sleep(wait)
                continue
        except TransientError as e:
            last_error = e
            if attempt < 3:
                wait = 1.0 * (2 ** (attempt - 1))
                logger.warning("Neo4j write transient error (attempt %d/%d): %s, retry in %.1fs",
                               attempt, 3, e, wait)
                time.sleep(wait)
                continue
        except Neo4jError as e:
            raise RuntimeError(f"Neo4j write error: {e}") from e

    raise RuntimeError(f"Neo4j write failed after 3 attempts: {last_error}") from last_error


def query_one(cypher: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """执行查询，返回单条记录或 None"""
    rows = query(cypher, params)
    return rows[0] if rows else None


# ---------------------------------------------------------------------------
# 内部辅助
# ---------------------------------------------------------------------------

def _record_to_dict(record: Record) -> Dict[str, Any]:
    """将 neo4j Record 转普通 dict"""
    from datetime import date, datetime
    out: Dict[str, Any] = {}
    for k in record.keys():
        v = record[k]
        if hasattr(v, "items"):  # Node / Relationship
            out[k] = dict(v)
        elif isinstance(v, list):
            out[k] = [
                _coerce_value(x) if not hasattr(x, "items") else dict(x)
                for x in v
            ]
        else:
            out[k] = _coerce_value(v)
    return out


def _coerce_value(v: Any) -> Any:
    """将 date/datetime 转 ISO 字符串"""
    from datetime import date, datetime
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    return v
