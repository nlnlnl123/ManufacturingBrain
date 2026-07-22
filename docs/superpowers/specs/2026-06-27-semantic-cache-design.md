# 语义缓存设计方案

## 1. 背景与目标

### 1.1 现状

`Hermes + MfgBrain` 制造业智能决策助手已经具备基于 Redis 的**精确匹配缓存**：

- `mcp_server/cache.py` 提供 `RedisCache`，按 `tool_name + params_hash` 做 key。
- `mcp_server/tools/base.py` 的 `BaseTool.execute()` 在调用前后自动读写缓存。
- 当前缓存是**精确匹配**：只有参数完全一致才能命中。

实际生产环境中，用户或 Agent 对同一意图的表达往往不同：

- "A-03-001 温度怎么样" / "查一下 A-03-001 的温度"
- "5号加工中心状态" / "5号加工中心现在怎么样"

精确缓存无法命中这些语义等价但文本不同的请求，导致重复调用下游服务和 LLM。

### 1.2 目标

引入基于本地 Embedding 模型的**语义缓存**，实现：

1. 提升高频相似请求的响应速度（秒级 → 毫秒级）。
2. 降低下游数据库、MfgBrain、LLM 的调用成本。
3. 保持数据新鲜度和回答准确性，避免过期缓存导致错误诊断。
4. 全链路可观测：命中率、延迟、Embedding 耗时。

---

## 2. 设计范围

本设计覆盖三层缓存：

| 层级 | 位置 | 命中效果 | 存储 | 命中阈值 |
|------|------|----------|------|----------|
| L1 精确缓存 | `BaseTool.execute()` | 同参数直接返回工具结果 | Redis | 精确相等 |
| L2 工具语义缓存 | `BaseTool.execute()` | 相似参数复用工具结果 | pgvector | cosine ≥ 0.82 |
| L3 回答语义缓存 | Hermes Agent 入口 | 相似问题直接返回完整回答 | pgvector | cosine ≥ 0.85 |

**实施顺序：** 阶段 1 基础设施 → 阶段 2 L3 回答缓存 → 阶段 3 L2 工具缓存 → 阶段 4 监控与优化。

---

## 3. 总体架构

```text
┌─────────────────────────────────────────────────────────────┐
│                        Hermes Agent                         │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  L3 回答语义缓存（pgvector）                          │   │
│  │  question_embedding ↔ cached_answer                  │   │
│  └─────────────────────────────────────────────────────┘   │
└──────────────────────┬──────────────────────────────────────┘
                       │ 未命中
                       ▼
┌─────────────────────────────────────────────────────────────┐
│                      MCP Server                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  L1 精确缓存（Redis）                                 │   │
│  │  key = hash(tool_name + sorted_params)               │   │
│  └─────────────────────────────────────────────────────┘   │
│                       │ 未命中
│                       ▼
│  ┌─────────────────────────────────────────────────────┐   │
│  │  L2 工具语义缓存（pgvector）                          │   │
│  │  tool_name + params_embedding ↔ cached_result        │   │
│  └─────────────────────────────────────────────────────┘   │
└──────────────────────┬──────────────────────────────────────┘
                       │ 未命中
                       ▼
              ┌─────────────────┐
              │  下游工具执行     │
              │  Neo4j / TSDB   │
              └─────────────────┘
```

### 3.1 查询流程

**L3 回答缓存查询：**

1. 用户提问 → 提取 `equipment_id` / `scenario` 等元数据。
2. 调用本地 Embedding 服务生成 `question_embedding`（384 维）。
3. pgvector 按元数据过滤 + 余弦相似度排序，取 Top-3。
4. 应用层筛选 `similarity >= 0.85`，并校验回答中包含关键实体（equipment_id、pattern_id 等）。
5. 命中则直接返回缓存回答，标记 `cached: true`。
6. 未命中则走完整 Agent 推理，结束后写入 L3 缓存。

**L2 工具缓存查询：**

