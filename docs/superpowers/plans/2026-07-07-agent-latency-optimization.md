# Agent 延迟优化 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 MES Agent 从"每次请求启动 Hermes CLI 子进程"改为"Web Adapter 同进程直接调用 `run_agent.AIAgent`"，并支持查询类工具并行执行，显著降低 TTFT。

**Architecture:** 新增 `hermes/hermes_runtime.py` 作为常驻 AIAgent 运行时；`HermesBridge` 优先使用 `HermesRuntime`，失败时 fallback 到原有 CLI 子进程；MCP Server 在 `call_tool` 层并发执行无依赖查询类工具；通过 `config.yaml` 和 `SOUL.md` 调整模型与 prompt。

**Tech Stack:** Python 3.11, FastAPI, Hermes Agent (`run_agent.AIAgent`), FastMCP 2.x, asyncio, Prometheus metrics

## Global Constraints

- 默认模型改为 `deepseek-v4-flash`，provider 为 `deepseek`（已通过 `DEEPSEEK_API_KEY=${OPENAI_API_KEY:-}` 注入）
- `max_turns` 从 `20` 降到 `8`
- `session_id` 仅用于 Langfuse tracing 和语义缓存 key，服务端不维护跨请求对话历史
- 每个 HTTP 请求创建新的 `AIAgent` 实例，传入 `conversation_history=[]`
- 动作类工具（`create_workorder`、`submit_feedback`）必须串行
- 查询类工具最大并发数 `max_parallel_tools=4`
- 保留原有 `hermes chat` 子进程作为 fallback
- 对外 OpenAI 兼容 API `/v1/chat/completions` 保持不变
- Docker 服务名称和端口保持不变：`hermes-agent` 容器，端口 `8650`

---

## Task 1: HermesRuntime 基础结构与配置加载

**Files:**
- Create: `hermes/hermes_runtime.py`
- Modify: `hermes/__init__.py`（如有需要导出符号）
- Test: `tests/hermes/test_hermes_runtime.py`（新建目录/文件）

**Interfaces:**
- Consumes: `hermes-integration/config.yaml`, `.env` credentials (`DEEPSEEK_API_KEY`, `OPENAI_API_KEY`, `OPENAI_BASE_URL`)
- Produces:
  - `HermesRuntime(config_path: str)`
  - `HermesRuntime.chat_stream(message: str, stream_callback: Callable[[str], None]) -> Dict[str, Any]`
  - `HermesRuntime.available() -> bool` — 是否成功加载 `run_agent.AIAgent`

- [ ] **Step 1: Write the failing test**

```python
# tests/hermes/test_hermes_runtime.py
import pytest
from hermes.hermes_runtime import HermesRuntime


def test_runtime_loads_config():
    runtime = HermesRuntime(config_path="hermes-integration/config.yaml")
    assert runtime.available() is True
    assert runtime.default_model == "deepseek-v4-flash"
    assert runtime.max_turns == 8
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
D:\python311\python.exe -m pytest tests/hermes/test_hermes_runtime.py::test_runtime_loads_config -v
```

Expected: FAIL with "HermesRuntime not defined"

- [ ] **Step 3: Write minimal implementation**

