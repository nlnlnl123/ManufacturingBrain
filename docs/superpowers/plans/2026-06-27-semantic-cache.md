# 语义缓存实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 Hermes + MfgBrain 制造业智能决策助手中实现基于本地 Qwen3 Embedding 和 pgvector 的三级语义缓存（L1 精确 + L2 工具语义 + L3 回答语义），并验证 token 消耗降低效果。

**Architecture:** 以独立 Embedding 服务生成 1024 维向量，pgvector 存储语义缓存条目；L3 缓存拦截在 Hermes Agent 入口，L2 缓存扩展在 `BaseTool.execute()` 精确缓存之后；所有缓存层均支持静默降级。

**Tech Stack:** Python 3.11, FastAPI, Redis, PostgreSQL/TimescaleDB + pgvector, llama-cpp-python / llama-server, Qwen3-Embedding-0.6B-GGUF.

## Global Constraints

- 向量维度：`1024`（可通过 `EMBEDDING_DIMENSION` 调整）
- L3 回答缓存相似度阈值：`0.85`
- L2 工具缓存相似度阈值：`0.82`
- Embedding 模型路径：`D:\6月项目\qwen_embedding_06\Qwen3-Embedding-0.6B-Q8_0.gguf`（开发）或容器内 `/models/qwen_embedding_06/...`
- 缓存故障必须静默降级，不影响主链路。
- 所有新代码必须附带单元测试，全量测试通过后方可提交。
- 对比实验使用 10 条用例：4 条同义改写、3 条相似设备/症状、3 条全新问题。

---

## File Structure

```text
mfgbrain/
  semantic_cache/
    __init__.py
    config.py           # 语义缓存配置（从环境变量加载）
    embedder.py         # Embedding 服务抽象 + llama-cpp / llama-server 实现
    store.py            # pgvector 读写封装
    models.py           # 缓存条目数据模型
    metrics.py          # Prometheus 指标
    utils.py            # 元数据提取（equipment_id / scenario）

hermes/
  web_adapter.py        # 修改：接入 L3 回答语义缓存

mcp_server/
  tools/
    base.py             # 修改：ToolContext 和 execute() 接入 L2 工具语义缓存

docker-compose.dev.yml  # 修改：增加 embedding 服务 / pgvector 确认

scripts/
  compare_cache_baseline.py   # Baseline vs Semantic Cache 对比脚本

tests/
  unit/mfgbrain/semantic_cache/    # 新增单元测试
    test_embedder.py
    test_store.py
    test_utils.py
  integration/test_semantic_cache.py   # 新增集成测试
```

---

## Task 1: pgvector 扩展与缓存表结构

**Files:**
- Create: `init-scripts/timescaledb/03-pgvector.sql`
- Modify: `docker-compose.dev.yml`
- Test: `tests/integration/test_semantic_cache.py`

**Interfaces:**
- Consumes: 现有 TimescaleDB 容器
- Produces: `semantic_cache_answers` 和 `semantic_cache_tool_results` 表，pgvector 扩展已启用

- [ ] **Step 1: 编写 pgvector 初始化 SQL**

Create `init-scripts/timescaledb/03-pgvector.sql`:

```sql
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS semantic_cache_answers (
    id SERIAL PRIMARY KEY,
    question TEXT NOT NULL,
    question_embedding vector(1024),
    answer TEXT NOT NULL,
    equipment_id VARCHAR(50),
    scenario VARCHAR(50),
    source VARCHAR(50) DEFAULT 'agent',
    similarity_threshold FLOAT DEFAULT 0.85,
    hit_count INT DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    expires_at TIMESTAMPTZ,
    last_hit_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_semantic_cache_answers_vec
    ON semantic_cache_answers
    USING ivfflat (question_embedding vector_cosine_ops)
    WITH (lists = 100);

CREATE INDEX IF NOT EXISTS idx_semantic_cache_answers_meta
    ON semantic_cache_answers (equipment_id, scenario, expires_at);

CREATE TABLE IF NOT EXISTS semantic_cache_tool_results (
    id SERIAL PRIMARY KEY,
    tool_name VARCHAR(100) NOT NULL,
    params JSONB NOT NULL,
    params_embedding vector (1024),
    result JSONB NOT NULL,
    ttl_seconds INT DEFAULT 120,
    hit_count INT DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    expires_at TIMESTAMPTZ,
    last_hit_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_semantic_cache_tool_results_vec
    ON semantic_cache_tool_results
    USING ivfflat (params_embedding vector_cosine_ops)
    WITH (lists = 100);

CREATE INDEX IF NOT EXISTS idx_semantic_cache_tool_results_meta
    ON semantic_cache_tool_results (tool_name, expires_at);
```

- [ ] **Step 2: 确认 TimescaleDB 镜像能加载 pgvector，并增加 embedding 服务**

Modify `docker-compose.dev.yml`：

```yaml
  timescaledb:
    image: timescale/timescaledb:latest-pg15
    container_name: timescaledb-dev
    volumes:
      - ./init-scripts/timescaledb:/docker-entrypoint-initdb.d:ro
      - timescaledb-data:/var/lib/postgresql/data
    # ... 保留其他配置

  embedding:
    image: 6-embedding:latest
    container_name: embedding-dev
    build:
      context: .
      dockerfile: Dockerfile.embedding
    ports:
      - "127.0.0.1:8651:8651"
    volumes:
      - D:\6月项目\qwen_embedding_06:/models/qwen_embedding_06:ro
    environment:
      - MODEL_PATH=/models/qwen_embedding_06/Qwen3-Embedding-0.6B-Q8_0.gguf
      - PORT=8651
    command: >
      llama-server
      -m /models/qwen_embedding_06/Qwen3-Embedding-0.6B-Q8_0.gguf
      --embedding
      --pooling last
      -ub 8192
      --host 0.0.0.0
      --port 8651
```

