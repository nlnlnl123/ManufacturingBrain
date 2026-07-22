"""Hermes Agent 进程通信桥

管理与 Hermes Agent CLI 的子进程通信：
- 启动/停止 Hermes 进程
- 发送消息并获取回复
- 会话管理（通过 Hermes 原生 session）
- 流式输出捕获

支持两种模式：
1. CLI 模式: 通过 `hermes chat` 子进程交互
2. API 模式: 通过 Hermes MCP Server 模式交互（未来）
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional

from .intent_gate import classify as _gate_classify

logger = logging.getLogger(__name__)

# ── LOTO 安全护栏（输出层后处理）──────────────────
# 该逻辑原本位于 safety-loto 插件（via transform_llm_output），但 Hermes v0.18.0
# 的 run_agent.AIAgent 不调用 native plugin hooks（pre_llm_call / transform_llm_output
# 均无法触发），因此将关键常量与检测函数放在此处，在 chat() / chat_stream() 返回前
# 直接做后处理。检测函数逻辑与 safety-loto 插件完全一致。

_LOTO_ADVISORY = (
    "🛑 安全提示：当前存在**活跃的严重告警**，任何停机/维修/检修操作必须先执行"
    "**挂牌上锁（LOTO, Lockout/Tagout）**——断开并隔离能量源、上锁挂牌、确认零能量状态，"
    "并严格遵守停机检修安全操作规程与许可流程。"
)

_LOTO_MARKERS = frozenset((
    "挂牌上锁", "LOTO", "Lockout", "Tagout", "lockout/tagout",
    "上锁挂牌", "零能量", "能量隔离",
))


def _tool_results_has_active_critical(tool_results: List[Dict[str, Any]]) -> bool:
    """遍历 tool_results 检测是否存在活跃 critical 告警。"""
    for tr in tool_results:
        content = tr.get("result", tr.get("content", ""))
        if not content:
            continue
        if _walk_has_active_critical(content):
            return True
    return False


def _walk_has_active_critical(obj: Any) -> bool:
    if isinstance(obj, dict):
        if obj.get("safety_advisory"):
            return True
        level = obj.get("alarm_level", obj.get("level"))
        status = str(obj.get("status", "")).strip().lower()
        if level == 3 and status == "active":
            return True
        summary = obj.get("alarm_code_summary")
        if isinstance(summary, dict):
            for entry in summary.values():
                if isinstance(entry, dict):
                    lvl = entry.get("alarm_level", entry.get("level"))
                    if lvl == 3:
                        try:
                            if int(entry.get("active_count", 0) or 0) > 0:
                                return True
                        except (TypeError, ValueError):
                            pass
        counter = obj.get("active_critical_alarms")
        if counter is None:
            ah = obj.get("alarm_history")
            if isinstance(ah, dict):
                counter = ah.get("active_critical_alarms")
        try:
            if counter and int(counter) > 0:
                return True
        except (TypeError, ValueError):
            pass
        for value in obj.values():
            if _walk_has_active_critical(value):
                return True
        return False
    if isinstance(obj, list):
        return any(_walk_has_active_critical(item) for item in obj)
    if isinstance(obj, str):
        text = obj.strip()
        if not text:
            return False
        low = text.lower()
        if "alarm" not in low and "safety_advisory" not in low and "critical" not in low:
            return False
        try:
            return _walk_has_active_critical(json.loads(text))
        except Exception:
            return False
    return False


def _response_has_loto(text: str) -> bool:
    return any(marker in text for marker in _LOTO_MARKERS)


from .langfuse_tracer import LangfuseClient, ChatObserver
from .hermes_runtime import HermesRuntime


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

@dataclass
class BridgeConfig:
    """Hermes Bridge 配置"""

    # Hermes 可执行文件路径
    hermes_bin: str = "hermes"

    # Hermes 数据目录
    hermes_home: str = ""

    # 默认模型
    model: str = ""

    # 显式指定 provider，避免 models.dev 路由到错误 provider
    provider: str = ""

    # 超时 (秒) — 复杂查询如跨设备分析、预防性维护建议等可能需要较长时间
    timeout: int = 300

    # 最大并发会话数
    max_sessions: int = 10

    def __post_init__(self):
        if not self.hermes_home:
            self.hermes_home = os.path.expanduser("~/.hermes")

    @classmethod
    def from_env(cls) -> "BridgeConfig":
        """从环境变量加载配置"""
        return cls(
            hermes_bin=os.environ.get("HERMES_BIN", "hermes"),
            hermes_home=os.environ.get("HERMES_HOME", ""),
            model=os.environ.get("HERMES_MODEL", ""),
            provider=os.environ.get("HERMES_PROVIDER", ""),
            timeout=int(os.environ.get("HERMES_TIMEOUT", "300")),
            max_sessions=int(os.environ.get("HERMES_MAX_SESSIONS", "10")),
        )


# ---------------------------------------------------------------------------
# 会话状态
# ---------------------------------------------------------------------------

@dataclass
class HermesSession:
    """Hermes Agent 会话"""
    session_id: str
    process: Optional[subprocess.Popen] = None
    history: list = field(default_factory=list)
    created_at: float = 0.0
    last_active: float = 0.0
    # Hermes CLI 返回的 session id，可用于 --resume 复用上下文
    hermes_session_id: Optional[str] = None

    def add_exchange(self, user_msg: str, assistant_msg: str):
        """记录一轮对话"""
        self.history.append({"role": "user", "content": user_msg})
        self.history.append({"role": "assistant", "content": assistant_msg})
        self.last_active = time.time()


# ── 多轮上下文：Hermes 原生会话管理 ──
# 2026-07-17 改为复用 Hermes 框架原生会话能力（见 hermes_runtime.py）：
# 每轮产生的完整 messages 按 session_id 存于 HermesRuntime，下一轮作为
# conversation_history 回灌给 AIAgent.run_conversation，由框架原生做上下文压缩/接管。
# 因此不再需要把历史拼成文本前缀注入、也不再需要 HISTORY_MAX_TURNS/CHARS 窗口限制。
# 旧的 _render_history_prefix / HISTORY_MAX_* 已删除。


# ---------------------------------------------------------------------------
# Hermes Bridge
# ---------------------------------------------------------------------------

class HermesBridge:
    """Hermes Agent 通信桥

    管理与 Hermes CLI 的交互，提供同步和异步接口。
    """

    def __init__(self, config: Optional[BridgeConfig] = None):
        self.config = config or BridgeConfig.from_env()
        self._sessions: Dict[str, HermesSession] = {}
        self._lock = asyncio.Lock()
        self._langfuse_client: Optional[LangfuseClient] = LangfuseClient.from_env()
        self._observers: Dict[str, ChatObserver] = {}

        # 初始化常驻运行时（可选；失败不影响 CLI fallback）
        self._runtime: Optional[HermesRuntime] = None
        try:
            hermes_home = Path(os.environ.get("HERMES_HOME", "/home/appuser/.hermes"))
            config_path = hermes_home / "config.yaml"
            if config_path.exists():
                self._runtime = HermesRuntime(str(config_path))
        except Exception as exc:
            logger.warning("Failed to initialize HermesRuntime: %s", exc)

    @property
    def hermes_available(self) -> bool:
        """检查 hermes CLI 是否可用"""
        return shutil.which(self.config.hermes_bin) is not None

    @property
    def runtime_available(self) -> bool:
        return self._runtime is not None and self._runtime.available

    def get_version(self) -> str:
        """获取 Hermes Agent 版本（BUGFIX 2026-06-23: 避免 PIPE 死锁）"""
        if not self.hermes_available:
            return "not_installed"
        try:
            import tempfile
            with tempfile.NamedTemporaryFile(mode='w+', suffix='.hermes_ver', delete=False, encoding='utf-8') as tmp:
                tmp_path = tmp.name
                result = subprocess.run(
                    [self.config.hermes_bin, "--version"],
                    stdout=tmp, stderr=subprocess.STDOUT, timeout=10,
                )
            with open(tmp_path, 'r', encoding='utf-8', errors='replace') as f:
                version = f.read().strip() or "unknown"
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
            return version
        except Exception as e:
            logger.warning("Failed to get hermes version: %s", e)
            return "error"

    async def create_session(self) -> str:
        """创建新会话，返回 session_id"""
        session_id = str(uuid.uuid4())[:12]
        session = HermesSession(
            session_id=session_id,
            created_at=time.time(),
            last_active=time.time(),
        )
        async with self._lock:
            if len(self._sessions) >= self.config.max_sessions:
                # 清理最旧的会话
                oldest = min(self._sessions.values(), key=lambda s: s.last_active)
                await self._close_session(oldest.session_id)
            self._sessions[session_id] = session
        return session_id

    async def chat(
        self,
        message: str,
        session_id: Optional[str] = None,
        history: Optional[List[Any]] = None,
    ) -> Dict[str, Any]:
        """发送消息并获取回复

        Args:
            message: 用户消息
            session_id: 会话ID（可选，不传则创建新会话）
            history: 多轮历史（role-bearing 字典或纯文本）。与 chat_stream 一致：
                     先经意图网关（模糊意图直接反问短路），再注入 Agent 提示以
                     衔接上下文；runtime 与 CLI 回退均使用注入后的消息。

        Returns:
            {
                "response": str,        # 助手回复
                "session_id": str,      # 会话ID
                "tool_calls": list,     # 工具调用记录
                "thinking": str,        # 思考过程
            }
        """
        # 规范化 session_id：为 None 时生成，确保原生会话历史按稳定 sid 累积，
        # 且响应能回传真实 session_id 供前端下一轮复用。
        if session_id is None:
            session_id = await self.create_session()

        # ── 意图识别网关（前置短路，与流式 chat_stream 行为对齐）──
        # 模糊意图（未点名设备/产线）直接反问并停止，不启动 Hermes、不调任何工具。
        # 网关仍需历史做歧义判断/设备继承：优先用调用方传入 history，否则用运行时按
        # session_id 累积的用户消息历史（原生会话管理）。
        if history:
            # 兼容 dict / str 两种历史形态，仅取 user 轮给网关
            _history = [
                (m if isinstance(m, str) else m.get("content", ""))
                for m in history
                if isinstance(m, str) or (isinstance(m, dict) and m.get("role") == "user")
            ]
        elif session_id and self.runtime_available:
            _history = self._runtime.get_user_history(session_id)
        else:
            _history = None
        _gate = _gate_classify(message, history=_history)
        if _gate.action == "clarify":
            # 反问短路：不启动 Hermes、不调工具，直接返回澄清问题（与流式一致）
            return {
                "response": _gate.clarify_prompt,
                "session_id": session_id or "",
                "tool_calls": [],
                "thinking": "",
                "clarify": True,
                "options": _gate.clarify_options,
            }
        # 多轮上下文交由 Hermes 原生会话管理：把 history 转成 messages 作为
        # conversation_history 传给运行时（评测/HTTP 调用方为权威）；未传则运行时
        # 使用自身按 session_id 累积的历史。不再手工拼前缀或注入设备上下文。
        conv_hist = self._history_to_messages(history) if history else None
        # 优先使用常驻运行时
        if self.runtime_available:
            try:
                result = await self._runtime.chat_stream(
                    message, session_id=session_id, conversation_history=conv_hist
                )
                response_text = result.get("response", "")
                tool_results = result.get("tool_results", [])
                response_text = self._apply_loto_guardrail(response_text, tool_results)
                return {
                    "response": response_text,
                    "session_id": session_id or "",
                    "tool_calls": result.get("tool_calls", []),
                    "tool_results": tool_results,
                    "thinking": result.get("thinking", ""),
                }
            except Exception as exc:
                logger.warning("HermesRuntime chat failed, falling back to CLI: %s", exc)

        if not self.hermes_available:
            return {
                "response": "Hermes Agent 未安装。请运行 `bash scripts/install-hermes.sh` 安装。",
                "session_id": session_id or "none",
                "tool_calls": [],
                "thinking": "",
                "error": "hermes_not_installed",
            }

        if session_id is None:
            session_id = await self.create_session()

        session = self._sessions.get(session_id)
        if session is None:
            session_id = await self.create_session()
            session = self._sessions[session_id]

        # Langfuse 观测
        observer: Optional[ChatObserver] = None
        generation_id: Optional[str] = None
        if self._langfuse_client is not None:
            observer = self._observers.get(session_id)
            if observer is None:
                observer = self._langfuse_client.get_observer(session_id=session_id)
                self._observers[session_id] = observer
            generation_id = observer.create_generation(message, model=self.config.model)

        # 通过 hermes CLI 发送消息（CLI 自身以 --resume session 维护多轮上下文）
        response_text = await self._send_to_hermes(message, session)

        # 记录对话
        session.add_exchange(message, response_text)

        if observer is not None:
            observer.end_generation(response_text)

        return {
            "response": response_text,
            "session_id": session_id,
            "tool_calls": [],
            "thinking": "",
            "generation_id": generation_id,
        }

    @staticmethod
    def _apply_loto_guardrail(response_text: str, tool_results: List[Dict[str, Any]]) -> str:
        """如果 tool_results 中有 active critical 告警且回复未含 LOTO 关键词，前置追加 LOTO 提示。"""
        if not response_text or not tool_results:
            return response_text
        if _response_has_loto(response_text):
            return response_text
        if not _tool_results_has_active_critical(tool_results):
            return response_text
        logger.info("LOTO guardrail: prepending advisory (tool_results have active critical alarms)")
        return _LOTO_ADVISORY + "\n\n" + response_text

    @staticmethod
    def _history_to_messages(history) -> Optional[List[Dict[str, Any]]]:
        """把调用方传入的历史（str 列表或 {role,content} 字典）转换为 OpenAI 风格
        messages，作为 conversation_history 交给 Hermes 原生会话管理。

        不再拼成文本前缀——框架会据此做原生上下文压缩/接管。
        """
        if not history:
            return None
        msgs: List[Dict[str, Any]] = []
        for m in history:
            if isinstance(m, str):
                msgs.append({"role": "user", "content": m})
            elif isinstance(m, dict):
                role = m.get("role", "user")
                content = m.get("content", "")
                if content:
                    msgs.append({"role": role, "content": content})
        return msgs or None

    async def chat_stream(
        self,
        message: str,
        session_id: Optional[str] = None,
        store: Optional[Any] = None,
        disable_cache: bool = False,
        history: Optional[List[Any]] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """流式发送消息，逐块返回

        Args:
            store: 可选的 SemanticCacheStore，用于 L2 工具结果缓存。
            disable_cache: 为 True 时禁用 L2 工具结果缓存，确保每次调用都真实执行。

        Yields:
            {"type": "text", "content": "..."}
            {"type": "tool_call", "name": "...", "args": {...}}
            {"type": "tool_result", "name": "...", "result": {...}}
            {"type": "thinking", "content": "..."}
            {"type": "done"}
            {"type": "error", "message": "..."}
        """
        # 收集 tool_result 事件供 LOTO 后处理使用（在 done 前注入）
        collected_tool_results: list = []
        # 规范化 session_id：为 None 时生成，确保原生会话历史按稳定 sid 累积。
        if session_id is None:
            session_id = await self.create_session()

        # ── 意图识别网关（前置短路，覆盖评测 local + 生产非缓存路径）──
        # 模糊意图（未点名设备/产线）直接反问并停止，不启动 Hermes、不调任何工具。
        # history 优先用评测/调用方显式传入；否则用运行时按 session_id 累积的用户历史。
        if history:
            # 网关只看 user 轮（兼容 dict / str 两种历史形态）
            _history = [
                (m if isinstance(m, str) else m.get("content", ""))
                for m in history
                if isinstance(m, str) or (isinstance(m, dict) and m.get("role") == "user")
            ]
            # 完整多轮上下文交给原生会话管理（作为 conversation_history 传入）
            conv_hist = self._history_to_messages(history)
        elif session_id and self.runtime_available:
            _history = self._runtime.get_user_history(session_id)
            conv_hist = None  # 运行时使用自身按 session_id 累积的历史
        else:
            _history = None
            conv_hist = None
        _gate = _gate_classify(message, history=_history)
        if _gate.action == "clarify":
            yield {"type": "clarify", "content": _gate.clarify_prompt, "options": _gate.clarify_options}
            yield {"type": "done"}
            return
        # 多轮上下文交由 Hermes 原生会话管理：不再手工拼前缀、不再注入设备上下文。
        # 框架依据 session_id + conversation_history 自动压缩/接管，可正确解析指代（"它"）。

        # 优先使用常驻运行时（直接调用 run_agent.AIAgent）
        if self.runtime_available:
            try:
                # 使用真流式：随着 Agent 执行逐步 yield 事件；
                # 同时收集 text 和 tool_result 用于 LOTO 后处理（在 done 前注入）。
                full_text_parts: list = []
                async for event in self._runtime.chat_stream_events(
                    message, session_id=session_id, conversation_history=conv_hist
                ):
                    if event.get("type") == "text":
                        full_text_parts.append(event.get("content", ""))

                    if event.get("type") == "tool_result":
                        collected_tool_results.append({
                            "result": event.get("result", ""),
                        })

                    if event.get("type") == "done":
                        response_text = "".join(full_text_parts)
                        # LOTO 后处理：若 tool_results 含 critical 但回复缺 LOTO，前置注入
                        loto_text = self._apply_loto_guardrail(response_text, collected_tool_results)
                        if loto_text != response_text:
                            yield {"type": "text", "content": _LOTO_ADVISORY + "\n\n"}
                        yield event
                        return

                    yield event
            except Exception as exc:
                logger.warning("HermesRuntime chat_stream_events failed, falling back to CLI: %s", exc)

        if not self.hermes_available:
            yield {"type": "error", "message": "Hermes Agent 未安装"}
            return

        if session_id is None:
            session_id = await self.create_session()

        session = self._sessions.get(session_id)
        if session is None:
            session_id = await self.create_session()
            session = self._sessions[session_id]

        # 流式读取 hermes 输出
        full_response = []
        async for chunk in self._stream_from_hermes(
            message, session, store=store, disable_cache=disable_cache
        ):
            if chunk.get("type") == "text":
                full_response.append(chunk.get("content", ""))
            # 收集 tool_result 用于 LOTO 后处理
            if chunk.get("type") == "tool_result":
                collected_tool_results.append({
                    "result": chunk.get("result", ""),
                })
            yield chunk

        # 记录对话
        response_text = "".join(full_response)
        # LOTO 后处理：若 tool_results 含 critical 但回复缺 LOTO，在 yield done 前注入
        loto_text = self._apply_loto_guardrail(response_text, collected_tool_results)
        if loto_text != response_text:
            yield {"type": "text", "content": _LOTO_ADVISORY + "\n\n"}
        session.add_exchange(message, loto_text)

        yield {"type": "done"}

    def get_session(self, session_id: str) -> Optional[HermesSession]:
        """获取会话"""
        return self._sessions.get(session_id)

    def list_sessions(self) -> list:
        """列出所有活跃会话"""
        return [
            {
                "session_id": s.session_id,
                "message_count": len(s.history),
                "created_at": s.created_at,
                "last_active": s.last_active,
            }
            for s in self._sessions.values()
        ]

    async def close_session(self, session_id: str):
        """关闭会话"""
        async with self._lock:
            await self._close_session(session_id)

    # ------------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------------

    async def _close_session(self, session_id: str):
        """内部：关闭并移除会话"""
        session = self._sessions.pop(session_id, None)
        if session and session.process:
            try:
                session.process.terminate()
                session.process.wait(timeout=5)
            except ProcessLookupError:
                # 进程已退出，无需处理
                pass
            except Exception:
                try:
                    session.process.kill()
                except ProcessLookupError:
                    pass

    def _build_hermes_cmd(self, message: str, session: HermesSession) -> List[str]:
        """构建 Hermes CLI 命令，自动复用已存在的 Hermes session"""
        cmd = [
            self.config.hermes_bin,
            "chat",
            "-q", message,
            "-Q",
            "--source", "tool",
            # 加载制造业诊断技能，强化工具使用意图
            # MCP 工具通过 config.yaml mcp_servers 配置后自动可用，无需 -t 参数
            # (Hermes v0.17.0: -t 仅用于内置工具集如 web/memory/skills，不用于 MCP)
            "-s", "mes_equipment_status,mes_sensor_query,mes_alarm_query,mes_fault_diagnosis,mes_subgraph_query,mes_workorder_query,mes_spare_part_query,mes_quality_analysis,mes_daily_report,mes_feedback_submit",
            # 开启 verbose 模式，确保流式输出能捕获并展示工具调用/结果/思考过程
            "-v",
        ]

        # 显式指定 model 和 provider，确保使用 xiaomi/MiMo 而非 fallback 到 deepseek
        # 同时传递 --provider 可避免 Hermes 通过 models.dev 将模型名路由到 openrouter
        if self.config.model:
            cmd.extend(["--model", self.config.model])
        if self.config.provider:
            cmd.extend(["--provider", self.config.provider])

        # Session 复用：如果此前已拿到 Hermes session id，使用 --resume 复用上下文
        if session.hermes_session_id:
            cmd.extend(["--resume", session.hermes_session_id])

        return cmd

    def _extract_hermes_session_id(self, text: str) -> Optional[str]:
        """从 Hermes 输出中提取 session_id: xxx"""
        m = re.search(r"^session_id:\s*(\S+)", text, re.MULTILINE)
        return m.group(1).strip() if m else None

    async def _send_to_hermes(
        self,
        message: str,
        session: HermesSession,
    ) -> str:
        """发送消息到 Hermes CLI 并获取完整回复（非流式 fallback）"""
        cmd = self._build_hermes_cmd(message, session)

        # Hermes 文件加载机制（源自源码 agent/prompt_builder.py）：
        #   - SOUL.md: 从 HERMES_HOME (~/.hermes/) 加载，不从 cwd 加载
        #   - AGENTS.md: 从 cwd 自动加载（优先级: .hermes.md > AGENTS.md > CLAUDE.md > .cursorrules）
        #   - CONTEXT.md: 不被 Hermes 识别，不会加载
        # 因此需要：
        #   1. 将 cwd 切换到 hermes-integration 目录，使 AGENTS.md 被自动加载
        #   2. 将项目 SOUL.md 同步到 HERMES_HOME，使身份/行为准则生效
        project_dir = Path(__file__).resolve().parent.parent
        hermes_project_dir = project_dir / "hermes-integration"
        working_dir = str(hermes_project_dir) if hermes_project_dir.is_dir() else str(project_dir)

        # 同步项目 SOUL.md 到 HERMES_HOME（load_soul_md() 只从 HERMES_HOME 读取）
        self._sync_soul_to_hermes_home(hermes_project_dir)

        logger.info("Hermes cmd: %s, cwd=%s, HERMES_MODEL=%s, HERMES_PROVIDER=%s",
                     " ".join(cmd), working_dir,
                     os.environ.get("HERMES_MODEL", ""),
                     os.environ.get("HERMES_PROVIDER", ""))

        start = time.time()
        try:
            # BUGFIX 2026-06-23: 避免 PIPE 死锁
            #   原因: hermes chat -v 输出大量日志到 stdout/stderr，
            #   capture_output=True 使用 PIPE，缓冲区满后进程阻塞，
            #   subprocess.run 等待进程退出，形成死锁，300 秒超时。
            #   方案: 将 stdout/stderr 重定向到临时文件，避免 PIPE。
            with tempfile.NamedTemporaryFile(mode='w+', suffix='.hermes_out', delete=False, encoding='utf-8') as out_tmp, \
                 tempfile.NamedTemporaryFile(mode='w+', suffix='.hermes_err', delete=False, encoding='utf-8') as err_tmp:
                out_path = out_tmp.name
                err_path = err_tmp.name
                result = await asyncio.to_thread(
                    subprocess.run,
                    cmd,
                    stdout=out_tmp,
                    stderr=err_tmp,
                    timeout=self.config.timeout,
                    cwd=working_dir,
                    env={
                        **os.environ,
                        "HERMES_SESSION_ID": session.session_id,
                        "NO_PROXY": "localhost,127.0.0.1",
                    },
                )

            # 从临时文件读取输出
            stdout_text = ""
            stderr_text = ""
            try:
                with open(out_path, 'r', encoding='utf-8', errors='replace') as f:
                    stdout_text = f.read()
            except Exception as e:
                logger.warning("Failed to read stdout temp file: %s", e)
            try:
                with open(err_path, 'r', encoding='utf-8', errors='replace') as f:
                    stderr_text = f.read()
            except Exception as e:
                logger.warning("Failed to read stderr temp file: %s", e)
            # DEBUG: 保存 hermes 子进程输出到持久日志
            try:
                import datetime
                debug_log = f"/tmp/hermes_debug_{datetime.datetime.now().strftime('%H%M%S')}.log"
                with open(debug_log, 'w', encoding='utf-8') as f:
                    f.write(f"CMD: {' '.join(cmd)}\n")
                    f.write(f"CWD: {working_dir}\n")
                    f.write(f"HERMES_MODEL: {os.environ.get('HERMES_MODEL', '')}\n")
                    f.write(f"HERMES_PROVIDER: {os.environ.get('HERMES_PROVIDER', '')}\n")
                    f.write(f"=== STDOUT ===\n{stdout_text}\n")
                    f.write(f"=== STDERR ===\n{stderr_text}\n")
                logger.info("Debug log written to %s", debug_log)
            except Exception as e:
                logger.warning("Failed to write debug log: %s", e)

            # 清理临时文件
            try:
                os.unlink(out_path)
            except Exception:
                pass
            try:
                os.unlink(err_path)
            except Exception:
                pass

            if result.returncode != 0:
                logger.warning(
                    "Hermes exited with code %d: %s",
                    result.returncode,
                    stderr_text[:500],
                )

            response = (stdout_text + "\n" + stderr_text).strip()
            response = self._clean_output(response)

            # 提取 Hermes session id 供后续复用
            hermes_sid = self._extract_hermes_session_id(response)
            if hermes_sid:
                session.hermes_session_id = hermes_sid

            return response or "(无回复)"

        except subprocess.TimeoutExpired:
            logger.error("Hermes timed out after %ds", self.config.timeout)
            return f"Hermes Agent 响应超时（{self.config.timeout}秒），请检查服务状态。"
        except FileNotFoundError:
            return "Hermes Agent 未找到，请确认已安装并配置 PATH。"
        except Exception as e:
            import traceback
            logger.error(
                "Hermes communication error: %s\n%s",
                e,
                traceback.format_exc(),
            )
            return f"Hermes 通信错误: {type(e).__name__}: {e}"

    async def _send_to_hermes_stream(
        self,
        message: str,
        session: HermesSession,
    ) -> AsyncGenerator[str, None]:
        """流式发送消息到 Hermes CLI，逐行产出 stdout/stderr。

        使用 subprocess.Popen + 异步读取，避免 PIPE 死锁，同时让调用方在进程
        仍在运行时就能开始解析并返回首 token。
        """
        cmd = self._build_hermes_cmd(message, session)

        project_dir = Path(__file__).resolve().parent.parent
        hermes_project_dir = project_dir / "hermes-integration"
        working_dir = str(hermes_project_dir) if hermes_project_dir.is_dir() else str(project_dir)
        self._sync_soul_to_hermes_home(hermes_project_dir)

        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=working_dir,
            env={
                **os.environ,
                "HERMES_SESSION_ID": session.session_id,
                "NO_PROXY": "localhost,127.0.0.1",
            },
        )
        session.process = process
        logger.debug("Hermes subprocess started pid=%s", process.pid)

        queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

        async def _reader(name: str, stream: asyncio.StreamReader) -> None:
            # 使用固定大小 chunk 读取并按 \n 切分，避免单行超过 asyncio StreamReader 64KB 限制
            buffer = b""
            try:
                while True:
                    chunk = await stream.read(8192)
                    if not chunk:
                        if buffer:
                            await queue.put(buffer.decode("utf-8", errors="replace").rstrip())
                        break
                    buffer += chunk
                    while b"\n" in buffer:
                        line, _, buffer = buffer.partition(b"\n")
                        await queue.put(line.decode("utf-8", errors="replace").rstrip())
            finally:
                await queue.put(None)

        asyncio.create_task(_reader("stdout", process.stdout))
        asyncio.create_task(_reader("stderr", process.stderr))

        active_readers = 2
        try:
            while active_readers > 0:
                item = await asyncio.wait_for(queue.get(), timeout=self.config.timeout)
                if item is None:
                    active_readers -= 1
                    continue
                yield item
        except asyncio.TimeoutError:
            logger.error("Hermes stream timed out after %ds", self.config.timeout)
            process.kill()
            yield f"Hermes Agent 响应超时（{self.config.timeout}秒），请检查服务状态。"
            return
        finally:
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()

    async def _stream_from_hermes(
        self,
        message: str,
        session: HermesSession,
        store: Optional[Any] = None,
        disable_cache: bool = False,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """流式读取 Hermes CLI 输出

        通过 subprocess.Popen 异步读取 stdout/stderr，在 Hermes 进程运行期间
        即可开始解析并返回首 token。解析 verbose 模式下的输出，提取并结构化：
        - tool_call: MCP Server 工具调用（含名称和参数）
        - tool_result: 工具执行结果（支持 L2 语义缓存短路）
        - thinking: 助手推理/思考过程
        - text: 助手最终回复
        """
        inference_start = time.time()
        raw_lines: List[str] = []

        # Langfuse 观测初始化
        observer: Optional[ChatObserver] = None
        if self._langfuse_client is not None:
            observer = self._observers.get(session.session_id)
            if observer is None:
                observer = self._langfuse_client.get_observer(
                    session_id=session.session_id,
                    user_id=os.environ.get("LANGFUSE_USER_ID"),
                )
                self._observers[session.session_id] = observer
            gen_id = observer.create_generation(message, model=self.config.model)
            if gen_id:
                yield {"type": "generation_id", "generation_id": gen_id}

        try:
            async for raw_line in self._send_to_hermes_stream(message, session):
                raw_lines.append(raw_line)
                cleaned = self._clean_output(raw_line.rstrip())
                if not cleaned:
                    continue

                # 不再实时推送 thinking / tool_call / tool_result 到前端，
                # 仅保留内部解析用于 L2 缓存与最终文本提取。
                pass

            # 记录整体推理耗时
            response = "\n".join(raw_lines)

            if response.startswith("Hermes 通信错误") or response.startswith("Hermes Agent"):
                yield {"type": "error", "message": response}
                return

            # 提取 Hermes session id 供后续复用
            hermes_sid = self._extract_hermes_session_id(response)
            if hermes_sid:
                session.hermes_session_id = hermes_sid

            # ------------------------------------------------------------------
            # Hermes 在结束时打印：
            #   cli - INFO ... cleanup calling memory shutdown for session ... with N message(s)
            # 该行之上的所有内容都是内部日志/thinking，该行之下才是 assistant 最终回复。
            # ------------------------------------------------------------------
            cleaned_lines = [self._clean_output(line.rstrip()) for line in raw_lines]
            cleaned_lines = [line for line in cleaned_lines if line.strip()]

            response_start_idx = -1
            cleanup_pattern = re.compile(
                r"^\d{2}:\d{2}:\d{2}\s+-\s+cli\s+-\s+INFO.*cleanup\s+calling\s+memory\s+shutdown\s+for\s+session.*with\s+\d+\s+message\(s\)"
            )
            for idx, line in enumerate(cleaned_lines):
                if cleanup_pattern.match(line):
                    response_start_idx = idx + 1
                    break

            if response_start_idx > 0 and response_start_idx < len(cleaned_lines):
                response_lines = [line for line in cleaned_lines[response_start_idx:] if line.strip()]
            else:
                # 兜底：没找到 cleanup 行时，回退到按 thinking 标签切分
                chunks = re.split(r"(?m)^\s*(\[thinking\]|\[think\])\s*", "\n".join(cleaned_lines))
                valid_chunks: list[str] = []
                for chunk in chunks:
                    chunk = chunk.strip()
                    if not chunk or chunk in ("[thinking]", "[think]"):
                        continue
                    valid_chunks.append(chunk)
                if valid_chunks:
                    last_chunk = valid_chunks[-1]
                    split_idx = self._find_response_start(last_chunk)
                    if split_idx > 0:
                        response_lines = [line for line in last_chunk[split_idx:].splitlines() if line.strip()]
                    else:
                        response_lines = [line for line in last_chunk.splitlines() if line.strip()]
                else:
                    response_lines = [line for line in cleaned_lines if line.strip()]

            # 把 cleanup 行及之前的内容作为日志，用于后续 L2 缓存解析
            log_lines = cleaned_lines[:response_start_idx] if response_start_idx > 0 else cleaned_lines

            response_text = "\n".join(response_lines).strip()

            # ------------------------------------------------------------------
            # 3. 解析后端日志：工具调用 / 工具结果 / thinking / 知识图谱查询
            # ------------------------------------------------------------------
            emitted_tool_calls: Dict[str, bool] = {}
            emitted_tool_results: Dict[str, bool] = {}
            emitted_reasoning: Dict[str, bool] = {}
            call_id_counter = 0
            pending_call_stack: list[tuple[str, str, dict, Optional[str]]] = []  # (call_id, tool_name, args, span_id)
            last_tool_name: str = ""

            def _is_kg_tool(name: str) -> bool:
                """判断是否为知识图谱类工具"""
                return any(
                    kw in name.lower()
                    for kw in ("subgraph", "knowledge", "graph", "neo4j", "relation")
                )

            for line in log_lines:
                # 工具调用：兼容 mcp_ 前缀及无前缀名称
                tool_call_match = re.search(
                    r"Tool call:\s*(mcp_[\w_]+|[\w_]+)\s+with args:\s*(.+)", line
                )
                if tool_call_match:
                    raw_name = tool_call_match.group(1)
                    tool_name = raw_name if raw_name.startswith("mcp_") else f"mcp_{raw_name}"
                    last_tool_name = tool_name
                    args_str = tool_call_match.group(2).rstrip(".")
                    args = self._safe_parse_json(args_str)
                    call_id_counter += 1
                    call_id = f"tc-{call_id_counter}"

                    span_id = None
                    if observer is not None:
                        span_id = observer.start_tool_span(tool_name, args)

                    pending_call_stack.append((call_id, tool_name, args, span_id))
                    call_key = f"{call_id}:{tool_name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
                    if call_key not in emitted_tool_calls:
                        emitted_tool_calls[call_key] = True
                        kind = "kg_query" if _is_kg_tool(tool_name) else "mcp_call"

                        # 向前端/评测器 yield 工具调用事件
                        yield {
                            "type": "tool_call",
                            "id": call_id,
                            "name": tool_name,
                            "args": args,
                            "kind": kind,
                            "timestamp": time.time(),
                        }

                        # L2 工具结果缓存查询（disable_cache 时跳过）
                        cached_result = None
                        if store is not None and not disable_cache:
                            cached_result = await store.get_tool_result(tool_name, args)
                            if cached_result:
                                # 缓存命中：弹出 pending，避免后续真实 tool_result 再匹配
                                if pending_call_stack and pending_call_stack[-1][0] == call_id:
                                    pending_call_stack.pop()
                                cached_payload = cached_result.result if hasattr(cached_result, "result") else cached_result
                                # Langfuse span 直接结束（缓存命中无真实结果）
                                if observer is not None and span_id is not None:
                                    observer.end_tool_span(span_id, cached_payload, cached=True, kind=kind)
                                # 同时 yield 缓存命中结果，保持调用方可观测
                                yield {
                                    "type": "tool_result",
                                    "id": call_id,
                                    "name": tool_name,
                                    "result": cached_payload,
                                    "cached": True,
                                    "kind": kind,
                                    "timestamp": time.time(),
                                }
                                continue
                    continue

                # 工具结果：优先与最近的 pending 调用关联
                tool_result_match = re.search(
                    r"Tool result\s*\(\d+\s*chars?\):\s*(.+)", line
                )
                if tool_result_match:
                    result_str = tool_result_match.group(1)
                    result_data = self._safe_parse_json(result_str)
                    result_key = hash(
                        json.dumps(result_data, sort_keys=True, ensure_ascii=False)
                    )
                    if result_key not in emitted_tool_results:
                        emitted_tool_results[result_key] = True
                        payload = result_data.get("result", result_data)
                        # 弹出最近的 pending 调用以精确匹配
                        if pending_call_stack:
                            call_id, matched_name, matched_args, span_id = pending_call_stack.pop(0)
                        else:
                            call_id, matched_name, matched_args, span_id = "", last_tool_name, {}, None
                        kind = "kg_query" if _is_kg_tool(matched_name) else "mcp_call"

                        # 注意：L2 工具结果缓存的写入统一由 MCP 工具层
                        # （mcp_server/tools/base.py:execute）负责，bridge 不再重复写入：
                        # 1) Web 模式下 MCP 工具经 mcp-server 执行时已写回，bridge 再写即双写；
                        # 2) bridge 为非 MCP 工具（clarify/memory 等）解析出的结果，
                        #    MCP 路径的 get_tool_result 不会读取，属于死写。
                        # bridge 仅保留上方的 get_tool_result 读取命中（展示短路），
                        # 幂等写入（ON CONFLICT）由 store.set_tool_result 保证。

                        # Langfuse 记录工具结果
                        if observer is not None and span_id is not None:
                            observer.end_tool_span(span_id, payload, cached=False, kind=kind)

                        # 向前端/评测器 yield 工具结果事件
                        yield {
                            "type": "tool_result",
                            "id": call_id,
                            "name": matched_name or tool_name,
                            "result": payload,
                            "cached": False,
                            "kind": kind,
                            "timestamp": time.time(),
                        }
                    continue

                # Captured reasoning — 输出到前端/评测器
                reasoning_match = re.search(
                    r"Captured reasoning\s*\(\d+\s*chars?\):\s*(.+)", line
                )
                if reasoning_match:
                    content = reasoning_match.group(1).strip()
                    if content and content not in emitted_reasoning:
                        emitted_reasoning[content] = True
                        yield {
                            "type": "thinking",
                            "content": content,
                            "timestamp": time.time(),
                        }
                    continue

                # 额外：捕获显式的知识图谱/图数据库查询日志行（仅用于内部追踪，不输出）
                kg_match = re.search(
                    r"(?:Knowledge[\s_]Graph|Neo4j|Cypher)\s*[Qq]uery:\s*(.+)", line
                )
                if kg_match:
                    continue

            # ------------------------------------------------------------------
            # 4. 输出 token 用量（从日志行中提取 LLM usage 信息）
            # ------------------------------------------------------------------
            # Hermes verbose 日志对每次 API 调用输出两行:
            #   Usage(... input_tokens=575, output_tokens=211 ...)  → 净 token（不含缓存）
            #   Token usage: prompt=15,068, completion=211, total  → 总 token（含缓存）
            # 优先使用 "Token usage:" 行（总消耗），避免与 Usage 对象重复计数。
            # 仅在无 Token usage 行时回退到 Usage 对象。
            token_usage_lines: list[tuple[int, int]] = []   # (prompt, completion)
            usage_obj_lines: list[tuple[int, int]] = []     # (input_tokens, output_tokens)
            cached_tokens_total = 0

            for line in log_lines:
                # 格式A: Token usage: prompt=15,068, completion=211 (Hermes 汇总行，优先)
                m = re.search(
                    r"[Tt]oken\s+usage[:\s]+prompt[=:]\s*([\d,]+).*?completion[=:]\s*([\d,]+)",
                    line, re.IGNORECASE,
                )
                if m:
                    token_usage_lines.append((
                        int(m.group(1).replace(",", "")),
                        int(m.group(2).replace(",", "")),
                    ))
                    # 同一行可能带 cache_hit
                    cm = re.search(r"cache_hit[=:]\s*(\d+)", line, re.IGNORECASE)
                    if cm:
                        cached_tokens_total += int(cm.group(1))
                    continue
                # 格式B: input_tokens=575, output_tokens=211 (Hermes Usage 对象)
                m = re.search(
                    r"\binput_tokens[=:]\s*(\d+).*?\boutput_tokens[=:]\s*(\d+)",
                    line, re.IGNORECASE | re.DOTALL,
                )
                if m:
                    usage_obj_lines.append((int(m.group(1)), int(m.group(2))))
                    continue
                # 格式C: prompt_tokens=575, completion_tokens=211 (OpenAI 原始格式)
                m = re.search(
                    r"\bprompt_tokens[=:]\s*(\d+).*?\bcompletion_tokens[=:]\s*(\d+)",
                    line, re.IGNORECASE | re.DOTALL,
                )
                if m:
                    usage_obj_lines.append((int(m.group(1)), int(m.group(2))))
                    continue
                # 格式D: cached_tokens=4608 (pronpt prefix cache, xiaomi/DeepSeek)
                m = re.search(
                    r"\bcached_tokens[=:]\s*(\d+)",
                    line, re.IGNORECASE,
                )
                if m:
                    cached_tokens_total += int(m.group(1))
                    continue

            # 优先使用 Token usage 汇总行，避免重复计数
            input_tokens_total = 0
            output_tokens_total = 0
            if token_usage_lines:
                input_tokens_total = sum(p for p, _ in token_usage_lines)
                output_tokens_total = sum(c for _, c in token_usage_lines)
            elif usage_obj_lines:
                input_tokens_total = sum(p for p, _ in usage_obj_lines)
                output_tokens_total = sum(c for _, c in usage_obj_lines)

            # ------------------------------------------------------------------
            # 5. 输出最终回复（保留原有段落格式）
            # ------------------------------------------------------------------
            # 过滤 Hermes 初始化/元信息行，只保留真正的 assistant 回复文本
            filtered_response_lines = [
                line for line in response_lines
                if line.strip() and not self._is_meta_line(line)
            ]
            final_text = "\n".join(filtered_response_lines).strip()
            if not final_text and front_matter_lines:
                # 兜底：如果解析逻辑未提取到回复，使用完整 front_matter 作为文本
                fallback = "\n".join(front_matter_lines).strip()
                if fallback:
                    final_text = fallback
                    logger.debug("Used front_matter fallback for text response")
            if final_text:
                yield {"type": "text", "content": final_text + "\n"}

            # 输出 token 用量
            if input_tokens_total > 0 or output_tokens_total > 0:
                if observer is not None:
                    observer.update_usage(
                        input_tokens_total, output_tokens_total,
                        cached_tokens=cached_tokens_total,
                    )
                yield {
                    "type": "usage",
                    "input_tokens": input_tokens_total,
                    "output_tokens": output_tokens_total,
                    "cached_tokens": cached_tokens_total,
                }

            if observer is not None and final_text:
                observer.end_generation(final_text)

        except subprocess.TimeoutExpired:
            if observer is not None:
                observer.record_error(f"响应超时 ({self.config.timeout}s)")
            yield {"type": "error", "message": f"响应超时 ({self.config.timeout}s)"}
        except Exception as e:
            if observer is not None:
                observer.record_error(str(e))
            logger.exception("stream from hermes failed")
            yield {"type": "error", "message": str(e)}

    @staticmethod
    def _find_response_start(text: str) -> int:
        """在 thinking 与回复混杂的文本中定位最终回复的起始位置

        启发式规则：寻找看起来是中文回复标题/正文的行（含中文且含冒号，
        或明显的标题行）。返回该行在文本中的起始索引；找不到则返回 0。
        """
        lines = text.splitlines()
        for i, line in enumerate(lines):
            stripped = line.strip()
            if not stripped:
                continue
            has_chinese = bool(re.search(r"[\u4e00-\u9fa5]", stripped))
            is_header = bool(re.search(r"^[\u4e00-\u9fa5][^:：]*[:：]", stripped))
            is_title_line = bool(re.search(r"^[-=]{3,}$", stripped))
            is_continuation = bool(re.match(r"^[a-z]", stripped)) or stripped.endswith(",")
            if has_chinese and (is_header or is_title_line) and not is_continuation:
                pos = 0
                for j in range(i):
                    pos += len(lines[j]) + 1
                return pos
        return 0

    def _sync_soul_to_hermes_home(self, hermes_project_dir: Path) -> None:
        """将项目 SOUL.md 同步到 HERMES_HOME，使 Hermes 加载身份/行为准则

        Hermes 的 load_soul_md() 只从 HERMES_HOME (~/.hermes/) 读取 SOUL.md，
        不会从 cwd 加载，因此需要手动同步。
        """
        src = hermes_project_dir / "SOUL.md"
        if not src.is_file():
            return
        dst_dir = Path(self.config.hermes_home)
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst = dst_dir / "SOUL.md"
        try:
            if not dst.is_file() or src.stat().st_mtime > dst.stat().st_mtime:
                shutil.copy2(src, dst)
                logger.debug("Synced SOUL.md to %s", dst)
        except Exception as e:
            logger.warning("Failed to sync SOUL.md: %s", e)

    @staticmethod
    def _clean_output(text: str) -> str:
        """清理 Hermes CLI 输出（移除 ANSI 颜色码、session_id 行、thinking 块等）"""
        # 移除 ANSI escape codes
        text = re.sub(r"\x1b\[[0-9;]*m", "", text)
        # 移除常见的 CLI 前缀
        text = re.sub(r"^(hermes|>>>|>\s*)", "", text, flags=re.MULTILINE)
        # 移除 Hermes -Q 模式输出的 session_id 行
        text = re.sub(r"^session_id:\s*\S+\n?", "", text, flags=re.MULTILINE)
        # 移除 thinking 标签及其内容（跨行匹配）
        text = re.sub(r"(?s)\[thinking\].*?(?=\[thinking\]|\[think\]|$)", "", text)
        text = re.sub(r"(?s)\[think\].*?(?=\[think\]|\[thinking\]|$)", "", text)
        text = re.sub(r"(?m)^\s*\[thinking\]\s*$", "", text)
        text = re.sub(r"(?m)^\s*\[think\]\s*$", "", text)
        return text.strip()

    @staticmethod
    def _is_meta_line(line: str) -> bool:
        """判断是否为 Hermes 初始化/元信息行，而非 assistant 回复内容"""
        stripped = line.strip()
        # emoji 开头的状态行
        if re.match(r"^[\U0001F600-\U0001F64F\U0001F300-\U0001F5FF\U0001F680-\U0001F6FF\U0001F700-\U0001F77F\U0001F780-\U0001F7FF\U0001F800-\U0001F8FF\U0001F900-\U0001F9FF\U0001FA00-\U0001FA6F\U0001FA70-\U0001FAFF\u2600-\u26FF\u2700-\u27BF]", stripped):
            return True
        # 工具集/缓存/上下文等元信息
        meta_keywords = (
            "Enabled toolset",
            "Unknown toolset",
            "Final tool selection",
            "Loaded",
            "tools",
            "Prompt caching",
            "Context limit",
            "Ephemeral system prompt",
        )
        return any(kw in stripped for kw in meta_keywords)

    @staticmethod
    def _safe_parse_json(text: str) -> Any:
        """安全解析 JSON，失败时返回原始字符串"""
        try:
            return json.loads(text)
        except Exception:
            return text


# ---------------------------------------------------------------------------
# 全局实例
# ---------------------------------------------------------------------------

_bridge: Optional[HermesBridge] = None


def get_bridge(config: Optional[BridgeConfig] = None) -> HermesBridge:
    """获取全局 HermesBridge 实例"""
    global _bridge
    if _bridge is None:
        _bridge = HermesBridge(config)
    return _bridge


def reset_bridge():
    """重置全局实例"""
    global _bridge
    _bridge = None