1. `BaseTool.execute()` 先查 L1 Redis 精确缓存。
2. L1 未命中，生成 `params_embedding`（384 维）。
3. pgvector 按 `tool_name` + 相似度排序，取 Top-3。
4. 应用层筛选 `similarity >= 0.82`，并校验参数中的关键字段（如 `equipment_id`）一致。
5. 命中则返回缓存结果。
6. 未命中则执行工具，结果同时写入 L1 和 L2。

---

## 4. 数据模型

### 4.1 前提

TimescaleDB/PostgreSQL 需要启用 pgvector 扩展：

```sql
CREATE EXTENSION IF NOT EXISTS vector;
```

**注意：** 当前 `timescale/timescaledb` 官方镜像不一定预装 pgvector。需在容器启动后执行上述 SQL，或构建自定义镜像：

```dockerfile
FROM timescale/timescaledb:latest-pg15
RUN apk add --no-cache postgresql15-pgvector
```

### 4.2 L3 回答语义缓存表

```sql
CREATE TABLE semantic_cache_answers (
    id SERIAL PRIMARY KEY,
    question TEXT NOT NULL,
    question_embedding vector(384),
    answer TEXT NOT NULL,
    equipment_id VARCHAR(50),        -- 元数据过滤
    scenario VARCHAR(50),            -- overheat / vibration / pressure 等
    source VARCHAR(50) DEFAULT 'agent',
    similarity_threshold FLOAT DEFAULT 0.85,
    hit_count INT DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    expires_at TIMESTAMPTZ,
    last_hit_at TIMESTAMPTZ
);

CREATE INDEX ON semantic_cache_answers
    USING ivfflat (question_embedding vector_cosine_ops)
    WITH (lists = 100);

CREATE INDEX idx_semantic_cache_answers_meta
    ON semantic_cache_answers (equipment_id, scenario, expires_at);
```

### 4.3 L2 工具语义缓存表

```sql
CREATE TABLE semantic_cache_tool_results (
    id SERIAL PRIMARY KEY,
    tool_name VARCHAR(100) NOT NULL,
    params JSONB NOT NULL,
    params_embedding vector(384),
    result JSONB NOT NULL,
    ttl_seconds INT DEFAULT 120,
    hit_count INT DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    expires_at TIMESTAMPTZ,
    last_hit_at TIMESTAMPTZ
);

CREATE INDEX ON semantic_cache_tool_results
    USING ivfflat (params_embedding vector_cosine_ops)
    WITH (lists = 100);

CREATE INDEX idx_semantic_cache_tool_meta
    ON semantic_cache_tool_results (tool_name, expires_at);
```

### 4.4 为什么用 384 维

- Qwen3-Embedding-0.6B 支持 MRL（Matryoshka Representation Learning），可输出 32–1024 维。
- 384 维在中文语义检索场景下性价比最高：存储小、检索快、精度损失 < 1%。
-> 后续可通过环境变量 `EMBEDDING_DIMENSION` 调整，无需改表结构。

---

## 5.1 Embedding 输入格式（Instruction）

Qwen3 Embedding 支持 instruction-aware embedding。README 推荐在检索任务中为查询添加任务指令，可提升 1%–5% 效果。

**推荐指令模板：**

```python
INSTRUCTION_QUERY = (
    "Given a user question about manufacturing equipment diagnosis, "
    "retrieve semantically similar questions."
)
INSTRUCTION_DOC = (
    "Represent this manufacturing equipment question for retrieval."
)
```

使用方式：

```python
query_text = f"{INSTRUCTION_QUERY}\n{user_question}"
doc_text = f"{INSTRUCTION_DOC}\n{cached_question}"
```

> 如果通过 `llama-server` 推理，需确认所用版本支持 instruction 拼接；若不支持，可在应用层拼接后传入。

---

## 5. Embedding 服务

### 5.1 模型信息

- **模型**：`Qwen3-Embedding-0.6B-GGUF`
- **路径**：`D:\6月项目\qwen_embedding_06`
- **量化**：q8_0 / f16
- **推荐 pooling**：`last`
- **向量维度**：384（可配置）

### 5.2 部署方式

推荐以独立进程/容器运行，避免每次请求重新加载模型。

**模型路径映射：**

- Windows 开发环境：`D:\6月项目\qwen_embedding_06` 可直接本地挂载。
- Docker / Linux 环境：需将宿主机模型目录挂载到容器内，例如：