> 注：如果官方 TimescaleDB 镜像未预装 pgvector，需构建自定义镜像（参见设计文档 4.1）。本任务先假设通过 `03-pgvector.sql` 中的 `CREATE EXTENSION` 可成功加载。
> `Dockerfile.embedding` 在 Task 2 中创建。

- [ ] **Step 3: 重启 TimescaleDB 容器并验证扩展**

Run:

```bash
cd "d:\6月项目"
docker restart timescaledb-dev
Start-Sleep -Seconds 10
docker exec timescaledb-dev psql -U postgres -d manufacturing -c "SELECT * FROM pg_extension WHERE extname = 'vector';"
```

Expected: 返回一行，`extname = vector`。

- [ ] **Step 4: 验证表已创建**

Run:

```bash
docker exec timescaledb-dev psql -U postgres -d manufacturing -c "\dt semantic_cache_*"
```

Expected: 显示 `semantic_cache_answers` 和 `semantic_cache_tool_results`。

- [ ] **Step 5: 编写集成测试骨架**

Create `tests/integration/test_semantic_cache.py`:

```python
import pytest
import psycopg2


@pytest.mark.integration
class TestSemanticCacheSchema:
    def test_pgvector_extension_exists(self):
        conn = psycopg2.connect(
            host="localhost", port=5432, user="postgres",
            password="devpassword", dbname="manufacturing",
        )
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        assert cur.fetchone() is not None
        cur.close()
        conn.close()

    def test_answer_cache_table_exists(self):
        conn = psycopg2.connect(
            host="localhost", port=5432, user="postgres",
            password="devpassword", dbname="manufacturing",
        )
        cur = conn.cursor()
        cur.execute("""
            SELECT 1 FROM information_schema.tables
            WHERE table_schema = 'public' AND table_name = 'semantic_cache_answers'
        """)
        assert cur.fetchone() is not None
        cur.close()
        conn.close()
```

- [ ] **Step 6: 运行集成测试**

Run:

```bash
cd "d:\6月项目"
pytest tests/integration/test_semantic_cache.py -v
```

Expected: 2 passed.

- [ ] **Step 7: 提交**

```bash
cd "d:\6月项目"
git add init-scripts/timescaledb/03-pgvector.sql docker-compose.dev.yml tests/integration/test_semantic_cache.py
git commit -m "feat(semantic-cache): add pgvector schema for semantic cache"
```

---

## Task 2: Embedding 服务封装

**Files:**
- Create: `mfgbrain/semantic_cache/__init__.py`
- Create: `mfgbrain/semantic_cache/config.py`
- Create: `mfgbrain/semantic_cache/embedder.py`
- Create: `mfgbrain/semantic_cache/models.py`
- Test: `tests/unit/mfgbrain/semantic_cache/test_embedder.py`

**Interfaces:**
- Consumes: 环境变量配置
- Produces: `Embedder` 抽象、`get_embedder()` 工厂函数、向量维度配置

- [ ] **Step 1: 创建模块初始化文件**

Create `mfgbrain/semantic_cache/__init__.py`:

```python
"""语义缓存模块"""

from .config import SemanticCacheConfig, get_semantic_cache_config
from .embedder import Embedder, get_embedder

__all__ = [
    "SemanticCacheConfig",
    "get_semantic_cache_config",
    "Embedder",
    "get_embedder",
]
```

- [ ] **Step 2: 编写配置类**

Create `mfgbrain/semantic_cache/config.py`:

```python
"""语义缓存配置"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass
class SemanticCacheConfig:
    enabled: bool = True
    provider: str = "llama_server"  # llama_server | llama_cpp
    base_url: str = "http://localhost:8651"
    model_path: str = r"D:\6月项目\qwen_embedding_06\Qwen3-Embedding-0.6B-Q8_0.gguf"
    dimension: int = 1024
    answer_threshold: float = 0.85
    tool_threshold: float = 0.82


def get_semantic_cache_config() -> SemanticCacheConfig:
    return SemanticCacheConfig(
        enabled=os.getenv("SEMANTIC_CACHE_ENABLED", "true").lower() == "true",
        provider=os.getenv("EMBEDDING_PROVIDER", "llama_server"),
        base_url=os.getenv("EMBEDDING_BASE_URL", "http://localhost:8651"),
        model_path=os.getenv(
            "EMBEDDING_MODEL_PATH",
            r"D:\6月项目\qwen_embedding_06\Qwen3-Embedding-0.6B-Q8_0.gguf",
        ),
        dimension=int(os.getenv("EMBEDDING_DIMENSION", "1024")),
        answer_threshold=float(os.getenv("SEMANTIC_CACHE_ANSWER_THRESHOLD", "0.85")),
        tool_threshold=float(os.getenv("SEMANTIC_CACHE_TOOL_THRESHOLD", "0.82")),
    )
```

- [ ] **Step 3: 编写 Embedder 抽象与实现**

Create `mfgbrain/semantic_cache/embedder.py`:

```python
"""Embedding 服务封装"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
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
    """调用 llama-server /embedding 接口"""

    def __init__(self, base_url: str = "http://localhost:8651", dim: int = 1024):
        self.base_url = base_url.rstrip("/")
        self.dim = dim
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=30.0)

    async def encode(self, text: str, instruction: str = "") -> List[float]:
        payload = text
        if instruction:
            payload = f"{instruction}\n{text}"
        try:
            resp = await self._client.post(
                "/embedding",
                json={"content": payload},
            )
            resp.raise_for_status()
            data = resp.json()
            vec = data["embedding"]
            return vec[: self.dim]
        except Exception as exc:
            logger.warning("llama-server embedding failed: %s", exc)
            raise

    async def close(self) -> None:
        await self._client.aclose()


class LlamaCppEmbedder(Embedder):
    """本地 llama-cpp-python 封装"""

    def __init__(self, model_path: str, dim: int = 1024):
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


_embedder: Embedder | None = None


def get_embedder(cfg=None) -> Embedder:
    global _embedder
    if _embedder is None:
        from .config import get_semantic_cache_config
        cfg = cfg or get_semantic_cache_config()
        if cfg.provider == "llama_server":
            _embedder = LlamaServerEmbedder(cfg.base_url, cfg.dimension)
        elif cfg.provider == "llama_cpp":
            _embedder = LlamaCppEmbedder(cfg.model_path, cfg.dimension)
        else:
            raise ValueError(f"Unknown embedding provider: {cfg.provider}")
    return _embedder


def reset_embedder() -> None:
    global _embedder
    _embedder = None
```

