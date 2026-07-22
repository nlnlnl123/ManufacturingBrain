# Langfuse Agent 对话埋点设计

日期：2026-07-04
状态：待实现

## 1. 背景与目标

当前 `hermes/hermes_bridge.py` + `hermes/web_adapter.py` 是 Hermes Agent 对话核心：

- `web_adapter.py` 暴露 OpenAI 兼容 SSE 接口。
- `hermes_bridge.py` 调用 Hermes CLI，流式输出在 CLI 跑完后一次性解析成 `text/usage/done` 推给前端。
- 工具调用/结果被写入 L2 语义缓存，但不推送到前端。
- 项目里目前没有任何 Langfuse 相关代码。

本次目标是一次性接入 Langfuse，覆盖：

1. **完整对话链路追踪**：一次用户提问 → Hermes CLI → 工具调用 → LLM 推理 → 最终回答。
2. **成本与性能指标**：token 消耗、延迟（TTFB、总耗时）、模型名称、缓存命中/未命中。
3. **工具调用质量**：调用了哪些 MCP 工具、参数、结果、成功率、L2 语义缓存命中情况。
4. **评估与反馈闭环**：收集用户点赞/点踩，作为 Langfuse score 挂到对应 trace。

## 2. 方案选择

### 2.1 候选方案

| 方案 | 描述 | 优点 | 缺点 |
|------|------|------|------|
| 方案 1：Bridge 内聚式 Tracer | 在 `hermes/hermes_bridge.py` 里新增 `LangfuseTracer` 封装，所有 trace/generation/span 都在 `_stream_from_hermes` 生命周期里创建。 | 改动集中，能直接拿到 Hermes 原始日志，工具调用/结果/usage 解析最完整。 | HermesBridge 增加一个外部依赖职责。 |
| 方案 2：Web Adapter 层开 Trace | `web_adapter` 创建顶层 `trace`，通过 context 传 `trace_id` 到 bridge；bridge 内部创建 generation 和 tool span。 | HTTP 层语义清晰，session_id、缓存命中、用户反馈都能直接挂在 trace 上。 | 需要跨协程/函数传递 trace 上下文，当前没有 contextvars 基础设施，改造量稍大。 |
| 方案 3：最小可行方案 | 只创建顶层 `trace` 和一个 `generation`，工具调用仅作为 `metadata` 写入，不单独拆 span。 | 改动最小，1~2 小时跑通。 | 无法做工具级别分析，后续想拆 span 还得重构。 |

### 2.2 选定方案

**方案 1（Bridge 内聚式 Tracer）**。

理由：
- 最符合当前代码结构，改造量可控。
- 能一次性满足“全都要”的观测目标。
- 未来如果想把顶层 trace 移到 `web_adapter`，再做一次小重构即可。

## 3. 部署与性能约束

- **Langfuse 实例**：Langfuse Cloud。
- **上报模式**：非阻塞异步，SDK 后台批处理 flush。
- **Trace 粒度**：中粒度，一个 session = 1 个 trace，一次用户请求 = 1 个 generation，工具调用作为 span。

## 4. 架构设计

### 4.1 新增文件

```
hermes/
├── __init__.py
├── app.py
├── hermes_bridge.py      # 在 _stream_from_hermes 里调用 ChatObserver
├── web_adapter.py        # 新增 /feedback 接口，lifespan 退出时 flush
└── langfuse_tracer.py    # 新增：Langfuse 封装 + ChatObserver
```

### 4.2 核心组件

- **`LangfuseClient`**：单例，按环境变量初始化 `langfuse.Langfuse`。初始化失败返回 `None`，主流程不受影响。
- **`ChatObserver`**：一次用户对话对应一个实例，管理 `trace → generation → tool spans → usage → score` 的完整生命周期。
- **`HermesBridge`**：在 `_stream_from_hermes` 入口拿到 observer，在日志解析关键节点调用 `observer.on_tool_call/on_tool_result/on_usage/on_final_text/on_error`。
- **`web_adapter`**：新增 `POST /v1/chat/completions/{session_id}/feedback`，把用户反馈作为 Langfuse `score` 挂到对应 trace。