```python
# hermes/hermes_runtime.py
"""Hermes Agent 常驻运行时

直接调用 run_agent.AIAgent，避免每次请求启动 hermes chat 子进程。
"""

from __future__ import annotations

import asyncio
import logging
import os
import queue
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)


def _load_yaml_config(config_path: str) -> Dict[str, Any]:
    import yaml
    with open(config_path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@dataclass
class AgentConfig:
    """构造 run_agent.AIAgent 所需的参数"""
    model: str = ""
    provider: str = ""
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    max_iterations: int = 8
    enabled_toolsets: Optional[list] = None
    disabled_toolsets: Optional[list] = None
    verbose_logging: bool = False
    quiet_mode: bool = True
    load_soul_identity: bool = True
    # Hermes 会用 HERMES_HOME 加载 SOUL.md / skills
    hermes_home: str = "/home/appuser/.hermes"

    def to_ai_agent_kwargs(self) -> Dict[str, Any]:
        """转换为 run_agent.AIAgent 接受的 kwargs"""
        kwargs: Dict[str, Any] = {
            "model": self.model,
            "provider": self.provider,
            "max_iterations": self.max_iterations,
            "verbose_logging": self.verbose_logging,
            "quiet_mode": self.quiet_mode,
            "load_soul_identity": self.load_soul_identity,
        }
        if self.api_key:
            kwargs["api_key"] = self.api_key
        if self.base_url:
            kwargs["base_url"] = self.base_url
        if self.enabled_toolsets is not None:
            kwargs["enabled_toolsets"] = self.enabled_toolsets
        if self.disabled_toolsets is not None:
            kwargs["disabled_toolsets"] = self.disabled_toolsets
        return kwargs


class HermesRuntime:
    """常驻 Hermes Agent 运行时"""

    def __init__(self, config_path: str):
        self.config_path = Path(config_path)
        self._agent_config = self._build_agent_config()
        self._available = self._check_available()

    def _build_agent_config(self) -> AgentConfig:
        raw = _load_yaml_config(str(self.config_path))
        return AgentConfig(
            model=raw.get("default_model", "deepseek-v4-flash"),
            provider=raw.get("default_provider", "deepseek"),
            max_iterations=raw.get("max_turns", 8),
            api_key=os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("OPENAI_API_KEY"),
            base_url=os.environ.get("OPENAI_BASE_URL"),
            hermes_home=os.environ.get("HERMES_HOME", "/home/appuser/.hermes"),
        )

    def _check_available(self) -> bool:
        try:
            import run_agent  # noqa: F401
            return True
        except Exception as exc:
            logger.warning("run_agent.AIAgent not available: %s", exc)
            return False

    @property
    def available(self) -> bool:
        return self._available

    @property
    def default_model(self) -> str:
        return self._agent_config.model

    @property
    def max_turns(self) -> int:
        return self._agent_config.max_iterations

    async def chat_stream(
        self,
        message: str,
        stream_callback: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        """流式聊天

        每次调用创建新的 AIAgent 实例，保持请求隔离。
        """
        if not self._available:
            raise RuntimeError("HermesRuntime not available: run_agent.AIAgent import failed")

        import run_agent

        token_queue: queue.Queue[Optional[str]] = queue.Queue()
        done_event = threading.Event()
        error_holder: list = []

        def _sync_stream_callback(text: str) -> None:
            token_queue.put(text)

        def _run_agent() -> None:
            try:
                agent = run_agent.AIAgent(
                    **self._agent_config.to_ai_agent_kwargs(),
                    session_id=None,
                )
                response = agent.chat(
                    message,
                    stream_callback=_sync_stream_callback,
                )
                token_queue.put(None)  # EOF marker
                error_holder.append({"response": response})
            except Exception as exc:
                logger.exception("AIAgent chat failed")
                token_queue.put(None)
                error_holder.append({"error": exc})

        # 在后台线程运行 AIAgent
        thread = threading.Thread(target=_run_agent, daemon=True)
        thread.start()

        # 从主事件循环消费 token 队列，转换为 async generator 行为
        full_response_parts: list[str] = []
        while True:
            try:
                token = await asyncio.to_thread(token_queue.get, timeout=0.1)
            except queue.Empty:
                if done_event.is_set():
                    break
                await asyncio.sleep(0.01)
                continue

            if token is None:
                break
            full_response_parts.append(token)
            if stream_callback:
                stream_callback(token)

        thread.join(timeout=5.0)

        if error_holder and "error" in error_holder[-1]:
            raise error_holder[-1]["error"]

        return {
            "response": "".join(full_response_parts),
            "tool_calls": [],
            "thinking": "",
        }
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```bash
D:\python311\python.exe -m pytest tests/hermes/test_hermes_runtime.py::test_runtime_loads_config -v
```

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add hermes/hermes_runtime.py tests/hermes/test_hermes_runtime.py
D:\python311\python.exe -m git commit -m "feat(hermes): add HermesRuntime for direct AIAgent invocation"
```

---

## Task 2: HermesBridge 接入 HermesRuntime 并保留子进程 Fallback

**Files:**
- Modify: `hermes/hermes_bridge.py`
- Test: `tests/hermes/test_hermes_bridge.py`（已有或新建）