- [ ] **Step 4: 创建 Embedding 服务 Dockerfile**

Create `Dockerfile.embedding`:

```dockerfile
FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libopenblas-dev \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir llama-cpp-python[server]==0.3.12

ENV MODEL_PATH=/models/qwen_embedding_06/Qwen3-Embedding-0.6B-Q8_0.gguf
ENV PORT=8651

EXPOSE 8651

CMD ["sh", "-c", "python -m llama_cpp.server --model ${MODEL_PATH} --embedding --pooling last --host 0.0.0.0 --port ${PORT}"]
```

> 注：`llama_cpp.server` 是否支持 `--embedding` 参数取决于版本；如不支持，改用 `llama-server` 二进制或自定义 entrypoint 脚本。

- [ ] **Step 5: 更新 requirements.txt**

Append to `requirements.txt`:

```text
# semantic cache
llama-cpp-python==0.3.12
httpx>=0.27.0
```

- [ ] **Step 6: 编写缓存条目数据模型**

Create `mfgbrain/semantic_cache/models.py`:

```python
"""语义缓存数据模型"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Optional


@dataclass
class CachedAnswer:
    id: int
    question: str
    answer: str
    equipment_id: Optional[str]
    scenario: Optional[str]
    similarity: float
    hit_count: int
    created_at: datetime
    expires_at: Optional[datetime]


@dataclass
class CachedToolResult:
    id: int
    tool_name: str
    params: Dict[str, Any]
    result: Dict[str, Any]
    similarity: float
    hit_count: int
    created_at: datetime
    expires_at: Optional[datetime]
```

- [ ] **Step 7: 编写单元测试**

Create `tests/unit/mfgbrain/semantic_cache/test_embedder.py`:

```python
import pytest

from mfgbrain.semantic_cache.embedder import LlamaServerEmbedder, LlamaCppEmbedder


def test_embedder_dimension():
    emb = LlamaServerEmbedder(base_url="http://localhost:8651", dim 1024)
    assert emb.dim == 1024


def test_llama_cpp_embedder_dimension():
    emb = LlamaCppEmbedder(model_path="/fake/path.gguf", dim 1024)
    assert emb.dim == 1024
```

- [ ] **Step 8: 运行单元测试**

Run:

```bash
cd "d:\6月项目"
pytest tests/unit/mfgbrain/semantic_cache/test_embedder.py -v
```

Expected: 2 passed.

- [ ] **Step 9: 提交**

```bash
cd "d:\6月项目"
git add mfgbrain/semantic_cache/ tests/unit/mfgbrain/semantic_cache/ Dockerfile.embedding requirements.txt
git commit -m "feat(semantic-cache): add embedding service abstraction"
```

---

## Task 3: pgvector 存储层

**Files:**
- Create: `mfgbrain/semantic_cache/store.py`
- Create: `mfgbrain/semantic_cache/utils.py`
- Test: `tests/unit/mfgbrain/semantic_cache/test_store.py`
- Test: `tests/unit/mfgbrain/semantic_cache/test_utils.py`

**Interfaces:**
- Consumes: `Embedder.encode()`, `psycopg2` / `asyncpg` 连接
- Produces: `SemanticCacheStore.get_answer()`, `set_answer()`, `get_tool_result()`, `set_tool_result()`, `invalidate()`

- [ ] **Step 1: 编写元数据提取工具**

Create `mfgbrain/semantic_cache/utils.py`:

```python
"""语义缓存辅助函数"""

from __future__ import annotations

import re
from typing import Optional


EQUIPMENT_ID_RE = re.compile(r"\b[A-Z]-\d{2}-\d{3}\b")


def extract_equipment_id(text: str) -> Optional[str]:
    match = EQUIPMENT_ID_RE.search(text)
    return match.group(0) if match else None


def infer_scenario(text: str) -> Optional[str]:
    lowered = text.lower()
    if any(k in lowered for k in ["温度", "高温", "过热", "temperature", "overheat"]):
        return "overheat"
    if any(k in lowered for k in ["振动", "震动", "vibration"]):
        return "vibration"
    if any(k in lowered for k in ["压力", "液压", "pressure"]):
        return "pressure"
    return None
```

- [ ] **Step 2: 编写存储层**

Create `mfgbrain/semantic_cache/store.py`:

