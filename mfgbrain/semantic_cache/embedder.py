"""Embedding 服务封装（含 LRU 哈希缓存）"""

from __future__ import annotations

import hashlib
import logging
from abc import ABC, abstractmethod
from collections import OrderedDict
from typing import List

import httpx

logger = logging.getLogger(__name__)


INSTRUCTION_QUERY = (
    "Given a user question about manufacturing equipment diagnosis, "
    "retrieve semantically similar questions."
)

INSTRUCTION_DOC = (
    "Represent this manufacturing equipment question for retrieval."
)


class Embedder(ABC):
    @abstractmethod
    async def encode(self, text: str, instruction: str = "") -> List[float]:
        """返回归一化后的 embedding 向量"""
        ...


class LlamaServerEmbedder(Embedder):
    """调用 llama-server OpenAI 兼容 /v1/embeddings 接口"""

    def __init__(self, base_url: str = "http://localhost:8651", dim: int = 384):
        self.base_url = base_url.rstrip("/")
        self.dim = dim
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=30.0)

    async def encode(self, text: str, instruction: str = "") -> List[float]:
        payload = text
        if instruction:
            payload = f"{instruction}\n{text}"
        try:
            resp = await self._client.post(
                "/v1/embeddings",
                json={"input": payload, "model": "qwen3-embedding-0.6b"},
            )
            resp.raise_for_status()
            data = resp.json()
            # OpenAI 格式: {"data": [{"embedding": [...]}]}
            if isinstance(data, dict) and "data" in data:
                vec = data["data"][0].get("embedding", [])
            elif isinstance(data, list):
                vec = data[0].get("embedding", [])
            else:
                vec = data.get("embedding", [])
            # llama-server 可能返回 [batch_size, dim] 或 [dim]
            if isinstance(vec, list) and vec and isinstance(vec[0], list):
                vec = vec[0]
            return vec[: self.dim]
        except Exception as exc:
            logger.warning("llama-server embedding failed: %s", exc)
            raise

    async def close(self) -> None:
        await self._client.aclose()


class LlamaCppEmbedder(Embedder):
    """本地 llama-cpp-python 封装"""

    def __init__(self, model_path: str, dim: int = 384):
        self.model_path = model_path
        self.dim = dim
        self._model = None

    def _ensure_model(self):
        if self._model is None:
            from llama_cpp import Llama

            self._model = Llama(
                model_path=self.model_path,
                embedding=True,
                verbose=False,
                n_ctx=8192,
            )
        return self._model

    async def encode(self, text: str, instruction: str = "") -> List[float]:
        payload = text
        if instruction:
            payload = f"{instruction}\n{text}"
        try:
            model = self._ensure_model()
            result = model.create_embedding(payload)
            vec = result["data"][0]["embedding"]
            return vec[: self.dim]
        except Exception as exc:
            logger.warning("llama-cpp embedding failed: %s", exc)
            raise


class CachedEmbedder(Embedder):
    """带 LRU 哈希缓存的 Embedder 包装器

    同一文本（如 system prompt / 重复问题）的 embedding 只在首次调 llama-server，
    后续直接从内存 OrderedDict 返回，省 HTTP 往返 + GPU 计算。

    用 LRU 而非 FIFO 淘汰，确保高频文本（如 question_normalize 后的标准化问题）
    不会被低频查询挤出缓存。
    """

    def __init__(self, inner: Embedder, max_size: int = 1024):
        self._inner = inner
        self._cache: OrderedDict[str, list[float]] = OrderedDict()
        self._max_size = max_size

    @staticmethod
    def _key(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    async def encode(self, text: str, instruction: str = "") -> List[float]:
        key = self._key(f"{instruction}\n{text}" if instruction else text)
        if key in self._cache:
            self._cache.move_to_end(key)  # LRU: 标记热用
            return self._cache[key]
        vec = await self._inner.encode(text, instruction)
        if len(self._cache) >= self._max_size:
            self._cache.popitem(last=False)  # LRU: 淘汰最冷
        self._cache[key] = vec
        return vec

    async def close(self) -> None:
        if hasattr(self._inner, "close"):
            await self._inner.close()


_embedder: Embedder | None = None


def get_embedder(cfg=None) -> Embedder:
    global _embedder
    if _embedder is None:
        from .config import get_semantic_cache_config

        cfg = cfg or get_semantic_cache_config()
        if cfg.provider == "llama_server":
            _raw = LlamaServerEmbedder(cfg.base_url, cfg.dimension)
        elif cfg.provider == "llama_cpp":
            _raw = LlamaCppEmbedder(cfg.model_path, cfg.dimension)
        else:
            raise ValueError(f"Unknown embedding provider: {cfg.provider}")
        _embedder = CachedEmbedder(_raw)
    return _embedder


def reset_embedder() -> None:
    global _embedder
    _embedder = None