```yaml
volumes:
  - D:\6月项目\qwen_embedding_06:/models/qwen_embedding_06:ro
```

配置中模型路径应使用容器内路径：

```env
EMBEDDING_MODEL_PATH=/models/qwen_embedding_06/Qwen3-Embedding-0.6B-Q8_0.gguf
```

**方式一：llama-server（推荐）**

```bash
llama-server \
  -m D:\6月项目\qwen_embedding_06\Qwen3-Embedding-0.6B-Q8_0.gguf \
  --embedding \
  --pooling last \
  -ub 8192 \
  --host 0.0.0.0 \
  --port 8651
```

应用层通过 HTTP 调用：

```python
POST http://localhost:8651/embedding
{"content": "A-03-001 温度异常"}
```

**方式二：llama-cpp-python 本地封装**

```python
from llama_cpp import Llama

llm = Llama(
    model_path="D:\6月项目\qwen_embedding_06\Qwen3-Embedding-0.6B-Q8_0.gguf",
    embedding=True,
    verbose=False,
)
embedding = llm.create_embedding("A-03-001 温度异常")["data"][0]["embedding"]
# 截断到 384 维
embedding = embedding[:384]
```

### 5.3 接口抽象

```python
# semantic_cache/embedder.py
from abc import ABC, abstractmethod
from typing import List


class Embedder(ABC):
    @abstractmethod
    async def encode(self, text: str, instruction: str = "") -> List[float]:
        ...


class LlamaServerEmbedder(Embedder):
    """调用 llama-server /embedding 接口"""

    def __init__(self, base_url: str = "http://localhost:8651", dim: int = 384):
        self.base_url = base_url.rstrip("/")
        self.dim = dim

    async def encode(self, text: str, instruction: str = "") -> List[float]:
        ...


class LlamaCppEmbedder(Embedder):
    """本地 llama-cpp-python 封装"""

    def __init__(self, model_path: str, dim: int = 384):
        self.model_path = model_path
        self.dim = dim
        self._model = None

    async def encode(self, text: str, instruction: str = "") -> List[float]:
        ...
```

---

## 6. 缓存层级详细设计

### 6.1 L1 精确缓存（已有）

保持不变，key 生成逻辑：

```python
def _make_key(tool: str, params: Dict[str, Any]) -> str:
    payload = json.dumps({"tool": tool, "params": params}, sort_keys=True, default=str)
    return f"{self.key_prefix}{tool}:{hashlib.sha256(payload.encode()).hexdigest()}"
```

### 6.2 L2 工具语义缓存

在 `BaseTool.execute()` 中扩展：

```python
async def execute(self, **params: Any) -> Dict[str, Any]:
    # L1 精确缓存
    cached = self.ctx.cache.get(self.TOOL_NAME, params)
    if cached is not None:
        return cached

    # L2 语义缓存
    semantic = await self.ctx.semantic_cache.get_tool_result(
        tool_name=self.TOOL_NAME,
        params=params,
        threshold=0.82,
    )
    if semantic is not None:
        return semantic

    # 执行工具
    caller = self.ctx.get_resilient_caller(self.TOOL_NAME)
    result = await caller.call(self._execute, tool_name=self.TOOL_NAME, **params)

    # 写回 L1 + L2
    if isinstance(result, dict) and result.get("state") != ServiceState.DEGRADED.value:
        self.ctx.cache.set(self.TOOL_NAME, params, result, ttl=self._get_cache_ttl())
        await self.ctx.semantic_cache.set_tool_result(
            tool_name=self.TOOL_NAME,
            params=params,
            result=result,
            ttl=self._get_cache_ttl(),
        )

    return result
```

**关键校验：** L2 命中时必须检查参数中的 `equipment_id`、`sensor_type` 等核心字段与查询一致，防止跨设备误命中。

### 6.3 L3 回答语义缓存

在 Hermes Agent 入口接入（如 `hermes/web_adapter.py` 或独立 gateway）：

