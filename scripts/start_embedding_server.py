"""本地启动 Qwen3 Embedding 服务

用法:
    python scripts/start_embedding_server.py

环境变量:
    EMBEDDING_MODEL_PATH — 模型路径，默认 ./qwen_embedding_06/Qwen3-Embedding-0.6B-Q8_0.gguf（基于项目根目录）
    EMBEDDING_PORT       — 服务端口，默认 8651
    EMBEDDING_DIMENSION  — 输出维度，默认 1024（取自 mfgbrain.semantic_cache 配置，
                           与 semantic_cache 表 vector 维度保持一致；本脚本不再使用
                           EMBEDDING_DIM 变量，dim 直接来自 get_semantic_cache_config().dimension）
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn
from fastapi import FastAPI
from pydantic import BaseModel

from mfgbrain.semantic_cache import get_semantic_cache_config
from mfgbrain.semantic_cache.embedder import LlamaCppEmbedder


app = FastAPI(
    title="Qwen3 Embedding Server",
    lifespan=None,
)

_embedder: Optional[LlamaCppEmbedder] = None


def _get_embedder() -> LlamaCppEmbedder:
    """惰性初始化 Embedder（技能指导：模块级初始化阻塞启动，应在运行时惰性加载）"""
    global _embedder
    if _embedder is None:
        cfg = get_semantic_cache_config()
        _embedder = LlamaCppEmbedder(
            model_path=cfg.model_path,
            dim=cfg.dimension,
        )
    return _embedder


class EmbeddingRequest(BaseModel):
    content: str


@app.get("/health")
async def health():
    e = _get_embedder()
    return {"status": "ok", "model": e.model_path, "dim": e.dim}


@app.post("/embedding")
async def embedding(req: EmbeddingRequest):
    e = _get_embedder()
    vec = await e.encode(req.content)
    return {"embedding": vec}


if __name__ == "__main__":
    port = int(os.getenv("EMBEDDING_PORT", "8651"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
