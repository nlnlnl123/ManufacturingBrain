"""语义缓存配置"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path


# 项目根目录：当前文件位于 mfgbrain/semantic_cache/config.py
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL_PATH = PROJECT_ROOT / "qwen_embedding_06" / "Qwen3-Embedding-0.6B-Q8_0.gguf"


@dataclass
class SemanticCacheConfig:
    enabled: bool = True
    provider: str = "llama_server"  # llama_server | llama_cpp
    base_url: str = "http://localhost:8651"
    model_path: str = str(DEFAULT_MODEL_PATH)
    dimension: int = 1024
    answer_threshold: float = 0.83
    tool_threshold: float = 0.80

    # TTL 策略（秒）：tool_result 用于 L2 Redis 精准缓存与 L3 Redis 语义缓存的写回；answer 用于 L3 语义层回答缓存
    answer_ttl_seconds: int = 3600          # L3 语义层回答缓存默认 1 小时
    tool_result_ttl_seconds: int = 120      # L2/L3 工具结果缓存默认 2 分钟
    factual_answer_ttl_seconds: int = 86400 # 事实类问题可延长至 24 小时



def get_semantic_cache_config() -> SemanticCacheConfig:
    return SemanticCacheConfig(
        enabled=os.getenv("SEMANTIC_CACHE_ENABLED", "true").lower() == "true",
        provider=os.getenv("EMBEDDING_PROVIDER", "llama_server"),
        base_url=os.getenv("EMBEDDING_BASE_URL", "http://localhost:8651"),
        model_path=os.getenv("EMBEDDING_MODEL_PATH", str(DEFAULT_MODEL_PATH)),
        dimension=int(os.getenv("EMBEDDING_DIMENSION", "1024")),
        answer_threshold=float(os.getenv("SEMANTIC_CACHE_ANSWER_THRESHOLD", "0.85")),
        tool_threshold=float(os.getenv("SEMANTIC_CACHE_TOOL_THRESHOLD", "0.82")),
        answer_ttl_seconds=int(os.getenv("SEMANTIC_CACHE_ANSWER_TTL", "3600")),
        tool_result_ttl_seconds=int(os.getenv("SEMANTIC_CACHE_TOOL_TTL", "120")),
        factual_answer_ttl_seconds=int(os.getenv("SEMANTIC_CACHE_FACTUAL_TTL", "86400")),
    )