**Interfaces:**
- Consumes: `HermesRuntime` from Task 1
- Produces:
  - `HermesBridge` 新增 `runtime: Optional[HermesRuntime]` 属性
  - `HermesBridge.chat_stream()` 优先使用 runtime，失败时 fallback 到 CLI

- [ ] **Step 1: Write the failing test**

```python
# tests/hermes/test_hermes_bridge.py
import pytest
from hermes.hermes_bridge import HermesBridge, BridgeConfig


@pytest.mark.asyncio
async def test_bridge_uses_runtime_when_available(monkeypatch):
    bridge = HermesBridge(BridgeConfig())
    # 模拟 runtime 可用并返回固定回复
    called = []

    class FakeRuntime:
        available = True
        default_model = "deepseek-v4-flash"
        max_turns = 8

        async def chat_stream(self, message, stream_callback=None):
            called.append(message)
            if stream_callback:
                stream_callback("hello")
            return {"response": "hello", "tool_calls": [], "thinking": ""}

    bridge._runtime = FakeRuntime()

    chunks = []
    async for chunk in bridge.chat_stream("hi", session_id="test"):
        chunks.append(chunk)

    assert called == ["hi"]
    assert any(c.get("type") == "text" and c.get("content") == "hello" for c in chunks)
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
D:\python311\python.exe -m pytest tests/hermes/test_hermes_bridge.py::test_bridge_uses_runtime_when_available -v
```

Expected: FAIL with "HermesBridge has no attribute _runtime"

- [ ] **Step 3: Write minimal implementation**

修改 `hermes/hermes_bridge.py`：

```python
# 在文件顶部 import 区域新增
from .hermes_runtime import HermesRuntime

# 在 HermesBridge.__init__ 中初始化 runtime
class HermesBridge:
    def __init__(self, config: Optional[BridgeConfig] = None):
        self.config = config or BridgeConfig.from_env()
        self._sessions: Dict[str, HermesSession] = {}
        self._lock = asyncio.Lock()
        self._langfuse_client: Optional[LangfuseClient] = LangfuseClient.from_env()
        self._observers: Dict[str, ChatObserver] = {}

        # 初始化常驻运行时（可选；失败不影响 CLI fallback）
        self._runtime: Optional[HermesRuntime] = None
        try:
            project_dir = Path(__file__).resolve().parent.parent
            config_path = project_dir / "hermes-integration" / "config.yaml"
            if config_path.exists():
                self._runtime = HermesRuntime(str(config_path))
        except Exception as exc:
            logger.warning("Failed to initialize HermesRuntime: %s", exc)

    @property
    def runtime_available(self) -> bool:
        return self._runtime is not None and self._runtime.available
```

修改 `HermesBridge.chat_stream`：

```python
    async def chat_stream(
        self,
        message: str,
        session_id: Optional[str] = None,
        store: Optional[Any] = None,
        disable_cache: bool = False,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """流式发送消息，逐块返回"""
        # 优先使用常驻运行时
        if self.runtime_available:
            full_response: list[str] = []
            try:
                result = await self._runtime.chat_stream(
                    message,
                    stream_callback=lambda token: full_response.append(token),
                )
                for token in full_response:
                    yield {"type": "text", "content": token}
                yield {"type": "done"}
                return
            except Exception as exc:
                logger.warning("HermesRuntime chat failed, falling back to CLI: %s", exc)

        # Fallback: 原有 CLI 子进程逻辑（保持不变）
        if not self.hermes_available:
            yield {"type": "error", "message": "Hermes Agent 未安装"}
            return
        # ... 原有代码不变 ...
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```bash
D:\python311\python.exe -m pytest tests/hermes/test_hermes_bridge.py::test_bridge_uses_runtime_when_available -v
```

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add hermes/hermes_bridge.py tests/hermes/test_hermes_bridge.py
D:\python311\python.exe -m git commit -m "feat(hermes): integrate HermesRuntime with CLI fallback"
```

---

## Task 3: Web Adapter Lifespan 改造与就绪状态

**Files:**
- Modify: `hermes/web_adapter.py`
- Test: `tests/hermes/test_web_adapter.py`（已有或新建）