## 5. Trace 数据流

### 5.1 Session / Trace / Generation 关系

- 一个 session 对应一个 Langfuse `trace`，`trace_id = session_id`。
- 每次用户请求（包括 L3 缓存命中）在该 trace 下创建一个 `generation`。
- 工具调用作为 `span` 挂在对应的 `generation` 下。

### 5.2 正常流式请求

1. **Trace / Generation 开始**
   - 在 `HermesBridge._stream_from_hermes` 入口：若当前 session 还没有 trace，则创建 trace；然后创建本次请求的 `generation`。
   - `trace_id = session_id`，`generation.input = user_message`，`generation.model = self.config.model`。
   - 通过 SSE `generation_id` 事件把 `generation_id` 推送给前端，前端保存到消息元数据用于 feedback。

2. **工具调用**
   - 日志解析到 `Tool call: xxx with args: {...}` 时，调用 `observer.start_tool_span(tool_name, args)`。
   - 生成 `span_id` 缓存到 `pending_call_stack`。

3. **工具结果**
   - 日志解析到 `Tool result (N chars): {...}` 时，调用 `observer.end_tool_span(span_id, result)`。
   - 工具结果完整记录到 `span.output`；同时把 L2 缓存命中/未命中、工具类型（kg_query / mcp_call）写入 span metadata。

4. **Usage**
   - 日志解析到 `Token usage:` 或 `Usage(...)` 时，调用 `observer.update_usage(input_tokens, output_tokens)`。

5. **最终输出**
   - 解析出 `final_text` 后，调用 `observer.end_generation(output=final_text)`。

6. **错误**
   - 任何异常走 `observer.record_error(error_message)`。

### 5.3 L3 缓存命中请求

- `web_adapter` 在 L3 缓存命中分支也创建 `ChatObserver`。
- 创建或复用 session 对应的 trace，创建本次请求的 generation。
- `generation.output = cached.answer`，`metadata.cached = true`。
- 同样通过 SSE 推送 `generation_id`。

### 5.4 非流式请求

- `bridge.chat()` 路径同样接入 `ChatObserver`，逻辑与流式一致，只是不通过 SSE 返回 `generation_id`（非流式接口本身返回完整响应，可在响应头里带 `X-Generation-Id`）。

### 5.5 身份关联

- `trace.metadata.session_id` = `request.session_id`
- `trace.user_id` 从 HTTP header `X-User-Id` 读取（前端需要传递；开发模式下可配合 `AUTH_DEV_BYPASS` 使用默认用户）

## 6. 环境变量、依赖与配置

### 6.1 新增依赖

在 `requirements.txt` 增加：

```text
langfuse>=2.0.0
```

同步修改 `hermes-integration/Dockerfile`：
- 在 deps stage 通过 `requirements.txt` 安装 `langfuse`。
- 在 app stage 增加 `COPY backend/ ./backend/`，因为 feedback 接口需要复用 `backend/auth.py` 的 JWT 认证逻辑。

### 6.2 环境变量

在 `.env.example` 增加：

```bash
# Langfuse Cloud 配置
LANGFUSE_ENABLED=false
LANGFUSE_PUBLIC_KEY=pk-lf-xxx
LANGFUSE_SECRET_KEY=sk-lf-xxx
LANGFUSE_HOST=https://cloud.langfuse.com
```

`docker-compose.dev.yml` 里给 `hermes-agent` 服务透传这四个变量。

### 6.3 开关逻辑

```python
@classmethod
def from_env(cls) -> Optional["LangfuseClient"]:
    if os.getenv("LANGFUSE_ENABLED", "false").lower() != "true":
        return None
    public_key = os.getenv("LANGFUSE_PUBLIC_KEY")
    secret_key = os.getenv("LANGFUSE_SECRET_KEY")
    host = os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com")
    if not public_key or not secret_key:
        logger.warning("LANGFUSE_ENABLED=true but keys missing")
        return None
    return cls(public_key=public_key, secret_key=secret_key, host=host)
```

