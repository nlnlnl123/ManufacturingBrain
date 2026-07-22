"""Hermes Agent 常驻运行时

直接调用 run_agent.AIAgent，避免每次请求启动 hermes chat 子进程。
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


# 制造业 Agent 只启用以下工具集（白名单式启用，而非禁用）：
#   manufacturing   → MCP 制造业工具（MES 时序 + 图谱推理），核心能力
#   clarify         → 歧义意图反问（Ambiguous Intent 指标依赖）
#   memory          → 记忆读写（config.yaml 已开启 memory）
#   context_engine  → 记忆/上下文注入
#   skills          → hermes-skills 技能
# 其余内置工具集（terminal/file/code_execution/search/web/vision/...）保持未启用，
# 既满足最小工具集约束，也彻底移除 execute_code/read_file/terminal/search_files，
# 避免 Agent 用文件工具回读 /tmp/hermes-results 落盘结果而陷入循环卡死。
#
# 为什么用「启用白名单」而不是「禁用黑名单」：
#   Hermes 的工具集是 **复合** 的——``coding`` / ``hermes-*`` 等工具集把
#   clarify / memory / execute_code / read_file / terminal / search_files 打包在一起。
#   若用 disabled_toolsets 逐个禁用，会连 clarify / memory / skills 一起误删；
#   而用 enabled_toolsets 只启用上面 5 个，未启用的工具集（含越界工具）自然不加载，
#   越界工具所在的工具集根本不会被选中。
_ENABLED_TOOLSETS = [
    "manufacturing", "clarify", "memory", "context_engine", "skills",
]


def _get_mimo_api_key() -> Optional[str]:
    """获取单一 MiMo API 密钥。

    读取顺序：MIMO_API_KEY > XIAOMI_API_KEY。
    不再依赖 OPENAI_API_KEY（该环境变量会触发 Hermes 误路由到 OpenRouter）。
    """
    for key in ("MIMO_API_KEY", "XIAOMI_API_KEY"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    return None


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
    ephemeral_system_prompt: Optional[str] = None
    tool_delay: float = 0.0

    def to_ai_agent_kwargs(self) -> Dict[str, Any]:
        """转换为 run_agent.AIAgent 接受的 kwargs"""
        kwargs: Dict[str, Any] = {
            "model": self.model,
            "provider": self.provider,
            "max_iterations": self.max_iterations,
            "verbose_logging": self.verbose_logging,
            "quiet_mode": self.quiet_mode,
            "load_soul_identity": self.load_soul_identity,
            "tool_delay": self.tool_delay,
        }
        if self.api_key:
            kwargs["api_key"] = self.api_key
        if self.base_url:
            kwargs["base_url"] = self.base_url
        if self.enabled_toolsets is not None:
            kwargs["enabled_toolsets"] = self.enabled_toolsets
        if self.disabled_toolsets is not None:
            kwargs["disabled_toolsets"] = self.disabled_toolsets
        if self.ephemeral_system_prompt:
            kwargs["ephemeral_system_prompt"] = self.ephemeral_system_prompt
        return kwargs


class HermesRuntime:
    """常驻 Hermes Agent 运行时

    创建一次 AIAgent 实例，后续请求复用，避免每次请求重载配置/技能/上下文。
    """

    def __init__(self, config_path: str, warmup: bool = True):
        self.config_path = Path(config_path)
        # 同步加载项目 AGENTS.md 作为 system prompt，确保常驻运行时路径也能获得
        # 工具调用规范（尤其是 parallel_query 强制并行规则），否则直接调用 AIAgent
        # 不会自动从 cwd 加载 AGENTS.md。
        self._agents_md_path = self.config_path.with_name("AGENTS.md")
        self._system_prompt = self._load_agents_md()
        self._agent_config = self._build_agent_config()
        self._discover_mcp_tools()
        self._register_hooks()
        self._available = self._check_available()

        if warmup and self._available:
            self._warmup()

        # ── 原生会话历史存储（替代旧的文本前缀注入）──
        # 每个 session_id 对应一份完整的 OpenAI 风格 messages（含 tool 调用循环），
        # 下一轮作为 conversation_history 传给 AIAgent.run_conversation，
        # 由 Hermes 框架原生地做上下文压缩 / 接管，无需我们手工拼前缀。
        # 调用方（评测 / HTTP）显式传入 history 时以调用方为准（权威），
        # 否则使用这里按 session_id 累积的历史（生产流式会话连续性）。
        self._histories: Dict[str, List[Dict[str, Any]]] = {}
        self._history_lock = asyncio.Lock()

    # provider → 环境变量名映射
    _PROVIDER_KEY_ENV = {
        "deepseek": "DEEPSEEK_API_KEY",
        "mimo-cn": "MIMO_API_KEY",
        "mimo": "MIMO_API_KEY",
        "minimax-cn": "MINIMAX_CN_API_KEY",
        "openai": "XIAOMI_API_KEY",
        "xiaomi": "XIAOMI_API_KEY",
    }

    def _load_agents_md(self) -> Optional[str]:
        """加载 AGENTS.md 作为额外 system prompt。

        优先使用与 config.yaml 同目录的 AGENTS.md（容器内为 /home/appuser/.hermes/AGENTS.md）。
        若不存在则静默跳过，避免本地开发环境因缺少文件而崩溃。
        """
        if not self._agents_md_path.exists():
            logger.debug("AGENTS.md not found at %s, skipping system prompt injection", self._agents_md_path)
            return None
        try:
            content = self._agents_md_path.read_text(encoding="utf-8")
            logger.info("Loaded AGENTS.md as system prompt (%d chars)", len(content))
            return content
        except Exception as exc:
            logger.warning("Failed to load AGENTS.md: %s", exc)
            return None

    def _resolve_api_key(self, key_env: str) -> Optional[str]:
        """解析 provider 对应的 API key。MiMo / xiaomi provider 统一走单一秘钥。"""
        if key_env in ("MIMO_API_KEY", "XIAOMI_API_KEY"):
            return _get_mimo_api_key()

        api_key = os.environ.get(key_env)
        if not api_key:
            api_key = os.environ.get("XIAOMI_API_KEY") or os.environ.get("MIMO_API_KEY")
        return api_key

    def _build_agent_config(self) -> AgentConfig:
        raw = _load_yaml_config(str(self.config_path))

        # 兼容新旧 config 格式：优先 model.provider/name，回退 default_provider/default_model
        model_cfg = raw.get("model", {})
        if isinstance(model_cfg, dict):
            provider = model_cfg.get("provider") or raw.get("default_provider", "deepseek")
            model = model_cfg.get("name") or raw.get("default_model", "deepseek-v4-flash")
        else:
            provider = raw.get("default_provider", "deepseek")
            model = raw.get("default_model", "deepseek-v4-flash")

        key_env = self._PROVIDER_KEY_ENV.get(provider, "XIAOMI_API_KEY")
        api_key = self._resolve_api_key(key_env)
        if not api_key:
            logger.warning("未找到 provider %s 对应的 API key（%s）", provider, key_env)

        # base_url：优先 OPENAI_BASE_URL 环境变量，其次从 config model 段读取
        base_url = os.environ.get("OPENAI_BASE_URL")
        if not base_url and isinstance(model_cfg, dict):
            base_url = model_cfg.get("base_url")

        return AgentConfig(
            model=model,
            provider=provider,
            max_iterations=raw.get("max_turns", 8),
            api_key=api_key,
            base_url=base_url,
            ephemeral_system_prompt=self._system_prompt,
            # BUGFIX 2026-07-14: 白名单式启用工具集，仅保留制造业 MCP + 必要内置。
            #   之前 disabled_toolsets=raw.get("default_toolsets")=[] 因框架
            #   `if disabled_toolsets:` 对空列表为假而"禁用失效"，反而加载全部内置
            #   工具（execute_code/read_file/terminal/search_files），导致 eval 越界
            #   扣分与回读 /tmp/hermes-results 的循环卡死。现改为启用白名单，
            #   未列出的工具集（含越界工具）根本不加载。
            enabled_toolsets=_ENABLED_TOOLSETS,
        )

    def _check_available(self) -> bool:
        try:
            import run_agent  # noqa: F401
            return True
        except Exception as exc:
            logger.warning("run_agent.AIAgent not available: %s", exc)
            return False

    def _register_hooks(self) -> None:
        """注册 ~/.hermes/config.yaml 中配置的 shell hooks。

        CLI 路径（main.py）会自行注册，但运行时路径（HermesRuntime）不经过 CLI，
        需手动注册才能让 pre_llm_call / pre_tool_call 等钩子在 Agent 生命周期中生效。
        """
        try:
            from agent.shell_hooks import register_from_config

            raw = _load_yaml_config(str(self.config_path))
            registered = register_from_config(raw, accept_hooks=True)
            if registered:
                logger.info("Shell hooks registered: %d", len(registered))
            else:
                logger.debug("No shell hooks configured in config.yaml")
        except Exception as exc:
            logger.warning("Shell hook registration failed: %s", exc)

    def _discover_mcp_tools(self) -> None:
        """触发 Hermes MCP 工具发现

        run_agent.AIAgent 本身不会自动加载 config.yaml 中的 mcp_servers；
        Hermes CLI 在启动时会调用 discover_mcp_tools() 将 MCP 工具注册到全局。
        直接调用 AIAgent 前必须同步完成这一步骤。

        BUGFIX 2026-07-17: 必须在独立线程中执行。
        discover_mcp_tools() 内部会自行 asyncio.run()/anyio TaskGroup；
        若直接在当前（uvicorn lifespan）已运行的事件循环内调用，会触发
        "unhandled errors in a TaskGroup" 并杀死 worker 进程，导致容器崩溃重启循环、
        8650 永远 bind 不上。放到无运行中循环的独立线程中即可正常完成
        （已手动验证：单独执行可成功发现全部 12 个 MCP 工具）。
        同时以超时 + BaseException 兜底，确保发现过程绝不阻塞或拖垮启动。
        """
        try:
            from tools.mcp_tool import discover_mcp_tools

            box: Dict[str, Any] = {}

            def _run() -> None:
                try:
                    box["tools"] = discover_mcp_tools()
                except BaseException as exc:  # noqa: BLE001 — 必须兜住 anyio TaskGroup 等非 Exception
                    box["error"] = exc

            worker = threading.Thread(target=_run, name="mcp-discover", daemon=True)
            worker.start()
            worker.join(timeout=90)

            if worker.is_alive():
                logger.warning("MCP tool discovery timed out (90s); continuing without MCP tools")
                return
            if "error" in box:
                logger.warning("MCP tool discovery failed: %s", box["error"])
                return
            logger.info("MCP tool discovery completed: %d tools", len(box.get("tools", [])))
        except Exception as exc:
            logger.warning("MCP tool discovery failed: %s", exc)

    def _ensure_agent(
        self,
        session_id: Optional[str] = None,
        tool_start_callback: Optional[Callable] = None,
        tool_complete_callback: Optional[Callable] = None,
        thinking_callback: Optional[Callable] = None,
    ) -> Any:
        """每次请求创建新的 AIAgent，但复用同一 session_id 触发 Hermes 原生会话管理

        - session_id 非 None 时，框架会把本轮 messages 持久化到 SessionDB，
          并对传入的 conversation_history 做原生上下文压缩 / 接管。
        - MCP 发现/配置已单例缓存，回调由调用方提供（per-request 闭包，
          捕获当前请求的 event_queue），避免后台线程中的事件循环错乱。
        """
        import run_agent
        kwargs = self._agent_config.to_ai_agent_kwargs()
        kwargs["session_id"] = session_id
        if tool_start_callback is not None:
            kwargs["tool_start_callback"] = tool_start_callback
        if tool_complete_callback is not None:
            kwargs["tool_complete_callback"] = tool_complete_callback
        if thinking_callback is not None:
            kwargs["thinking_callback"] = thinking_callback
        return run_agent.AIAgent(**kwargs)

    # ── 会话历史（原生多轮）管理 ──
    # 注意：AIAgent.chat() 不会在实例间保留历史，run_conversation 仅以调用方传入的
    # conversation_history 作为种子（agent/turn_context.py: messages = list(conversation_history)）。
    # 因此由运行时在内存中按 session_id 维护完整 messages，下一轮回灌给框架，
    # 框架据此做内置上下文压缩，实现"原生会话管理"且无需我们手工拼文本前缀。

    def get_or_create_session(self, session_id: Optional[str]) -> str:
        """规范化 session_id：为 None 时生成新 id"""
        return session_id or str(uuid.uuid4())[:12]

    def get_history(self, session_id: str) -> List[Dict[str, Any]]:
        """取某会话的当前完整 messages（无则空列表）"""
        return self._histories.get(session_id) or []

    def set_history(self, session_id: str, messages: List[Dict[str, Any]]) -> None:
        """写回某会话的完整 messages（来自 run_conversation 返回值）"""
        self._histories[session_id] = list(messages) if messages else []

    def get_user_history(self, session_id: str) -> List[str]:
        """取某会话中历史 user 消息内容，供意图网关做歧义判断 / 设备继承"""
        return [
            m.get("content", "")
            for m in self._histories.get(session_id, [])
            if m.get("role") == "user"
        ]

    def _warmup(self) -> None:
        """预热：触发一次最小化 LLM 调用，建立连接并预热 tokenization/推理缓存

        BUGFIX 2026-07-17: 必须在独立线程中执行并兜住 BaseException。
        agent.chat() 内部会自行 asyncio.run()/anyio TaskGroup；若直接在当前
        （uvicorn lifespan）已运行的事件循环内调用，MCP 连接瞬时失败时抛出的
        anyio TaskGroup 异常会以 BaseException 形式逃逸（普通 except Exception
        抓不住），直接杀死 worker 进程，导致容器崩溃重启循环、8650 永不 bind。
        放到无运行中循环的独立线程中即可正常完成；并以超时 + BaseException 兜底，
        确保预热失败也绝不阻塞或拖垮启动。
        """
        try:
            import run_agent

            box: Dict[str, Any] = {}

            def _run() -> None:
                try:
                    start = time.time()
                    agent = run_agent.AIAgent(
                        **self._agent_config.to_ai_agent_kwargs(),
                        session_id=None,
                    )
                    # 触发一次最小化 LLM 调用，建立连接并预热 tokenization/推理缓存
                    agent.chat("hi", stream_callback=lambda _: None)
                    box["ms"] = (time.time() - start) * 1000
                except BaseException as exc:  # noqa: BLE001 — 必须兜住 anyio TaskGroup 等非 Exception
                    box["error"] = exc

            worker = threading.Thread(target=_run, name="hermes-warmup", daemon=True)
            worker.start()
            worker.join(timeout=120)

            if worker.is_alive():
                logger.warning("HermesRuntime warmup timed out (120s); continuing without warmup")
                return
            if "error" in box:
                logger.warning("HermesRuntime warmup failed: %s", box["error"])
                return
            logger.info("HermesRuntime warmup completed in %.0fms", box.get("ms", 0))
        except Exception as exc:
            logger.warning("HermesRuntime warmup setup failed: %s", exc)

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
        session_id: Optional[str] = None,
        conversation_history: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """流式聊天（原生会话管理）

        通过 session_id + conversation_history 把多轮上下文交给 Hermes 框架原生处理：
        框架会在 conversation_history 过长时自动做上下文压缩 / 接管，无需我们手工拼前缀。
        单一秘钥模式：遇到 402 直接抛出异常，不再轮转重试。
        """
        if not self._available:
            raise RuntimeError("HermesRuntime not available: run_agent.AIAgent import failed")

        return await self._chat_stream_once(
            message, stream_callback, session_id, conversation_history
        )

    async def _chat_stream_once(
        self,
        message: str,
        stream_callback: Optional[Callable[[str], None]] = None,
        session_id: Optional[str] = None,
        conversation_history: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """单次流式聊天（Hermes 原生会话：conversation_history 回灌 + 框架压缩）"""
        sid = self.get_or_create_session(session_id)
        # 调用方未显式传入历史时，使用本运行时按 sid 累积的历史
        effective_history = (
            conversation_history if conversation_history is not None
            else self.get_history(sid)
        )

        loop = asyncio.get_running_loop()
        # 统一事件队列：token / tool_start / tool_complete / done
        event_queue: asyncio.Queue[Optional[Tuple[str, Any]]] = asyncio.Queue()
        result_holder: Dict[str, Any] = {}

        def _emit(event_type: str, payload: Any) -> None:
            loop.call_soon_threadsafe(event_queue.put_nowait, (event_type, payload))

        def _sync_stream_callback(text: str) -> None:
            _emit("token", text)

        def _thinking_callback(text: str) -> None:
            _emit("thinking", text)

        def _tool_start_callback(tool_call_id: str, name: str, args: Any) -> None:
            _emit("tool_start", {"id": tool_call_id, "name": name, "args": args})

        def _tool_complete_callback(tool_call_id: str, name: str, args: Any, result: Any) -> None:
            _emit("tool_complete", {"id": tool_call_id, "name": name, "args": args, "result": result})

        def _run_agent() -> None:
            try:
                agent = self._ensure_agent(
                    sid,
                    tool_start_callback=_tool_start_callback,
                    tool_complete_callback=_tool_complete_callback,
                    thinking_callback=_thinking_callback,
                )
                # 原生会话：把历史作为 conversation_history 传入，框架自行压缩/接管
                res = agent.run_conversation(
                    message,
                    conversation_history=effective_history,
                    stream_callback=_sync_stream_callback,
                )
                # 回存完整 messages，供下一轮作为 conversation_history
                self.set_history(sid, res.get("messages", []))
                result_holder["response"] = res.get("final_response", "")
            except Exception as exc:
                logger.exception("AIAgent chat failed")
                result_holder["error"] = exc
            finally:
                _emit("done", None)

        # 在后台线程运行 AIAgent，避免阻塞事件循环
        task = asyncio.create_task(asyncio.to_thread(_run_agent))

        full_response_parts: list[str] = []
        tool_calls: list[Dict[str, Any]] = []
        tool_results: list[Dict[str, Any]] = []
        while True:
            event = await event_queue.get()
            if event is None:
                break
            event_type, payload = event
            if event_type == "token":
                full_response_parts.append(payload)
                if stream_callback:
                    stream_callback(payload)
            elif event_type == "tool_start":
                tool_calls.append(payload)
            elif event_type == "tool_complete":
                tool_results.append(payload)
            elif event_type == "done":
                break

        await task

        if "error" in result_holder:
            raise result_holder["error"]

        return {
            "response": "".join(full_response_parts),
            "tool_calls": tool_calls,
            "tool_results": tool_results,
            "thinking": "",
        }

    async def chat_stream_events(
        self,
        message: str,
        session_id: Optional[str] = None,
        conversation_history: Optional[List[Dict[str, Any]]] = None,
    ):
        """异步生成器：实时 yield 事件字典，供 SSE 流式输出（原生会话管理）。

        事件类型：{"type": "text"/"tool_call"/"tool_result"/"thinking"/"done"/"error", ...}

        与 chat_stream 不同，本方法不等待完整响应，而是随着 Agent 执行
        逐步 yield 事件，使 TTFT 反映真实的首个事件到达时间。
        多轮上下文由 session_id + conversation_history 交给框架原生处理。
        """
        if not self._available:
            yield {"type": "error", "message": "HermesRuntime not available"}
            return

        sid = self.get_or_create_session(session_id)
        effective_history = (
            conversation_history if conversation_history is not None
            else self.get_history(sid)
        )

        loop = asyncio.get_running_loop()
        event_queue: asyncio.Queue[Optional[Tuple[str, Any]]] = asyncio.Queue()

        def _emit(event_type: str, payload: Any) -> None:
            loop.call_soon_threadsafe(event_queue.put_nowait, (event_type, payload))

        def _sync_stream_callback(text: str) -> None:
            _emit("token", text)

        def _thinking_callback(text: str) -> None:
            _emit("thinking", text)

        def _tool_start_callback(tool_call_id: str, name: str, args: Any) -> None:
            _emit("tool_start", {"id": tool_call_id, "name": name, "args": args})

        def _tool_complete_callback(tool_call_id: str, name: str, args: Any, result: Any) -> None:
            _emit("tool_complete", {"id": tool_call_id, "name": name, "args": args, "result": result})

        def _run_agent() -> None:
            try:
                agent = self._ensure_agent(
                    sid,
                    tool_start_callback=_tool_start_callback,
                    tool_complete_callback=_tool_complete_callback,
                    thinking_callback=_thinking_callback,
                )
                res = agent.run_conversation(
                    message,
                    conversation_history=effective_history,
                    stream_callback=_sync_stream_callback,
                )
                self.set_history(sid, res.get("messages", []))
                _emit("final_response", res.get("final_response", ""))
            except Exception as exc:
                logger.exception("AIAgent chat failed")
                _emit("error", str(exc))
            finally:
                _emit("done", None)

        # 在后台线程运行 AIAgent
        task = asyncio.create_task(asyncio.to_thread(_run_agent))

        try:
            while True:
                event = await event_queue.get()
                if event is None:
                    continue
                event_type, payload = event
                if event_type == "token":
                    yield {"type": "text", "content": payload}
                elif event_type == "thinking":
                    yield {"type": "thinking", "content": payload}
                elif event_type == "tool_start":
                    yield {"type": "tool_call", **payload}
                elif event_type == "tool_complete":
                    yield {"type": "tool_result", **payload}
                elif event_type == "final_response":
                    pass  # 已经通过 token 事件逐步输出了
                elif event_type == "error":
                    yield {"type": "error", "message": payload}
                elif event_type == "done":
                    yield {"type": "done"}
                    break
        finally:
            # 确保后台任务完成
            await task
