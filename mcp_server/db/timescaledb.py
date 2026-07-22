"""TimescaleDB 连接池与查询封装

全局 psycopg2 连接池，延迟初始化，供所有 MES 工具复用。
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Any, Dict, List, Optional

import psycopg2
import psycopg2.extras
import psycopg2.pool

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 配置（从环境变量加载）
# ---------------------------------------------------------------------------

_DB_CONFIG: Dict[str, Any] = {}


def _load_config() -> Dict[str, Any]:
    global _DB_CONFIG
    if not _DB_CONFIG:
        _DB_CONFIG = {
            "host": os.getenv("TIMESCALEDB_HOST", "localhost"),
            "port": int(os.getenv("TIMESCALEDB_PORT", "5432")),
            "database": os.getenv("TIMESCALEDB_DB", "manufacturing"),
            "user": os.getenv("TIMESCALEDB_USER", "postgres"),
            "password": os.getenv("TIMESCALEDB_PASSWORD", "devpassword"),
        }
    return _DB_CONFIG


# ---------------------------------------------------------------------------
# 连接池
# ---------------------------------------------------------------------------

_pool: Optional[psycopg2.pool.ThreadedConnectionPool] = None
_pool_lock = threading.Lock()


def get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    """获取或创建连接池（线程安全的延迟初始化，min=2, max=10）"""
    global _pool
    if _pool is None or _pool.closed:
        with _pool_lock:
            if _pool is None or _pool.closed:
                cfg = _load_config()
                _pool = psycopg2.pool.ThreadedConnectionPool(
                    minconn=2, maxconn=10, **cfg
                )
                logger.info("TimescaleDB connection pool created: %s:%d/%s",
                             cfg["host"], cfg["port"], cfg["database"])
    return _pool


def close_pool() -> None:
    """关闭连接池"""
    global _pool
    if _pool is not None and not _pool.closed:
        _pool.closeall()
        _pool = None


# ---------------------------------------------------------------------------
# 查询接口
# ---------------------------------------------------------------------------

def query(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    """执行 SELECT 查询，返回字典列表"""
    pool = get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]
    finally:
        pool.putconn(conn)


def execute(sql: str, params: tuple = ()) -> None:
    """执行 INSERT/UPDATE/DELETE，自动提交"""
    pool = get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


def query_one(sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
    """执行查询，返回单条记录或 None"""
    # 如果 SQL 中未包含 LIMIT，自动追加 LIMIT 1 避免传输大量数据
    stripped = sql.strip().lower()
    if "limit" not in stripped:
        sql = f"{sql.rstrip(';')} LIMIT 1"
    rows = query(sql, params)
    return rows[0] if rows else None


def query_count(sql: str, params: tuple = ()) -> int:
    """执行 COUNT 查询，返回整数"""
    row = query_one(sql, params)
    if row:
        return int(list(row.values())[0])
    return 0