```python
"""pgvector 语义缓存存储层"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import psycopg2
from psycopg2.extras import RealDictCursor

from .embedder import Embedder, INSTRUCTION_DOC, INSTRUCTION_QUERY
from .models import CachedAnswer, CachedToolResult

logger = logging.getLogger(__name__)


class SemanticCacheStore:
    def __init__(
        self,
        dsn: str,
        embedder: Embedder,
        answer_threshold: float = 0.85,
        tool_threshold: float = 0.82,
    ):
        self.dsn = dsn
        self.embedder = embedder
        self.answer_threshold = answer_threshold
        self.tool_threshold = tool_threshold

    def _conn(self):
        return psycopg2.connect(self.dsn)

    async def get_answer(
        self,
        question: str,
        equipment_id: Optional[str] = None,
        scenario: Optional[str] = None,
        top_k: int = 3,
    ) -> Optional[CachedAnswer]:
        try:
            embedding = await self.embedder.encode(question, INSTRUCTION_QUERY)
        except Exception:
            return None

        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT id, question, answer, equipment_id, scenario,
                           hit_count, created_at, expires_at,
                           1 - (question_embedding <=> %s::vector) AS similarity
                    FROM semantic_cache_answers
                    WHERE expires_at > NOW()
                      AND (%s::varchar IS NULL OR equipment_id = %s::varchar)
                      AND (%s::varchar IS NULL OR scenario = %s::varchar)
                    ORDER BY question_embedding <=> %s::vector
                    LIMIT %s
                    """,
                    (
                        json.dumps(embedding),
                        equipment_id, equipment_id,
                        scenario, scenario,
                        json.dumps(embedding),
                        top_k,
                    ),
                )
                rows = cur.fetchall()
                for row in rows:
                    if row["similarity"] >= self.answer_threshold:
                        if equipment_id and equipment_id not in row["answer"]:
                            continue
                        cur.execute(
                            "UPDATE semantic_cache_answers SET hit_count = hit_count + 1, last_hit_at = NOW() WHERE id = %s",
                            (row["id"],),
                        )
                        conn.commit()
                        return CachedAnswer(
                            id=row["id"],
                            question=row["question"],
                            answer=row["answer"],
                            equipment_id=row["equipment_id"],
                            scenario=row["scenario"],
                            similarity=row["similarity"],
                            hit_count=row["hit_count"] + 1,
                            created_at=row["created_at"],
                            expires_at=row["expires_at"],
                        )
                return None
        except Exception as exc:
            logger.warning("get_answer failed: %s", exc)
            return None
        finally:
            conn.close()

    async def set_answer(
        self,
        question: str,
        answer: str,
        equipment_id: Optional[str] = None,
        scenario: Optional[str] = None,
        ttl: timedelta = timedelta(hours=1),
    ) -> None:
        try:
            embedding = await self.embedder.encode(question, INSTRUCTION_DOC)
        except Exception:
            return

        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO semantic_cache_answers
                        (question, question_embedding, answer, equipment_id, scenario, expires_at)
                    VALUES (%s, %s::vector, %s, %s, %s, %s)
                    """,
                    (
                        question,
                        json.dumps(embedding),
                        answer,
                        equipment_id,
                        scenario,
                        datetime.now() + ttl,
                    ),
                )
                conn.commit()
        except Exception as exc:
            logger.warning("set_answer failed: %s", exc)
        finally:
            conn.close()

    async def get_tool_result(
        self,
        tool_name: str,
        params: Dict[str, Any],
        threshold: Optional[float] = None,
        top_k: int = 3,
    ) -> Optional[CachedToolResult]:
        threshold = threshold or self.tool_threshold
        params_text = json.dumps(params, sort_keys=True, default=str)
        try:
            embedding = await self.embedder.encode(params_text)
        except Exception:
            return None

        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT id, tool_name, params, result, hit_count,
                           created_at, expires_at,
                           1 - (params_embedding <=> %s::vector) AS similarity
                    FROM semantic_cache_tool_results
                    WHERE tool_name = %s AND expires_at > NOW()
                    ORDER BY params_embedding <=> %s::vector
                    LIMIT %s
                    """,
                    (json.dumps(embedding), tool_name, json.dumps(embedding), top_k),
                )
                rows = cur.fetchall()
                for row in rows:
                    if row["similarity"] >= threshold:
                        # 校验关键字段
                        cached_params = row["params"]
                        if params.get("equipment_id") != cached_params.get("equipment_id"):
                            continue
                        cur.execute(
                            "UPDATE semantic_cache_tool_results SET hit_count = hit_count + 1, last_hit_at = NOW() WHERE id = %s",
                            (row["id"],),
                        )
                        conn.commit()
                        return CachedToolResult(
                            id=row["id"],
                            tool_name=row["tool_name"],
                            params=row["params"],
                            result=row["result"],
                            similarity=row["similarity"],
                            hit_count=row["hit_count"] + 1,
                            created_at=row["created_at"],
                            expires_at=row["expires_at"],
                        )
                return None
        except Exception as exc:
            logger.warning("get_tool_result failed: %s", exc)
            return None
        finally:
            conn.close()

    async def set_tool_result(
        self,
        tool_name: str,
        params: Dict[str, Any],
        result: Dict[str, Any],
        ttl: timedelta = timedelta(seconds=120),
    ) -> None:
        params_text = json.dumps(params, sort_keys=True, default=str)
        try:
            embedding = await self.embedder.encode(params_text)
        except Exception:
            return

        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO semantic_cache_tool_results
                        (tool_name, params, params_embedding, result, ttl_seconds, expires_at)
                    VALUES (%s, %s, %s::vector, %s, %s, %s)
                    """,
                    (
                        tool_name,
                        json.dumps(params),
                        json.dumps(embedding),
                        json.dumps(result, default=str),
                        int(ttl.total_seconds()),
                        datetime.now() + ttl,
                    ),
                )
                conn.commit()
        except Exception as exc:
            logger.warning("set_tool_result failed: %s", exc)
        finally:
            conn.close()

    async def invalidate(
        self,
        scope: str,
        target: Optional[str] = None,
    ) -> None:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                if scope == "all":
                    cur.execute("DELETE FROM semantic_cache_answers")
                    cur.execute("DELETE FROM semantic_cache_tool_results")
                elif scope == "equipment":
                    cur.execute(
                        "DELETE FROM semantic_cache_answers WHERE equipment_id = %s",
                        (target,),
                    )
                    cur.execute(
                        "DELETE FROM semantic_cache_tool_results WHERE params->>'equipment_id' = %s",
                        (target,),
                    )
                elif scope == "scenario":
                    cur.execute(
                        "DELETE FROM semantic_cache_answers WHERE scenario = %s",
                        (target,),
                    )
                elif scope == "tool":
                    cur.execute(
                        "DELETE FROM semantic_cache_tool_results WHERE tool_name = %s",
                        (target,),
                    )
                conn.commit()
        except Exception as exc:
            logger.warning("invalidate failed: %s", exc)
        finally:
            conn.close()
```

