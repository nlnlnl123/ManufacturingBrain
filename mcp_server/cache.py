"""Redis 缓存层

为 MCP 工具提供透明的响应缓存，降低下游数据源压力。

特性：
- JSON 序列化 / 反序列化
- 按工具类型设置独立 TTL
- 支持缓存失效（按前缀批量删除）
- Redis 不可用时静默降级（pass-through）
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


class CacheError(Exception):
    """缓存层异常"""


class RedisCache:
    """Redis 缓存包装器

    如果 Redis 不可用或 ``enabled=False``，所有 get 返回 None，
    set 静默跳过——保证不阻断业务。
    """

    def __init__(
        self,
        host: str = "localhost",
        port: int = 6379,
        db: int = 0,
        password: Optional[str] = None,
        enabled: bool = True,
        key_prefix: str = "mcp:",
        max_connections: int = 50,
        socket_connect_timeout: float = 3.0,
        socket_timeout: float = 3.0,
    ):
        self.host = host
        self.port = port
        self.db = db
        self.password = password
        self.enabled = enabled
        self.key_prefix = key_prefix
        self.max_connections = max_connections
        self.socket_connect_timeout = socket_connect_timeout
        self.socket_timeout = socket_timeout
        self._client: Any = None
        self._connected = False
        self._stats: Dict[str, int] = {"hits": 0, "misses": 0, "errors": 0}
        self._stats_lock = threading.Lock()
        self._client_lock = threading.Lock()

    # ------------------------------------------------------------------
    # 连接管理
    # ------------------------------------------------------------------

    def _ensure_client(self) -> Any:
        """延迟创建带连接池的 redis 客户端（线程安全的只创建一次）"""
        if self._client is None:
            with self._client_lock:
                if self._client is None:
                    try:
                        import redis as redis_lib
                        pool = redis_lib.ConnectionPool(
                            host=self.host,
                            port=self.port,
                            db=self.db,
                            password=self.password,
                            max_connections=self.max_connections,
                            socket_connect_timeout=self.socket_connect_timeout,
                            socket_timeout=self.socket_timeout,
                            decode_responses=True,
                            retry_on_timeout=True,
                        )
                        self._client = redis_lib.Redis(connection_pool=pool)
                        # 验证连通性
                        self._client.ping()
                        self._connected = True
                        logger.info("Redis connected: %s:%s db=%s (pool=%s)",
                                    self.host, self.port, self.db, self.max_connections)
                    except Exception as exc:
                        logger.warning("Redis unavailable (%s) — cache disabled", exc)
                        self._client = None
                        self._connected = False
        return self._client

    @property
    def is_connected(self) -> bool:
        if not self._connected:
            self._ensure_client()
        return self._connected

    # ------------------------------------------------------------------
    # 键构造
    # ------------------------------------------------------------------

    def _make_key(self, tool: str, params: Dict[str, Any]) -> str:
        """生成缓存键: ``mcp:<tool>:<hash>``

        使用 SHA-256 前 16 位（64 bit），避免 MD5 碰撞风险。
        """
        raw = json.dumps(params, sort_keys=True, default=str)
        h = hashlib.sha256(raw.encode()).hexdigest()[:16]
        return f"{self.key_prefix}{tool}:{h}"

    # ------------------------------------------------------------------
    # 核心操作
    # ------------------------------------------------------------------

    def get(self, tool: str, params: Dict[str, Any]) -> Optional[Any]:
        """从缓存获取（miss 返回 None）"""
        if not self.enabled:
            return None
        client = self._ensure_client()
        if client is None:
            return None
        key = self._make_key(tool, params)
        try:
            data = client.get(key)
            if data is not None:
                with self._stats_lock:
                    self._stats["hits"] += 1
                return json.loads(data)
            with self._stats_lock:
                self._stats["misses"] += 1
            return None
        except Exception as exc:
            with self._stats_lock:
                self._stats["errors"] += 1
            logger.debug("cache.get error: %s", exc)
            return None

    def set(
        self,
        tool: str,
        params: Dict[str, Any],
        value: Any,
        ttl: int = 120,
    ) -> None:
        """写入缓存（静默失败）"""
        if not self.enabled:
            return
        client = self._ensure_client()
        if client is None:
            return
        key = self._make_key(tool, params)
        try:
            serialized = json.dumps(value, default=str)
            client.setex(key, ttl, serialized)
        except Exception as exc:
            with self._stats_lock:
                self._stats["errors"] += 1
            logger.debug("cache.set error: %s", exc)

    def invalidate(self, tool: str) -> int:
        """按工具名前缀批量失效（使用 SCAN + UNLINK 分批删除）

        Returns:
            删除的键数量
        """
        client = self._ensure_client()
        if client is None:
            return 0
        pattern = f"{self.key_prefix}{tool}:*"
        return self._unlink_by_pattern(client, pattern)

    def flush_all(self) -> int:
        """清空全部 MCP 缓存（使用 SCAN + UNLINK 分批删除）"""
        client = self._ensure_client()
        if client is None:
            return 0
        pattern = f"{self.key_prefix}*"
        return self._unlink_by_pattern(client, pattern)

    @staticmethod
    def _unlink_by_pattern(client: Any, pattern: str, batch_size: int = 500) -> int:
        """通过 SCAN 扫描并按 batch_size 分批 UNLINK，避免阻塞 Redis。"""
        total = 0
        try:
            cursor = 0
            while True:
                cursor, keys = client.scan(cursor=cursor, match=pattern, count=batch_size)
                if keys:
                    # 单次 UNLINK 不超过 batch_size，防止命令过长
                    for i in range(0, len(keys), batch_size):
                        total += client.unlink(*keys[i : i + batch_size])
                if cursor == 0:
                    break
            return total
        except Exception as exc:
            logger.warning("cache._unlink_by_pattern error: %s", exc)
            return total

    # ------------------------------------------------------------------
    # 统计
    # ------------------------------------------------------------------

    def stats(self) -> Dict[str, int]:
        """缓存命中统计"""
        return dict(self._stats)

    def reset_stats(self) -> None:
        self._stats = {"hits": 0, "misses": 0, "errors": 0}

    def __repr__(self) -> str:
        return (
            f"<RedisCache host={self.host} port={self.port} "
            f"enabled={self.enabled} connected={self._connected}>"
        )


# ---------------------------------------------------------------------------
# 全局单例
# ---------------------------------------------------------------------------

_cache: Optional[RedisCache] = None


def get_cache() -> RedisCache:
    """获取全局缓存实例（延迟初始化）"""
    global _cache
    if _cache is None:
        from .config import get_default_config
        cfg = get_default_config()
        _cache = RedisCache(
            host=cfg.redis_host,
            port=cfg.redis_port,
            db=cfg.redis_db,
            password=cfg.redis_password,
            enabled=cfg.redis_enabled,
        )
    return _cache


def reset_cache() -> None:
    global _cache
    _cache = None