**Interfaces:**
- Consumes: `HermesBridge.runtime_available`
- Produces: `/ready` 和 `/health` 响应中新增 `runtime_available` 字段

- [ ] **Step 1: Write the failing test**

```python
# tests/hermes/test_web_adapter.py
from fastapi.testclient import TestClient
from hermes.web_adapter import create_app


def test_health_reports_runtime_available():
    app = create_app()
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert "runtime_available" in data
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
D:\python311\python.exe -m pytest tests/hermes/test_web_adapter.py::test_health_reports_runtime_available -v
```

Expected: FAIL with "runtime_available not in response"

- [ ] **Step 3: Write minimal implementation**

修改 `hermes/web_adapter.py`：

```python
# /health 路由
    @app.get("/health")
    async def health():
        bridge: HermesBridge = app.state.bridge
        return {
            "status": "ok",
            "service": "hermes-web-adapter",
            "hermes_available": bridge.hermes_available,
            "runtime_available": bridge.runtime_available,
            "hermes_version": bridge.get_version(),
        }

# /ready 路由
    @app.get("/ready")
    async def ready():
        bridge: HermesBridge = app.state.bridge
        if not bridge.hermes_available and not bridge.runtime_available:
            return {"status": "degraded", "reason": "hermes_agent_not_available"}
        return {"status": "ready", "runtime_available": bridge.runtime_available}
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```bash
D:\python311\python.exe -m pytest tests/hermes/test_web_adapter.py::test_health_reports_runtime_available -v
```

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add hermes/web_adapter.py tests/hermes/test_web_adapter.py
D:\python311\python.exe -m git commit -m "feat(hermes): expose runtime_available in health/ready endpoints"
```

---

## Task 4: 配置变更 — 默认模型与 max_turns

**Files:**
- Modify: `hermes-integration/config.yaml`

**Interfaces:**
- Consumes: `.env` 中 `OPENAI_API_KEY` 和 `OPENAI_BASE_URL`
- Produces: 更新后的 `config.yaml`

- [ ] **Step 1: Write the failing test**

```python
# tests/hermes/test_config.py
import yaml


def test_config_uses_deepseek_flash():
    with open("hermes-integration/config.yaml", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    assert cfg["default_model"] == "deepseek-v4-flash"
    assert cfg["default_provider"] == "deepseek"
    assert cfg["max_turns"] == 8
    included = cfg["mcp_servers"]["manufacturing"]["tools"]["include"]
    assert "parallel_query" in included
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
D:\python311\python.exe -m pytest tests/hermes/test_config.py::test_config_uses_deepseek_flash -v
```

Expected: FAIL with assertion error

- [ ] **Step 3: Write minimal implementation**

修改 `hermes-integration/config.yaml`：

```yaml
# 修改前
default_model: MiniMax-M3
default_provider: minimax-cn
max_turns: 20

# 修改后
default_model: deepseek-v4-flash
default_provider: deepseek
max_turns: 8
```

并在 `mcp_servers.manufacturing.tools.include` 列表末尾新增 `- parallel_query`，使 Agent 可以看到该工具。

- [ ] **Step 4: Run test to verify it passes**

Run:
```bash
D:\python311\python.exe -m pytest tests/hermes/test_config.py::test_config_uses_deepseek_flash -v
```

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add hermes-integration/config.yaml tests/hermes/test_config.py
D:\python311\python.exe -m git commit -m "config(hermes): switch default model to deepseek-v4-flash and reduce max_turns to 8"
```

---

## Task 5: SOUL.md Prompt 工程 — 并行工具与一步规划

**Files:**
- Modify: `hermes-integration/SOUL.md`

**Interfaces:**
- Consumes: 无
- Produces: 更新后的 `SOUL.md`（新增"效率原则"章节）

- [ ] **Step 1: Write the failing test**

```python
# tests/hermes/test_soul_md.py