- [ ] **Step 3: 编写 utils 测试**

Create `tests/unit/mfgbrain/semantic_cache/test_utils.py`:

```python
from mfgbrain.semantic_cache.utils import extract_equipment_id, infer_scenario


def test_extract_equipment_id():
    assert extract_equipment_id("A-03-001 温度异常") == "A-03-001"
    assert extract_equipment_id("设备状态正常") is None


def test_infer_scenario():
    assert infer_scenario("A-03-001 温度过高") == "overheat"
    assert infer_scenario("振动突增") == "vibration"
    assert infer_scenario("液压压力下降") == "pressure"
    assert infer_scenario("设备状态") is None
```

- [ ] **Step 4: 编写 store 测试（使用 mock embedder）**

Create `tests/unit/mfgbrain/semantic_cache/test_store.py`:

```python
import pytest

from mfgbrain.semantic_cache.embedder import Embedder
from mfgbrain.semantic_cache.store import SemanticCacheStore


class FakeEmbedder(Embedder):
    async def encode(self, text: str, instruction: str = "") -> list:
        # 简单 mock：按字符编码，保证相同文本相同向量
        vec = [float(ord(c)) / 255.0 for c in text[ 1024]]
        vec += [0.0] *  1024 - len(vec))
        return vec


@pytest.fixture
def fake_store():
    dsn = "postgresql://postgres:devpassword@localhost:5432/manufacturing"
    return SemanticCacheStore(dsn=dsn, embedder=FakeEmbedder(), answer_threshold=0.99, tool_threshold=0.99)


@pytest.mark.skip(reason="requires running TimescaleDB with pgvector")
def test_store_get_answer_not_found(fake_store):
    import asyncio
    result = asyncio.run(fake_store.get_answer("不存在的设备问题 XYZ-999"))
    assert result is None
```

- [ ] **Step 5: 运行 utils 测试**

Run:

```bash
cd "d:\6月项目"
pytest tests/unit/mfgbrain/semantic_cache/test_utils.py -v
```

Expected: 4 passed.

- [ ] **Step 6: 提交**

```bash
cd "d:\6月项目"
git add mfgbrain/semantic_cache/store.py mfgbrain/semantic_cache/utils.py tests/unit/mfgbrain/semantic_cache/
git commit -m "feat(semantic-cache): add pgvector store layer"
```

---

## Task 4: L3 回答语义缓存接入 Hermes Agent

**Files:**
- Modify: `hermes/web_adapter.py`
- Create: `mfgbrain/semantic_cache/metrics.py`
- Test: `tests/integration/test_semantic_cache.py`

**Interfaces:**
- Consumes: `SemanticCacheStore.get_answer()`, `set_answer()`, `extract_equipment_id()`, `infer_scenario()`
- Produces: 命中时直接返回 SSE 流；未命中时异步写入缓存

- [ ] **Step 1: 添加 Prometheus 指标**

Create `mfgbrain/semantic_cache/metrics.py`:

```python
"""语义缓存 Prometheus 指标"""

from prometheus_client import Counter, Histogram


semantic_cache_hits = Counter(
    "semantic_cache_hit_total",
    "Semantic cache hits",
    ["layer"],
)
semantic_cache_misses = Counter(
    "semantic_cache_miss_total",
    "Semantic cache misses",
    ["layer"],
)
semantic_cache_latency = Histogram(
    "semantic_cache_latency_seconds",
    "Semantic cache operation latency",
    ["layer", "op"],
)
semantic_cache_embedding_latency = Histogram(
    "semantic_cache_embedding_latency_seconds",
    "Embedding latency",
)
```

- [ ] **Step 2: 修改 Hermes web_adapter 接入 L3 缓存**

`hermes/web_adapter.py` 中 `chat_completions` 使用 `bridge.chat_stream()` 输出 SSE。修改如下：

在文件顶部导入并初始化缓存 store：

```python
from mfgbrain.semantic_cache import get_semantic_cache_config, get_embedder
from mfgbrain.semantic_cache.store import SemanticCacheStore
from mfgbrain.semantic_cache.utils import extract_equipment_id, infer_scenario
from mfgbrain.semantic_cache.metrics import semantic_cache_hits, semantic_cache_misses, semantic_cache_latency

_cfg = get_semantic_cache_config()
_dsn = "postgresql://postgres:devpassword@localhost:5432/manufacturing"
_cache_store: SemanticCacheStore | None = None


def _get_cache_store() -> SemanticCacheStore | None:
    global _cache_store
    if _cache_store is None and _cfg.enabled:
        try:
            embedder = get_embedder(_cfg)
            _cache_store = SemanticCacheStore(
                dsn=_dsn,
                embedder=embedder,
                answer_threshold=_cfg.answer_threshold,
                tool_threshold=_cfg.tool_threshold,
            )
        except Exception as exc:
            logging.warning("semantic cache store init failed: %s", exc)
    return _cache_store
```

修改 `chat_completions` 路由（保留原逻辑，仅插入缓存检查）：

