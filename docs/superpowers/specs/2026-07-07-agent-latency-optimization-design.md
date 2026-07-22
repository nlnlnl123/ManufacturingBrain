# Agent 延迟优化设计

- 日期：2026-07-07
- 状态：设计评审中
- 目标：显著降低 MES Agent 端到端延迟，尤其是 TTFT

## 1. 背景与问题

当前 `hermes-agent-dev` 容器内运行 Web Adapter（FastAPI），每个 HTTP 请求通过 `asyncio.create_subprocess_exec` 启动一个全新 Hermes CLI 进程：

```
HTTP → Web Adapter → subprocess(hermes chat -q ...) → MCP Server → DB/Neo4j
```

实测 v3 冒烟测试 TTFT 约 50s，总耗时远超预算。瓶颈主要来自：

1. **进程启动开销**：每次请求启动 Hermes CLI，加载 Python 环境、配置、SOUL.md、skills。
2. **工具串行**：Hermes 内部按 ReAct 串行调用工具，查询类工具无法并行。
3. **多轮循环**：`max_turns: 20` 上限高，复杂 query 可能触发多轮 LLM 调用。
4. **首 token 延迟**：首次 LLM API 调用在进程启动后才发生。

## 2. 设计目标

- **消除进程启动开销**：Hermes 核心 `AIAgent` 在 Web Adapter 进程内常驻并复用配置。
- **减少 LLM 轮数**：调低 `max_turns`，并通过 prompt 工程让 Agent 一步输出完整工具链。
- **查询工具并行化**：在 MCP Server 层对无依赖的查询类工具并发执行。
- **降低模型推理延迟**：默认模型改为 `deepseek-v4-flash`。
- **延迟可观测**：在 Web Adapter 和 MCP Server 中补充 TTFT / first_tool / total 三阶段耗时指标。

本次不设定硬阈值，以"显著降低 TTFT"为目标，优化后通过 v3 LatencyBudgetMetric 重新跑基准。

## 3. 最终方案概述

经过 PoC 验证，确定采用以下方案：

- **常驻运行时**：Web Adapter 直接调用 `run_agent.AIAgent`，不再启动 `hermes chat` 子进程。
- **默认模型**：`deepseek-v4-flash`（通过 `config.yaml` 设置 `default_model` / `default_provider`）。
- **实例策略**：服务启动时预加载一次 SOUL.md、MCP 工具、模型配置；每个 HTTP 请求基于该模板快速创建新的 `AIAgent` 实例，传入 `conversation_history=[]` 保持请求隔离。
- **工具并行**：依赖 LLM 自身的 parallel tool calling 能力，MCP Server 在 `call_tool` 层对无依赖查询类工具并发执行。
- **会话管理**：`session_id` 仅用于 Langfuse tracing 和语义缓存 key，服务端不维护跨请求的对话历史。

### 3.1 架构变更

```
Before:
Web Adapter ──spawn──► hermes chat (new process per request)
                            │
                            ▼
                        MCP Server

After:
Web Adapter (FastAPI)
    │
    ├─ HermesRuntime（常驻预加载配置）
    │      │
    │      ▼
    │   run_agent.AIAgent(chat(message, stream_callback=...))
    │      │
    │      ▼
    │   MCP Server（支持并行 tool call）
    │
    ▼
SSE / JSON Response
```

### 3.2 为什么不用 `hermes serve` 或 CLI 常驻进程

PoC 验证：
- `hermes serve` 是 dashboard 的 WebSocket gateway，需要 auth provider，协议面向 desktop app，不适合无头 chat。
- `hermes chat` 交互模式进入 TUI/prompt_toolkit REPL，stdout 充满 ANSI 控制码，不适合程序化的 stdin/stdout 常驻交互。
- `run_agent.AIAgent` 直接暴露 `.chat(message, stream_callback=...)`，是最干净的可复用入口。

## 4. 组件设计

### 4.1 HermesRuntime（新增）

位置：`hermes/hermes_runtime.py`（新文件）

职责：
- 服务启动时加载 `config.yaml`、SOUL.md、skills、MCP 工具配置。
- 预热模型客户端连接（可选）。
- 提供 `chat(message: str, stream_callback: Callable[[str], None]) -> str` 接口。
- 每次调用创建新的 `AIAgent` 实例，但使用预解析的配置模板，避免重复加载。