def test_soul_md_contains_parallel_guidance():
    with open("hermes-integration/SOUL.md", encoding="utf-8") as f:
        content = f.read()
    assert "效率原则" in content
    assert "同一轮" in content
    assert "并行执行" in content
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
D:\python311\python.exe -m pytest tests/hermes/test_soul_md.py::test_soul_md_contains_parallel_guidance -v
```

Expected: FAIL

- [ ] **Step 3: Write minimal implementation**

在 `hermes-integration/SOUL.md` 的"工具使用原则"章节后新增：

```markdown
### 效率原则

- 对于相互独立的查询类工具调用，请在同一轮 assistant 消息中一次性全部列出。
- 不要等待每个查询返回后再发起下一个查询；MCP Server 会自动并行执行这些查询。
- 只有在后一个查询依赖前一个查询结果时，才分轮次调用。
- 故障诊断时，先一次性查询所有必要的独立信息（设备状态、传感器趋势、报警历史），再根据结果决定是否需要调用 `query_fault_patterns` 或 `get_equipment_subgraph`。
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```bash
D:\python311\python.exe -m pytest tests/hermes/test_soul_md.py::test_soul_md_contains_parallel_guidance -v
```

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add hermes-integration/SOUL.md tests/hermes/test_soul_md.py
D:\python311\python.exe -m git commit -m "docs(hermes): add parallel tool calling guidance to SOUL.md"
```

---

## Task 6: MCP Server 查询工具并行化

**Files:**
- Create: `mcp_server/parallel.py`
- Modify: `mcp_server/server.py`
- Test: `tests/mcp_server/test_parallel.py`（新建）

**Interfaces:**
- Consumes: 已注册的查询类 tool functions
- Produces:
  - `mcp_parallel_call(name: str, args: dict) -> str` — 单个工具调用包装
  - `execute_parallel_calls(calls: List[Dict[str, Any]], max_concurrency: int = 4) -> List[str]` — 并发执行

- [ ] **Step 1: Write the failing test**

```python
# tests/mcp_server/test_parallel.py
import pytest
import asyncio
from mcp_server.parallel import execute_parallel_calls