```python
@app.post("/v1/chat/completions")
async def chat_completions(request: ChatCompletionRequest):
    """对话完成 — OpenAI 兼容"""
    bridge: HermesBridge = app.state.bridge

    if not request.messages:
        raise HTTPException(status_code=400, detail="messages 不能为空")

    user_msg = request.messages[-1].content
    store = _get_cache_store()

    # L3 回答语义缓存
    if store:
        with semantic_cache_latency.labels(layer="l3", op="get").time():
            cached = await store.get_answer(
                question=user_msg,
                equipment_id=extract_equipment_id(user_msg),
                scenario=infer_scenario(user_msg),
            )
        if cached:
            semantic_cache_hits.labels(layer="l3").inc()

            if request.stream:
                async def cached_event_stream():
                    yield _sse_chunk(cached.answer)
                    yield _sse_event("done", {"status": "complete", "cached": True})

                return StreamingResponse(
                    cached_event_stream(),
                    media_type="text/event-stream",
                    headers={
                        "Cache-Control": "no-cache",
                        "X-Session-Id": request.session_id or "",
                        "X-Cached": "true",
                    },
                )

            return JSONResponse(
                content=ChatCompletionResponse(
                    id=f"chatcmpl-{request.session_id or ''}",
                    choices=[
                        ChatCompletionChoice(
                            message=ChatMessage(role="assistant", content=cached.answer),
                            finish_reason="stop",
                        )
                    ],
                ).model_dump(),
                headers={"X-Session-Id": request.session_id or "", "X-Cached": "true"},
            )

        semantic_cache_misses.labels(layer="l3").inc()

    if request.stream:
        async def event_stream():
            session_id = request.session_id
            full_answer = ""

            async for chunk in bridge.chat_stream(user_msg, session_id):
                chunk_type = chunk.get("type", "")
                if chunk_type == "text":
                    full_answer += chunk.get("content", "")
                    yield _sse_chunk(chunk.get("content", ""))
                elif chunk_type == "tool_call":
                    yield _sse_event("tool_call", chunk)
                elif chunk_type == "tool_result":
                    yield _sse_event("tool_result", chunk)
                elif chunk_type == "thinking":
                    yield _sse_event("thinking", chunk)
                elif chunk_type == "error":
                    yield _sse_event("error", chunk)
                elif chunk_type == "done":
                    yield _sse_event("done", {"status": "complete"})

            # 流结束后异步写入 L3 缓存
            if store and full_answer:
                with semantic_cache_latency.labels(layer="l3", op="set").time():
                    await store.set_answer(
                        question=user_msg,
                        answer=full_answer,
                        equipment_id=extract_equipment_id(user_msg),
                        scenario=infer_scenario(user_msg),
                    )

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Session-Id": request.session_id or "",
            },
        )

    # 非流式：JSON 响应
    result = await bridge.chat(user_msg, request.session_id)
    response_text = result.get("response", "")
    session_id = result.get("session_id", request.session_id or "")

    if store and response_text:
        with semantic_cache_latency.labels(layer="l3", op="set").time():
            await store.set_answer(
                question=user_msg,
                answer=response_text,
                equipment_id=extract_equipment_id(user_msg),
                scenario=infer_scenario(user_msg),
            )

    resp = ChatCompletionResponse(
        id=f"chatcmpl-{session_id}",
        choices=[
            ChatCompletionChoice(
                message=ChatMessage(role="assistant", content=response_text),
                finish_reason="stop",
            )
        ],
    )
    return JSONResponse(
        content=resp.model_dump(),
        headers={"X-Session-Id": session_id},
    )
```

- [ ] **Step 3: 编写 L3 集成测试**

Append to `tests/integration/test_semantic_cache.py`:

```python
@pytest.mark.integration
class TestSemanticCacheL3:
    def test_extract_metadata(self):
        from mfgbrain.semantic_cache.utils import extract_equipment_id, infer_scenario
        assert extract_equipment_id("A-03-001 温度异常") == "A-03-001"
        assert infer_scenario("A-03-001 温度过高") == "overheat"
```

- [ ] **Step 4: 运行相关测试**

Run:

```bash
cd "d:\6月项目"
pytest tests/unit/mfgbrain/semantic_cache/test_utils.py tests/integration/test_semantic_cache.py -v
```

Expected: 6 passed.

- [ ] **Step 5: 提交**

```bash
cd "d:\6月项目"
git add mfgbrain/semantic_cache/metrics.py hermes/web_adapter.py tests/integration/test_semantic_cache.py
git commit -m "feat(semantic-cache): integrate L3 answer semantic cache"
```

---

## Task 5: L2 工具语义缓存接入 BaseTool

**Files:**
- Modify: `mcp_server/tools/base.py`（`ToolContext` dataclass 和 `BaseTool.execute()`）
- Test: `tests/unit/mcp_server/test_semantic_cache_tool.py`

**Interfaces:**
- Consumes: `SemanticCacheStore.get_tool_result()`, `set_tool_result()`
- Produces: `BaseTool.execute()` 在 L1 精确缓存未命中时尝试 L2

- [ ] **Step 1: 修改 ToolContext 注入 SemanticCacheStore**

Modify `mcp_server/tools/base.py` 中 `ToolContext` dataclass:

```python
from mfgbrain.semantic_cache import get_semantic_cache_config, get_embedder
from mfgbrain.semantic_cache.store import SemanticCacheStore


@dataclass
class ToolContext:
    """注入给所有工具的共享依赖"""

    cache: RedisCache = field(default_factory=get_cache)
    semantic_cache: SemanticCacheStore | None = field(default_factory=_get_semantic_cache_store)
    # ... 其他字段


def _get_semantic_cache_store() -> SemanticCacheStore | None:
    cfg = get_semantic_cache_config()
    if not cfg.enabled:
        return None
    try:
        embedder = get_embedder(cfg)
        return SemanticCacheStore(
            dsn="postgresql://postgres:devpassword@localhost:5432/manufacturing",
            embedder=embedder,
            answer_threshold=cfg.answer_threshold,
            tool_threshold=cfg.tool_threshold,
        )
    except Exception as exc:
        logger.warning("semantic cache store init failed: %s", exc)
        return None
```