核心结构：

```python
class HermesRuntime:
    def __init__(self, config_path: str):
        # 一次性加载：config、SOUL.md、skills、provider credentials
        self._agent_config = self._build_agent_config()

    def _build_agent_config(self) -> dict:
        # 读取 hermes-integration/config.yaml 和 .env credentials
        # 构造 run_agent.AIAgent 可接受的参数
        ...

    async def chat_stream(
        self,
        message: str,
        stream_callback: Callable[[str], None],
    ) -> Dict[str, Any]:
        agent = run_agent.AIAgent(
            **self._agent_config,
            session_id=None,
            max_iterations=self._max_turns,
        )
        response = await asyncio.to_thread(
            agent.chat,
            message,
            stream_callback=stream_callback,
        )
        return {"response": response, "tool_calls": []}
```

注意事项：
- `AIAgent.chat` 是同步阻塞方法（内部有 I/O），使用 `asyncio.to_thread` 避免阻塞事件循环。
- `stream_callback` 是同步回调；在 `asyncio.to_thread` 内部需要把 token 推入一个线程安全队列，再由 Web Adapter 的主事件循环消费后发送 SSE。
- 如果 `AIAgent` 支持异步接口，优先使用异步版本。
- 需要验证 `AIAgent` 是否线程安全；如果不安全，使用 `asyncio.Lock` 串行化创建/调用，或限制并发实例数。
- **关键假设**：`AIAgent.__init__` 在复用预加载配置后是否足够快。如果实测创建实例仍是 TTFT 瓶颈，将升级为"AIAgent 实例池"方案。

### 4.2 HermesBridge 改造

位置：`hermes/hermes_bridge.py`

变更：
- 移除 `asyncio.create_subprocess_exec` 相关逻辑。
- 保留 session 管理、Langfuse tracing、语义缓存集成。
- 将 `chat_stream` 从调用子进程改为调用 `HermesRuntime.chat_stream`。
- 保留子进程 fallback：如果 `HermesRuntime` 初始化失败，降级到原有 CLI 模式。

### 4.3 Web Adapter 改造

位置：`hermes/web_adapter.py`

变更：
- lifespan 中初始化 `HermesRuntime`，注入 `app.state.runtime`。
- `/v1/chat/completions` 保持 OpenAI 兼容 API 不变。
- 语义缓存、Langfuse tracing、SSE 输出保持不变。

### 4.4 MCP Server 并行调用

位置：`mcp_server/server.py`

变更：
- 在 `handle_call_tool` 中支持 `parallel_calls: List[Dict]` 参数，或使用 FastMCP 的 batch call 机制（需先验证 FastMCP 2.x 是否支持）。
- 对查询类工具并发执行：`asyncio.gather(..., return_exceptions=True)`。
- 最大并发数 `max_parallel_tools=4`。
- 动作类工具（`create_workorder`、`submit_feedback`）强制串行。

**关键假设**：即使 MCP Server 支持并行执行，也需要 `run_agent.AIAgent` 内部会并发发起多个 `tool_call`。如果 AIAgent 内部是串行调用工具，则工具并行收益有限，需要在 Agent 层额外处理。

查询类工具白名单：
- `query_equipment_status`
- `query_sensor_trend`
- `query_alarm_history`
- `query_workorders`
- `query_spare_parts`
- `analyze_quality`
- `query_fault_patterns`
- `get_equipment_subgraph`

### 4.5 配置变更

位置：`hermes-integration/config.yaml`

变更：
```yaml
default_model: deepseek-v4-flash
default_provider: deepseek
max_turns: 8
```

> `deepseek` provider 的 API key 已通过 docker-compose 的 `DEEPSEEK_API_KEY=${OPENAI_API_KEY:-}` 注入，无需新增环境变量。

### 4.6 SOUL.md Prompt 工程

位置：`hermes-integration/SOUL.md`

新增提示：
1. **最小工具集**：已有，继续保留。
2. **一步规划完整工具链**：对于多跳查询，应在第一轮就列出所有需要的工具调用。
3. **查询类工具可并行调用**：当需要多个独立查询时，一次输出多个 `tool_call`，不要等待前一个结果再决定下一个。

示例提示片段：