@pytest.mark.asyncio
async def test_execute_parallel_calls_runs_concurrently():
    async def slow_tool(**kwargs):
        await asyncio.sleep(0.05)
        return f"result-{kwargs['id']}"

    registry = {"tool_a": slow_tool, "tool_b": slow_tool}
    calls = [
        {"name": "tool_a", "args": {"id": 1}},
        {"name": "tool_b", "args": {"id": 2}},
    ]

    start = asyncio.get_event_loop().time()
    results = await execute_parallel_calls(registry, calls, max_concurrency=4)
    elapsed = asyncio.get_event_loop().time() - start

    assert set(results) == {"result-1", "result-2"}
    assert elapsed < 0.09  # 并行应小于串行 0.1s
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
D:\python311\python.exe -m pytest tests/mcp_server/test_parallel.py::test_execute_parallel_calls_runs_concurrently -v
```

Expected: FAIL with "mcp_server.parallel not found"

- [ ] **Step 3: Write minimal implementation**

```python
# mcp_server/parallel.py
"""MCP 工具并行执行支持

对无依赖的查询类工具并发调用，动作类工具必须串行。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable, Dict, List

logger = logging.getLogger(__name__)

# 允许并行执行的查询类工具
QUERY_TOOL_NAMES = {
    "query_equipment_status",
    "query_sensor_trend",
    "query_alarm_history",
    "query_workorders",
    "query_spare_parts",
    "analyze_quality",
    "query_fault_patterns",
    "get_equipment_subgraph",
    "generate_report",
}

# 必须串行的动作类工具
MUTATING_TOOL_NAMES = {
    "create_workorder",
    "submit_feedback",
}


def is_query_tool(name: str) -> bool:
    return name in QUERY_TOOL_NAMES


def is_mutating_tool(name: str) -> bool:
    return name in MUTATING_TOOL_NAMES


async def execute_parallel_calls(
    registry: Dict[str, Callable[..., Any]],
    calls: List[Dict[str, Any]],
    max_concurrency: int = 4,
) -> List[str]:
    """并发执行一批查询类工具调用

    Args:
        registry: tool_name -> async callable 映射
        calls: 每个元素为 {"name": str, "args": dict}
        max_concurrency: 最大并发数

    Returns:
        与 calls 顺序对应的 JSON 字符串结果列表
    """
    semaphore = asyncio.Semaphore(max_concurrency)

    async def _call_one(idx: int, name: str, args: Dict[str, Any]) -> str:
        async with semaphore:
            tool_fn = registry.get(name)
            if tool_fn is None:
                return json.dumps({"error": f"tool {name} not found"}, ensure_ascii=False)
            try:
                result = await tool_fn(**args)
                return str(result)
            except Exception as exc:
                logger.exception("Parallel tool call failed: %s", name)
                return json.dumps({"error": f"{name} failed: {exc}"}, ensure_ascii=False)

    tasks = [_call_one(i, c["name"], c.get("args", {})) for i, c in enumerate(calls)]
    return await asyncio.gather(*tasks)
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```bash
D:\python311\python.exe -m pytest tests/mcp_server/test_parallel.py::test_execute_parallel_calls_runs_concurrently -v
```

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add mcp_server/parallel.py tests/mcp_server/test_parallel.py
D:\python311\python.exe -m git commit -m "feat(mcp-server): add parallel execution helper for query tools"
```

---

## Task 7: MCP Server 接入并行执行

**Files:**
- Modify: `mcp_server/server.py`
- Test: `tests/mcp_server/test_server_parallel.py`（新建）

**Interfaces:**
- Consumes: `mcp_server.parallel.execute_parallel_calls`
- Produces: 新增 MCP tool `parallel_query`

- [ ] **Step 1: Write the failing test**

```python
# tests/mcp_server/test_server_parallel.py
import pytest
import json
from mcp_server.server import create_server


@pytest.mark.asyncio
async def test_parallel_query_tool_exists():
    server = create_server()
    tools = server._tools
    assert "parallel_query" in tools
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
D:\python311\python.exe -m pytest tests/mcp_server/test_server_parallel.py::test_parallel_query_tool_exists -v
```

Expected: FAIL

- [ ] **Step 3: Write minimal implementation**

在 `mcp_server/server.py` 的 `create_server` 函数中，工具注册区域后新增：

```python
    from .parallel import execute_parallel_calls, is_mutating_tool

    # 构建 tool_name -> wrapper function 映射，供并行执行使用
    tool_registry = {
        "query_equipment_status": query_equipment_status,
        "query_sensor_trend": query_sensor_trend,
        "query_workorders": query_workorders,
        "query_alarm_history": query_alarm_history,
        "query_fault_patterns": query_fault_patterns,
        "query_spare_parts": query_spare_parts,
        "get_equipment_subgraph": get_equipment_subgraph,
        "analyze_quality": analyze_quality,
        "generate_report": generate_report,
    }

    @mcp.tool(name="parallel_query")
    async def parallel_query(calls: list[dict]) -> str:
        """并行执行多个无依赖的查询类工具调用。

        Args:
            calls: 每个元素为 {"name": "tool_name", "args": {...}}

        Returns:
            JSON 字符串，key 为工具名，value 为对应结果。
        """
        if not calls:
            return json.dumps({"error": "calls cannot be empty"}, ensure_ascii=False)

        # 安全检查：禁止动作类工具并行
        sanitized = []
        for c in calls:
            name = c.get("name")
            if is_mutating_tool(name):
                return json.dumps(
                    {"error": f"mutating tool {name} cannot run in parallel_query"},
                    ensure_ascii=False,
                )
            if name not in tool_registry:
                return json.dumps({"error": f"unknown tool {name}"}, ensure_ascii=False)
            sanitized.append({"name": name, "args": c.get("args", {})})

        results = await execute_parallel_calls(tool_registry, sanitized, max_concurrency=4)
        output = {c["name"]: r for c, r in zip(sanitized, results)}
        return json.dumps(output, ensure_ascii=False, default=str)
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```bash
D:\python311\python.exe -m pytest tests/mcp_server/test_server_parallel.py::test_parallel_query_tool_exists -v
```

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add mcp_server/server.py tests/mcp_server/test_server_parallel.py
D:\python311\python.exe -m git commit -m "feat(mcp-server): expose parallel_query tool for concurrent query execution"
```

---

## Task 8: Docker 构建验证

**Files:**
- No file changes
- Uses: `hermes-integration/Dockerfile`, `docker-compose.dev.yml`

**Interfaces:**
- Consumes: 前述代码变更
- Produces: 成功构建的 `hermes-agent` 镜像

- [ ] **Step 1: 构建镜像**

Run:
```powershell
docker compose -p 6 -f docker-compose.dev.yml --profile full build hermes-agent
```

Expected: build completes with no errors

- [ ] **Step 2: 启动服务**

Run:
```powershell
docker compose -p 6 -f docker-compose.dev.yml --profile full up -d hermes-agent
```

Expected: container `hermes-agent-dev` starts and healthcheck passes

- [ ] **Step 3: 验证 health 接口**

Run:
```powershell
$resp = Invoke-RestMethod -Uri http://localhost:8650/health -Method GET; $resp | ConvertTo-Json
```

Expected: JSON contains `"runtime_available": true`

- [ ] **Step 4: Commit**

无新文件，跳过 commit。

---

## Task 9: 端到端基准测试

**Files:**
- No file changes
- Uses: `mfgbrain.evaluation.run_eval --dataset v3 --smoke`

**Interfaces:**
- Consumes: 运行中的 `hermes-agent-dev` 和 MCP Server
- Produces: `evaluation_reports/` 下的 latency 评测报告

- [ ] **Step 1: 运行 v3 smoke 评测**

Run:
```powershell
$env:NO_PROXY="*"; $env:HTTP_PROXY=""; $env:HTTPS_PROXY="";
D:\python311\python.exe -m mfgbrain.evaluation.run_eval --mode http --dataset v3 --smoke --no-upload --max-workers 1
```

Expected: 评测完成，生成 Markdown/JSON 报告

- [ ] **Step 2: 提取 LatencyBudgetMetric 分数**

Run:
```powershell
Get-ChildItem -Path evaluation_reports -Filter "*-metrics.json" | Sort-Object LastWriteTime -Descending | Select-Object -First 1 | Get-Content | ConvertFrom-Json | Select-Object -ExpandProperty metrics | Where-Object { $_.name -eq "LatencyBudgetMetric" }
```

Expected: `applicable_cases > 0`，分数可读取

- [ ] **Step 3: 对比优化前后**

手动记录或截图：
- 优化前 TTFT（来自历史报告，约 50s）
- 优化后 TTFT
- 计算降低比例

- [ ] **Step 4: Commit**

无新文件，跳过 commit。

---

## Self-Review

### 1. Spec coverage

| Spec 要求 | 对应 Task |
|-----------|----------|
| 直接调用 `run_agent.AIAgent` | Task 1, Task 2 |
| Web Adapter 同进程 | Task 3 |
| 默认模型 `deepseek-v4-flash` | Task 4 |
| `max_turns: 8` | Task 4 |
| 查询工具并行 | Task 6, Task 7 |
| SOUL.md 增加并行/一步规划提示 | Task 5 |
| session_id 仅用于 tracing | Task 2 保持 session 管理不变 |
| 保留 CLI fallback | Task 2 |
| 延迟基准测试 | Task 9 |

### 2. Placeholder scan

- 无 "TBD"/"TODO"
- 无 "add appropriate error handling" 等模糊描述
- 每个测试都包含具体断言
- 每个代码修改都包含具体代码块

### 3. Type consistency

- `HermesRuntime.chat_stream` 返回 `Dict[str, Any]`，与 `HermesBridge.chat_stream` 的 chunk 生成保持一致
- `execute_parallel_calls` 输入输出类型一致
- `parallel_query` 工具签名使用 `list[dict]`，与 FastMCP 2.x 兼容

### 4. 潜在风险与后续决策

- **AIAgent 初始化开销**：Task 9 的基准测试会验证。如果创建新实例仍是瓶颈，需要升级为"AIAgent 实例池"方案。
- **并发安全**：Task 1 使用 `threading.Thread` + `queue.Queue` 将同步 callback 转回主事件循环；如果实测不稳定，考虑 `asyncio.Lock` 限制并发或改为实例池。
- **工具并行收益**：取决于 `AIAgent` 内部是否会并发发起多个 tool_call。如果不会，需要在后续迭代中在 Agent 层强制拆分并发。