- [ ] **Step 2: 修改 BaseTool.execute() 接入 L2**

Modify `BaseTool.execute()` in `mcp_server/tools/base.py`.

首先确保文件顶部导入 `timedelta`：

```python
from datetime import datetime, timedelta
```

然后修改 `execute()`：

```python
from mfgbrain.semantic_cache.metrics import semantic_cache_hits, semantic_cache_misses, semantic_cache_latency


async def execute(self, **params: Any) -> Dict[str, Any]:
    # L1 精确缓存
    cached = self.ctx.cache.get(self.TOOL_NAME, params)
    if cached is not None:
        self.logger.debug("[%s] cache hit", self.TOOL_NAME)
        return cached

    # L2 语义缓存
    if self.ctx.semantic_cache:
        with semantic_cache_latency.labels(layer="l2", op="get").time():
            semantic = await self.ctx.semantic_cache.get_tool_result(
                tool_name=self.TOOL_NAME,
                params=params,
            )
        if semantic is not None:
            semantic_cache_hits.labels(layer="l2").inc()
            self.logger.debug("[%s] semantic cache hit", self.TOOL_NAME)
            return semantic.result
        semantic_cache_misses.labels(layer="l2").inc()

    # 执行工具
    caller = self.ctx.get_resilient_caller(self.TOOL_NAME)
    result = await caller.call(
        self._execute,
        tool_name=self.TOOL_NAME,
        **params,
    )

    # 写回 L1 + L2
    if isinstance(result, dict) and result.get("state") != ServiceState.DEGRADED.value:
        self.ctx.cache.set(
            self.TOOL_NAME, params, result, ttl=self._get_cache_ttl()
        )
        if self.ctx.semantic_cache:
            with semantic_cache_latency.labels(layer="l2", op="set").time():
                await self.ctx.semantic_cache.set_tool_result(
                    tool_name=self.TOOL_NAME,
                    params=params,
                    result=result,
                    ttl=timedelta(seconds=self._get_cache_ttl()),
                )

    return result
```

- [ ] **Step 3: 编写 L2 单元测试**

Create `tests/unit/mcp_server/test_semantic_cache_tool.py`:

```python
import pytest

from mcp_server.tools.base import BaseTool, ToolContext
from mfgbrain.semantic_cache.embedder import Embedder
from mfgbrain.semantic_cache.store import SemanticCacheStore


class FakeEmbedder(Embedder):
    async def encode(self, text: str, instruction: str = "") -> list:
        vec = [float(ord(c)) / 255.0 for c in text[ 1024]]
        vec += [0.0] *  1024 - len(vec))
        return vec


class DummyTool(BaseTool):
    TOOL_NAME = "dummy_tool"
    CACHE_TTL_ATTR = "cache_ttl_default"

    async def _execute(self, equipment_id: str, **kwargs):
        return {"success": True, "data": {"equipment_id": equipment_id}}


def test_l2_cache_disabled_when_store_none():
    # 直接构造 ToolContext，semantic_cache 字段由 default_factory 处理
    ctx = ToolContext()
    tool = DummyTool(ctx)
    assert tool is not None
    assert tool.ctx.semantic_cache is None or isinstance(tool.ctx.semantic_cache, SemanticCacheStore)


def test_execute_returns_dict():
    ctx = ToolContext()
    ctx.semantic_cache = None
    tool = DummyTool(ctx)
    result = tool._execute(equipment_id="A-03-001")
    assert result["success"] is True
```

- [ ] **Step 4: 运行测试**

Run:

```bash
cd "d:\6月项目"
pytest tests/unit/mcp_server/test_semantic_cache_tool.py -v
```

Expected: 2 passed.

- [ ] **Step 5: 提交**

```bash
cd "d:\6月项目"
git add mcp_server/tools/base.py tests/unit/mcp_server/test_semantic_cache_tool.py
git commit -m "feat(semantic-cache): integrate L2 tool semantic cache"
```

---

## Task 6: Baseline 分支与对比脚本

**Files:**
- Create: `scripts/compare_cache_baseline.py`
- Modify: `.gitignore`（可选，忽略对比报告输出目录）

**Interfaces:**
- Consumes: `evaluate_agent.py` 跑批能力、LLM token 使用统计
- Produces: Markdown/JSON 对比报告

- [ ] **Step 1: 切出 baseline 分支**

Run:

```bash
cd "d:\6月项目"
git checkout -b baseline/no-semantic-cache
git tag baseline-2026-06-27
```

- [ ] **Step 2: 切回 feature 分支继续开发**

Run:

```bash
cd "d:\6月项目"
git checkout main
git checkout -b feature/semantic-cache
```

- [ ] **Step 3: 编写对比脚本**

Create `scripts/compare_cache_baseline.py`:

```python
"""Baseline vs Semantic Cache token 消耗对比脚本"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

from mfgbrain.evaluation.dataset import DatasetBuilder
from mfgbrain.evaluation.agent_client import AgentClient


async def run_batch(base_url: str, cases_per_scenario: int = 3):
    """运行 10 条用例（3 scenarios x 3 + 1 extra），返回统计"""
    cases = DatasetBuilder(seed=42).build(cases_per_scenario=cases_per_scenario)
    client = AgentClient(mode="http", base_url=base_url)
    total_input_tokens = 0
    total_output_tokens = 0
    total_tool_calls = 0
    total_latency = 0.0

    for case in cases[:10]:
        start = time.time()
        run = await client.run_case(case)
        elapsed = time.time() - start

        # 注意：当前 AgentRun 尚未包含 token 字段，后续需在 AgentClient 中补充 usage 统计
        total_input_tokens += getattr(run, "input_tokens", 0)
        total_output_tokens += getattr(run, "output_tokens", 0)
        total_tool_calls += len(run.tool_calls)
        total_latency += elapsed

    n = min(10, len(cases))
    return {
        "total_cases": n,
        "avg_llm_input_tokens": total_input_tokens / n,
        "avg_llm_output_tokens": total_output_tokens / n,
        "avg_tool_calls": total_tool_calls / n,
        "avg_latency_ms": (total_latency / n) * 1000,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://localhost:8650")
    parser.add_argument("--cases", type=int, default=3)
    parser.add_argument("--output", default="reports/semantic-cache-comparison.json")
    args = parser.parse_args()

    stats = asyncio.run(run_batch(args.base_url, args.cases))
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)
    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: 运行 baseline 对比脚本**

Run:

```bash
cd "d:\6月项目"
python scripts/compare_cache_baseline.py --output reports/semantic-cache-baseline.json
```

Expected: 输出 JSON 统计。

- [ ] **Step 5: 提交对比脚本**

```bash
cd "d:\6月项目"
git add scripts/compare_cache_baseline.py
git commit -m "feat(semantic-cache): add baseline comparison script"
```

---

## Task 7: 集成测试、文档更新与全量验证

**Files:**
- Modify: `tests/integration/test_semantic_cache.py`
- Modify: `docs/superpowers/specs/2026-06-27-semantic-cache-design.md`（如有必要更新实现细节）

**Interfaces:**
- Consumes: 所有已实现组件
- Produces: 全量测试通过、对比报告

- [ ] **Step 1: 补充端到端集成测试**

Append to `tests/integration/test_semantic_cache.py`:

```python
@pytest.mark.integration
class TestSemanticCacheEndToEnd:
    def test_l3_cache_write_and_read(self):
        import asyncio
        from mfgbrain.semantic_cache import get_embedder, get_semantic_cache_config
        from mfgbrain.semantic_cache.store import SemanticCacheStore

        cfg = get_semantic_cache_config()
        embedder = get_embedder(cfg)
        store = SemanticCacheStore(
            dsn="postgresql://postgres:devpassword@localhost:5432/manufacturing",
            embedder=embedder,
            answer_threshold=0.85,
        )

        async def flow():
            await store.set_answer(
                question="A-03-001 温度异常",
                answer="A-03-001 主轴温度过高，可能原因：主轴轴承磨损。",
                equipment_id="A-03-001",
                scenario="overheat",
            )
            cached = await store.get_answer(
                question="A-03-001 温度过高",
                equipment_id="A-03-001",
                scenario="overheat",
            )
            return cached

        cached = asyncio.run(flow())
        assert cached is not None
        assert "主轴温度过高" in cached.answer
```

- [ ] **Step 2: 扩展 AgentRun 以支持 token 统计**

Modify `mfgbrain/evaluation/models.py`:

```python
@dataclass
class AgentRun:
    """一次 Agent 运行的完整记录"""
    case_id: str
    final_text: str
    tool_calls: List[ToolCallEvent]
    tool_results: List[ToolResultEvent]
    thinking_chunks: List[str]
    latency_ms: int
    input_tokens: int = 0
    output_tokens: int = 0
```

Modify `mfgbrain/evaluation/agent_client.py` 中 `_run_http` 和 `_run_local`：

```python
return AgentRun(
    case_id=case.case_id,
    final_text="".join(final_text_parts),
    tool_calls=tool_calls,
    tool_results=tool_results,
    thinking_chunks=thinking_chunks,
    latency_ms=latency_ms,
    input_tokens=0,  # 后续从 HermesBridge usage 中读取
    output_tokens=0,
)
```

> 注：精确 token 统计需要 HermesBridge / LLM 返回 usage。如当前接口不支持，可先使用 tiktoken 估算 `final_text` 的输出 token 和 prompt 的输入 token，作为参考值。

- [ ] **Step 3: 运行全量测试**

Run:

```bash
cd "d:\6月项目"
pytest tests/ -q
```

Expected: 全部通过。

- [ ] **Step 4: 更新设计文档中的实现细节**

如有必要，同步更新 `docs/superpowers/specs/2026-06-27-semantic-cache-design.md` 中的代码示例与文件路径。

- [ ] **Step 5: 运行语义缓存版本对比实验**

Run:

```bash
cd "d:\6月项目"
python scripts/compare_cache_baseline.py --output reports/semantic-cache-optimized.json
```

- [ ] **Step 6: 生成对比报告**

Create `reports/semantic-cache-comparison.md` manually or extend the script to output Markdown. Example:

```markdown
# 语义缓存 Token 消耗对比

| 指标 | Baseline | Semantic Cache | 变化 |
|------|----------|----------------|------|
| 平均 LLM 输入 token | 1250 | 420 | -66% |
| 平均 LLM 输出 token | 380 | 120 | -68% |
| 平均工具调用次数 | 6.2 | 2.1 | -66% |
| 平均延迟 ms | 5200 | 1800 | -65% |
```

- [ ] **Step 7: 最终提交并打标签**

```bash
cd "d:\6月项目"
git add -A
git commit -m "feat(semantic-cache): complete L2/L3 semantic cache with comparison report"
git tag semantic-cache-2026-0x-xx
```

---

## Self-Review Checklist

- [ ] **Spec coverage:** 每个设计章节都有对应 task（pgvector、Embedding、L3、L2、对比实验、监控）。
- [ ] **Placeholder scan:** 无 TBD/TODO；代码示例完整；命令可执行。
- [ ] **Type consistency:** `SemanticCacheStore` 方法签名、`Embedder.encode()` 签名在所有 task 中一致。
- [ ] **DRY/YAGNI:** 先实现 L3 和基础存储，L2 在 L1 之后扩展，避免一次性改动过大。
- [ ] **测试覆盖:** 每个 task 都包含单元测试或集成测试步骤。