## 7. 用户反馈接口

### 7.1 接口定义

在 `web_adapter.py` 新增：

```python
class FeedbackRequest(BaseModel):
    generation_id: str
    score: float = Field(..., ge=-1, le=1)  # -1 差评，1 好评，0 中性
    comment: Optional[str] = None

@app.post("/v1/chat/completions/{session_id}/feedback")
async def chat_feedback(
    session_id: str,
    request: FeedbackRequest,
    current_user: UserInfo = Depends(require_user),
):
    if not langfuse_client:
        raise HTTPException(status_code=503, detail="Langfuse not configured")
    langfuse_client.score(
        trace_id=session_id,
        observation_id=request.generation_id,
        name="user-feedback",
        value=request.score,
        comment=request.comment,
    )
    return {"status": "ok"}
```

### 7.2 认证

- 复用 `backend/auth.py` 的 `require_user`。
- `hermes-integration/Dockerfile` 需要 `COPY backend/ ./backend/`。
- 开发模式下通过 `AUTH_DEV_BYPASS=true` 使用默认 `dev_user`，与 backend 行为一致。

### 7.3 前端交互

- 每条 assistant 消息气泡旁显示 👍/👎 按钮。
- 前端在 SSE 中收到 `generation_id` 事件后，把 `generation_id` 保存到对应消息的元数据。
- 用户点击反馈按钮时，调用 `POST /v1/chat/completions/{session_id}/feedback`，body 里带上 `generation_id`。
- 前端需要在 chat 请求和 feedback 请求中传 `Authorization: Bearer <token>` 和 `X-User-Id` header。

### 7.4 反馈数据用途

- Langfuse Dashboard 直接看分数分布。
- 未来可导出低分 trace 到 `mfgbrain/evaluation` 做 bad case 分析。
- 高分且缓存命中的可强化语义缓存。

## 8. 错误处理策略

核心原则：**Langfuse 任何失败都不能影响主流程**。

- `LangfuseClient` 初始化失败 → 返回 `None`，bridge 里所有 observer 调用变成 no-op。
- `ChatObserver` 每个方法内部 `try/except Exception`，失败只打 warning。
- Langfuse SDK 本身异步批处理，网络抖动不会阻塞 SSE。
- `web_adapter` 的 `lifespan` 退出时调用 `langfuse_client.flush()`，最多等 5 秒，超时就放弃。

## 9. 测试策略

新增 `tests/integration/test_langfuse_tracer.py`：

1. **Mock 测试**：用 mock 的 `langfuse.Langfuse` 验证：
   - `trace()` 被正确调用，参数包含 session_id、user_id、model。
   - `generation()` 输入输出正确。
   - 工具调用 span 数量与日志中的 `Tool call` 行一致。
   - usage 数字与日志解析一致。
2. **集成冒烟**：配置一个测试 project 的 Langfuse key，跑一条真实对话，确认 Cloud 上能看到 trace。
3. **错误注入**：把 `LANGFUSE_HOST` 设成无效地址，验证对话仍能正常返回。

## 10. 风险与后续优化

- **日志解析依赖**：当前工具调用/usage 都依赖 Hermes CLI 的 verbose 日志格式。如果 Hermes 升级改变了日志格式，需要同步调整正则。
- **Trace 粒度上限**：中粒度已能满足当前需求。若未来需要拆分 Hermes 内部多轮 LLM 调用，需要 Hermes 提供更结构化的输出或回调机制。
- **前端改动范围**：本次需要修改 `ChatPage.tsx` 传递 `Authorization` / `X-User-Id` header、解析 SSE `generation_id` 事件、渲染消息级反馈按钮。
- **反馈接口安全**：开发模式通过 `AUTH_DEV_BYPASS` 放行，生产环境必须关闭该开关并配置真实 JWT 认证。
- **Docker 镜像增大**：引入 `langfuse` 和 `backend/` 模块会略微增大 hermes-agent 镜像，但依赖层可复用缓存。