```python
async def chat(request: ChatRequest) -> StreamingResponse:
    # 提取元数据
    equipment_id = extract_equipment_id(request.message)
    scenario = infer_scenario(request.message)

    # L3 语义缓存查询
    cached = await semantic_answer_cache.get(
        question=request.message,
        equipment_id=equipment_id,
        scenario=scenario,
        threshold=0.85,
    )
    if cached:
        return StreamingResponse(
            stream_cached_answer(cached, cached=True),
            media_type="text/event-stream",
        )

    # 未命中则走 Agent（流式生成）
    answer_chunks = []
    async for chunk in agent.run_stream(request):
        answer_chunks.append(chunk)
        yield chunk

    # 完整回答生成后异步写入 L3 缓存
    full_answer = "".join(answer_chunks)
    await semantic_answer_cache.set(
        question=request.message,
        answer=full_answer,
        equipment_id=equipment_id,
        scenario=scenario,
        ttl=timedelta(hours=1),
    )
```

**注意：** Agent 当前使用 SSE 流式输出，缓存写入应在完整回答生成后再异步执行，避免阻塞流式响应。

---

## 7. 阈值策略

| 层级 | 相似度算法 | 阈值 | 说明 |
|------|-----------|------|------|
| L3 回答层 | cosine | **0.85** | 问题语义高度一致，允许同义改写 |
| L2 工具层 | cosine | **0.82** | 工具参数更结构化，允许更宽松 |

**Top-K 再排序：**

- 向量检索取 Top-3，应用层二次校验：
  - 必须包含相同 `equipment_id`（如提取到）。
  - 回答中关键 token（pattern_id、alarm_code）需与当前问题匹配。
- 只有同时满足相似度和元数据校验才命中。

**动态阈值（未来优化）：**

- 通过环境变量配置：
  - `SEMANTIC_CACHE_ANSWER_THRESHOLD=0.85`
  - `SEMANTIC_CACHE_TOOL_THRESHOLD=0.82`
- 上线后根据命中率和用户反馈微调。

---

## 8. TTL 与失效策略

### 8.1 默认 TTL

| 数据类型 | TTL | 说明 |
|---------|-----|------|
| L3 回答缓存 | 1 小时 | 知识型回答可适当延长，涉实时状态缩短 |
| L2 工具结果 | 按工具类型 | 传感器 30s，设备状态 60s，故障模式 30min |
| L1 精确缓存 | 按工具类型 | 与现有配置一致 |

### 8.2 主动失效

以下事件触发相关缓存失效：

- 设备状态变更（如从 running 变为 fault）。
- 新传感器数据到达并触发告警。
- 故障模式库更新。
- 用户明确反馈某缓存回答错误。

### 8.3 失效接口

```python
# admin API
@app.post("/api/v1/admin/cache/invalidate")
async def invalidate_cache(
    scope: str,           # "equipment", "scenario", "tool", "all"
    target: Optional[str] = None,
    user: UserInfo = Depends(get_current_user),
):
    ...
```

---

## 9. 降级策略

任何缓存组件故障都不应阻断主链路：

| 故障场景 | 降级行为 |
|---------|---------|
| Embedding 服务不可用 | 跳过 L2/L3，直接执行工具/Agent |
| pgvector 不可用 | 回退到 L1 Redis 精确缓存；L1 也没有则直接执行 |
| Redis 不可用 | 跳过 L1，尝试 L2/L3；都失败则直接执行 |
| 相似度检索超时 | 视为未命中，继续主链路 |

所有降级都记录 warning 日志，并计入 `semantic_cache_errors_total`。

---

## 10. 监控指标

通过 Prometheus 暴露：

```python
# 缓存命中/未命中
semantic_cache_hit_total{layer="l1|l2|l3"}
semantic_cache_miss_total{layer="l1|l2|l3"}

# 缓存操作延迟
semantic_cache_latency_seconds{layer="l1|l2|l3", op="get|set"}

# Embedding 服务
semantic_cache_embedding_latency_seconds
semantic_cache_embedding_errors_total

# 整体命中率可通过 PromQL 计算：
# rate(semantic_cache_hit_total[5m]) /
#   (rate(semantic_cache_hit_total[5m]) + rate(semantic_cache_miss_total[5m]))
```