```markdown
## 效率原则

- 对于相互独立的查询类工具调用，请在同一轮 assistant 消息中一次性全部列出。
- 不要等待每个查询返回后再发起下一个查询；MCP Server 会自动并行执行这些查询。
- 只有在后一个查询依赖前一个查询结果时，才分轮次调用。
```

## 5. 数据流

```
POST /v1/chat/completions
    │
    ▼
Web Adapter
    │
    ├─ 语义缓存命中？→ 直接返回缓存结果
    │
    ├─ Langfuse 创建 generation (session_id)
    │
    ▼
HermesBridge.chat_stream(user_msg, session_id)
    │
    ▼
HermesRuntime.chat_stream(message, stream_callback)
    │
    ├─ 创建 AIAgent 实例（复用预加载配置）
    │
    ▼
run_agent.AIAgent.chat(message, stream_callback)
    │
    ▼
LLM planning (deepseek-v4-flash)
    │
    ▼
多个 query tool_call（如果 LLM 并行输出）
    │
    ▼
MCP Server 并行执行
    │
    ▼
DB / Neo4j
    │
    ▼
LLM final response
    │
    ▼
stream_callback → SSE chunks
```

## 6. 错误处理

1. **HermesRuntime 初始化失败**：Web Adapter 降级到原有子进程模式，保证可用性。
2. **AIAgent 调用异常**：捕获并返回错误 SSE event，记录日志。
3. **并发安全问题**：如果 `AIAgent` 非线程安全，使用 `asyncio.Lock` 串行化创建/调用，或限制并发实例数。
4. **并行工具部分失败**：返回成功结果 + 失败错误，Agent 自行决定下一步。
5. **超时**：保留 300s 总超时；单个工具调用保留 60s 超时。

## 7. 测试计划

### 7.1 单元测试

- `HermesRuntime._build_agent_config` 正确性
- `HermesBridge` 子进程 fallback 路径
- MCP Server `call_tool` 并行执行正确性

### 7.2 集成测试

- Docker Compose 启动 hermes-agent
- 跑 v3 `--smoke` 评测，对比 TTFT / first_tool / total
- 验证缓存命中、Langfuse tracing 仍然正常工作

### 7.3 基准测试

记录优化前后同一组 5 条 v3 smoke 用例的：

- `agent_ttft_seconds`
- `agent_first_tool_seconds`
- `agent_total_seconds`

## 8. 风险与回滚

| 风险 | 缓解 |
|------|------|
| `run_agent.AIAgent` 内部状态泄漏 | 每次请求创建新实例，conversation_history=[] |
| `AIAgent` 初始化仍然耗时 | 先实测；如果仍是瓶颈，考虑实例池 |
| deepseek-v4-flash 能力弱于 MiniMax-M3 | 保留 fallback_providers；v3 评测验证质量 |
| MCP 并行导致 DB 压力 | 限制 max_parallel_tools=4 |
| 新路径不稳定 | HermesBridge 保留子进程 fallback |

## 9. 实施阶段

### 阶段 1：HermesRuntime 与 AIAgent 直连（最大 TTFT 收益）

- 新增 `hermes/hermes_runtime.py`
- 修改 `hermes/hermes_bridge.py` 使用 HermesRuntime
- 保留子进程 fallback
- 默认模型改为 `deepseek-v4-flash`，`max_turns: 8`

### 阶段 2：MCP 查询工具并行化

- MCP Server 支持单轮多 tool_call 并行
- SOUL.md 增加并行提示

### 阶段 3：Prompt 与配置调优

- SOUL.md 强化一步规划完整工具链
- 跑基准测试，必要时调整 `max_turns`

### 阶段 4：可观测性完善

- 补充 latency metrics
- Grafana dashboard 增加 Agent 延迟面板

## 10. 决策记录

| 决策 | 选择 | 原因 |
|------|------|------|
| 常驻方案 | 直接调用 `run_agent.AIAgent` | CLI 常驻不可行，`hermes serve` 不适合 chat |
| 部署方式 | Web Adapter 同进程 | 减少网络跳数，改动最小 |
| 实例策略 | 预加载模板 + 每次请求新实例 | 请求隔离，避免状态污染 |
| 工具并行 | LLM parallel tool call + MCP 并发执行 | 利用模型原生能力，改动最小 |
| 默认模型 | `deepseek-v4-flash` | 用户指定，降低推理延迟 |
| 会话历史 | 服务端不维护 | 符合当前接口语义 |