---

## 11. 实施计划

### 阶段 1：基础设施（1–2 天）

1. 确认 TimescaleDB 镜像是否已包含 pgvector，如未包含则升级镜像或单独安装扩展。
2. 创建 `semantic_cache/` 模块：
   - `embedder.py`：Embedding 服务抽象 + llama-server / llama-cpp-python 实现。
   - `store.py`：pgvector 读写封装。
   - `config.py`：环境变量配置。
   - `models.py`：缓存条目数据模型。
3. 添加 Docker Compose 中 embedding 服务（可选，也可直接挂载到 mcp-server/hermes）。

### 阶段 2：L3 回答语义缓存（2–3 天）

1. 在 Hermes Agent 入口接入 `SemanticAnswerCache`。
2. 实现元数据提取（equipment_id / scenario）。
3. 写入逻辑：Agent 生成回答后异步写入 pgvector。
4. 单元测试 + 集成测试。

### 阶段 3：L2 工具语义缓存（2–3 天）

1. 扩展 `ToolContext`，注入 `SemanticCacheStore`。
2. 修改 `BaseTool.execute()`，在 L1 未命中时尝试 L2。
3. 工具执行成功后同时写 L1 和 L2。
4. 单元测试 + 集成测试。

### 阶段 4：监控与优化（1–2 天）

1. 接入 Prometheus 指标。
2. 添加缓存命中率报表（可复用现有 evaluation 框架）。
3. 根据线上数据调优阈值和 TTL。

---

## 12. 风险与应对

| 风险 | 影响 | 应对 |
|------|------|------|
| Embedding 推理延迟高 | 拖慢所有请求 | 独立服务 + 异步批量 + 超时降级 |
| 语义误命中导致错误诊断 | 高 | 元数据过滤 + Top-K 再排序 + 阈值校验 + 用户反馈失效 |
| pgvector 增加 DB 负担 | 中 | IVF 索引 + 定期清理过期数据 + 监控慢查询 |
| 缓存数据过期 | 中 | TTL + 主动失效 + `cached: true` 标记 |
| GGUF 模型兼容性问题 | 中 | 先验证 llama-server/llama-cpp-python 能否正常加载 |

---

## 13. 配置项

| 环境变量 | 默认值 | 说明 |
|---------|--------|------|
| `EMBEDDING_ENABLED` | `true` | 是否启用语义缓存 |
| `EMBEDDING_PROVIDER` | `llama_server` | `llama_server` / `llama_cpp` |
| `EMBEDDING_BASE_URL` | `http://localhost:8651` | llama-server 地址 |
| `EMBEDDING_MODEL_PATH` | `D:\6月项目\qwen_embedding_06\Qwen3-Embedding-0.6B-Q8_0.gguf` | 本地模型路径 |
| `EMBEDDING_DIMENSION` | `384` | 输出向量维度 |
| `SEMANTIC_CACHE_ANSWER_THRESHOLD` | `0.85` | L3 阈值 |
| `SEMANTIC_CACHE_TOOL_THRESHOLD` | `0.82` | L2 阈值 |
| `SEMANTIC_CACHE_ANSWER_TTL` | `3600` | L3 TTL（秒） |
| `SEMANTIC_CACHE_PG_HOST` | `localhost` | pgvector 主机 |
| `SEMANTIC_CACHE_PG_PORT` | `5432` | pgvector 端口 |
| `SEMANTIC_CACHE_PG_DATABASE` | `manufacturing` | 数据库名 |

---

## 14. 对比实验方案（Baseline vs. Semantic Cache）

为量化语义缓存对 token 消耗的减少效果，建议保留两个可对比的版本：

### 14.1 分支规划

| 分支 | 说明 | 标签 |
|------|------|------|
| `baseline/no-semantic-cache` | 当前无语义缓存版本，作为对照组 | `baseline-2026-06-27` |
| `feature/semantic-cache` | 完成语义缓存后的版本 | `semantic-cache-2026-0x-xx` |

**操作流程：**

```bash
# 1. 从当前 main 切出 baseline 分支
git checkout -b baseline/no-semantic-cache
git tag baseline-2026-06-27
git push origin baseline/no-semantic-cache baseline-2026-06-27

# 2. 回到 main 开发语义缓存
git checkout main
git checkout -b feature/semantic-cache
# ... 实现语义缓存 ...
git tag semantic-cache-2026-0x-xx
```

### 14.2 Token 消耗统计口径

**需要统计的 token：**

1. **LLM 输入 token**：用户问题 + system prompt + 历史消息 + tool results
2. **LLM 输出 token**：Agent 生成的回答文本
3. **Embedding 输入 token**（语义缓存版本）：生成 question / params embedding 时消耗的输入 token
4. **工具调用次数**：每次工具调用可能触发下游 LLM / 数据库成本

**统计方式：**

- 在 `hermes/web_adapter.py` 和 `BaseTool.execute()` 中注入计数器。
- LLM token 可通过模型响应中的 `usage.prompt_tokens` / `usage.completion_tokens` 获取。
- Embedding token 可通过 `llama-server` 返回的 `tokens_evaluated` 或 tokenizer 估算。
- 汇总到 evaluation 报告：

```json
{
  "baseline": {
    "avg_llm_input_tokens": 1250,
    "avg_llm_output_tokens": 380,
    "avg_tool_calls": 6.2,
    "total_cases": 10
  },
  "semantic_cache": {
    "avg_llm_input_tokens": 420,
    "avg_llm_output_tokens": 120,
    "avg_embedding_tokens": 45,
    "avg_tool_calls": 2.1,
    "cache_hit_rate": 0.60,
    "total_cases": 10
  }
}
```

### 14.3 对比数据集

使用制造业诊断场景的 **10 条评估用例**作为初始对比数据集，覆盖：

- 相同问题的不同表述：4 条（40%）
- 相似设备 / 相似症状的变体：3 条（30%）
- 全新问题：3 条（30%，用于验证不会误命中）

> 10 条用例足以快速验证语义缓存效果；后续可扩展到 30 条进行更稳定的统计。

### 14.4 评估指标

| 指标 | Baseline | Semantic Cache | 目标 |
|------|----------|----------------|------|
| 平均 LLM 输入 token | T1 | T2 | T2 ≤ 50% × T1 |
| 平均 LLM 输出 token | O1 | O2 | O2 ≤ 40% × O1 |
| 平均工具调用次数 | C1 | C2 | C2 ≤ 50% × C1 |
| 回答准确性 | A1 | A2 | A2 ≥ A1（不降低） |
| 平均响应延迟 | L1 | L2 | L2 ≤ 50% × L1 |
| Embedding 额外开销 | — | E2 | E2 可忽略 |

### 14.5 实验步骤

1. **Baseline 跑批**：在 `baseline/no-semantic-cache` 分支上运行 10 条用例，记录 token 和延迟。
2. **语义缓存跑批**：在 `feature/semantic-cache` 分支上运行同样 10 条用例，记录 token、延迟、命中率。
3. **生成对比报告**：输出 Markdown/CSV，计算 token 减少比例和成本节省。
4. **阈值调优**：根据对比结果调整 L2/L3 阈值，重复步骤 2–3。

### 14.6 预期收益

以 10 条用例、60% 语义缓存命中率为参考：

- LLM 调用次数减少约 60%。
- LLM 输入 token 减少约 50%。
- LLM 输出 token 减少约 60%。
- 工具调用次数减少约 40%–60%。
- 整体平均响应延迟降低约 50%。

> 10 条用例数据量较小，结果波动可能较大；建议命中率达到预期后再扩展到 30/100 条进行稳定统计。

---

## 15. 验收标准

1. L3 回答缓存命中时，响应延迟 < 200ms（p95）。
2. L2 工具缓存命中时，响应延迟 < 100ms（p95）。
3. Embedding 服务 p99 延迟 < 50ms。
4. 整体缓存命中率 ≥ 30%（上线一周后）。
5. 所有缓存故障场景都能静默降级，不影响主链路。
6. 全量测试通过，新增语义缓存相关单元测试和集成测试。
7. 与 baseline 对比，LLM token 消耗减少 ≥ 40%（在设计的 10 条对比数据集上）。
