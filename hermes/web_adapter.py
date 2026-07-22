"""Web Adapter — 轻量级 Web 代理层

将 HTTP 请求转发给 Hermes Agent，提供 OpenAI 兼容 API。
这是 hermes/app.py 的替代品，不依赖自建 Agent 运行时。

架构:
    HTTP Client → FastAPI Web Adapter → Hermes Agent (CLI/API)
                                     → MCP Server (制造业工具)

启动:
    uvicorn hermes.web_adapter:app --host 0.0.0.0 --port 8650
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from .hermes_bridge import BridgeConfig, HermesBridge, get_bridge, reset_bridge
from .intent_gate import classify as _gate_classify
from .langfuse_tracer import LangfuseClient

try:
    from backend.auth import require_user, UserInfo
except ImportError:
    require_user = None
    UserInfo = None

from mfgbrain.semantic_cache import get_semantic_cache_config, get_embedder
from mfgbrain.semantic_cache.store import SemanticCacheStore
from mfgbrain.semantic_cache.utils import extract_equipment_id, infer_scenario

logger = logging.getLogger(__name__)

_cfg = get_semantic_cache_config()
_dsn = os.getenv(
    "SEMANTIC_CACHE_DSN",
    "postgresql://postgres:devpassword@localhost:5432/manufacturing",
)
_cache_store: Optional[SemanticCacheStore] = None

_langfuse_client: Optional[LangfuseClient] = LangfuseClient.from_env()


async def _init_cache_store() -> Optional[SemanticCacheStore]:
    global _cache_store
    if _cache_store is None and _cfg.enabled:
        try:
            embedder = get_embedder(_cfg)
            _cache_store = SemanticCacheStore(
                dsn=_dsn,
                embedder=embedder,
                answer_threshold=_cfg.answer_threshold,
                tool_threshold=_cfg.tool_threshold,
                config=_cfg,
                min_pool_size=2,
                max_pool_size=10,
            )
        except Exception as exc:
            logger.warning("semantic cache store init failed: %s", exc)
    return _cache_store


def _get_cache_store() -> Optional[SemanticCacheStore]:
    """同步兼容入口；如果尚未初始化则返回 None，由异步路径保证预热"""
    return _cache_store


# ---------------------------------------------------------------------------
# Pydantic 模型 (OpenAI 兼容)
# ---------------------------------------------------------------------------

class ChatMessage(BaseModel):
    role: str
    content: str


class ChatCompletionRequest(BaseModel):
    model: str = "hermes-agent"
    messages: List[ChatMessage]
    stream: bool = True
    session_id: Optional[str] = None
    skill: Optional[str] = None


class ChatCompletionChoice(BaseModel):
    index: int = 0
    message: ChatMessage
    finish_reason: str = "stop"


class ChatCompletionResponse(BaseModel):
    id: str = ""
    object: str = "chat.completion"
    created: float = Field(default_factory=time.time)
    model: str = "hermes-agent"
    choices: List[ChatCompletionChoice] = []


class SessionInfo(BaseModel):
    session_id: str
    message_count: int
    created_at: float
    last_active: float


class FeedbackRequest(BaseModel):
    generation_id: str
    score: float = Field(..., ge=-1, le=1)
    comment: Optional[str] = None


# ---------------------------------------------------------------------------
# SSE 格式化
# ---------------------------------------------------------------------------

def _sse_event(event_type: str, data: dict) -> str:
    """格式化为 SSE event"""
    import json
    return f"event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _sse_chunk(text: str) -> str:
    """SSE 文本块"""
    return _sse_event("message", {"type": "text", "content": text})


# ── 意图识别网关（前置 L3 语义缓存，覆盖重复模糊查询）─────────────────────

def _clarify_response(request: "ChatCompletionRequest", gate) -> "Response":
    """模糊意图的澄清响应：stream/非 stream 两种形态，不经缓存、不进模型。"""
    content = gate.clarify_prompt
    options = gate.clarify_options
    if request.stream:
        async def gen():
            yield _sse_chunk(content)
            yield _sse_event("clarify_options", {"options": options})
            yield _sse_event("done", {"status": "complete"})
        return StreamingResponse(gen(), media_type="text/event-stream")
    return JSONResponse(content={"type": "clarify", "content": content, "options": options})


def _maybe_gate_response(request: "ChatCompletionRequest", user_msg: str, history: List[str]):
    """若用户消息为模糊意图，返回澄清响应；否则返回 None 继续正常流程。"""
    _gate = _gate_classify(user_msg, history=history)
    if _gate.action == "clarify":
        return _clarify_response(request, _gate)
    return None



# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期"""
    logger.info("Hermes Web Adapter starting...")

    bridge = get_bridge()
    app.state.bridge = bridge

    version = bridge.get_version()
    available = bridge.hermes_available

    logger.info(
        "Hermes Web Adapter ready: hermes=%s, version=%s",
        "available" if available else "NOT AVAILABLE",
        version,
    )

    if not available:
        logger.warning(
            "Hermes Agent CLI 未安装！Web Adapter 将以降级模式运行。"
            "请运行: bash scripts/install-hermes.sh"
        )

    # 初始化语义缓存连接池
    store = await _init_cache_store()

    yield

    logger.info("Hermes Web Adapter shutting down...")
    if _langfuse_client is not None:
        try:
            await asyncio.wait_for(asyncio.to_thread(_langfuse_client.flush), timeout=5.0)
        except Exception as exc:
            logger.warning("Langfuse flush failed: %s", exc)
    store = _get_cache_store()
    if store is not None:
        await store.close()
    reset_bridge()


# ---------------------------------------------------------------------------
# 创建应用
# ---------------------------------------------------------------------------

def create_app() -> FastAPI:
    """创建 FastAPI 应用"""
    app = FastAPI(
        title="Hermes Web Adapter",
        description="制造业智能决策助手 — Hermes Agent Web 代理层",
        version="0.2.0",
        lifespan=lifespan,
    )

    # CORS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ----- 路由 -----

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

    @app.get("/ready")
    async def ready():
        bridge: HermesBridge = app.state.bridge
        if not bridge.hermes_available and not bridge.runtime_available:
            return {"status": "degraded", "reason": "hermes_agent_not_available"}
        return {"status": "ready", "runtime_available": bridge.runtime_available}

    @app.post("/v1/chat/completions")
    async def chat_completions(request: ChatCompletionRequest, http_request: Request):
        """对话完成 — OpenAI 兼容"""
        bridge: HermesBridge = app.state.bridge

        if not request.messages:
            raise HTTPException(status_code=400, detail="messages 不能为空")

        user_msg = request.messages[-1].content
        user_id = http_request.headers.get("X-User-Id")
        disable_cache = http_request.headers.get("X-Disable-Cache", "").lower() in ("true", "1", "yes")
        store = _get_cache_store()

        # ── 意图识别网关（前置 L3 缓存，覆盖重复模糊查询，避免命中旧缓存绕过）──
        history = [m.content for m in request.messages[:-1] if m.role == "user"]
        _gate_resp = _maybe_gate_response(request, user_msg, history)
        if _gate_resp is not None:
            return _gate_resp

        # 完整多轮上下文（user + assistant，排除 system），转发 bridge 注入 Agent 提示，
        # 解决 http 模式多轮上下文丢失（runtime 每次新建 AIAgent 无会话记忆）。
        agent_history = [
            {"role": m.role, "content": m.content}
            for m in request.messages[:-1]
            if m.role in ("user", "assistant")
        ]

        # L3 回答语义缓存（评测请求通过 header 禁用，确保结果真实可复现）
        if store and not disable_cache:
            cached = await store.get_answer(
                question=user_msg,
                equipment_id=extract_equipment_id(user_msg),
                scenario=infer_scenario(user_msg),
            )
            if cached:

                if request.stream:
                    async def cached_event_stream():
                        observer = None
                        gen_id = None
                        if _langfuse_client is not None and request.session_id:
                            observer = _langfuse_client.get_observer(
                                session_id=request.session_id,
                                user_id=user_id,
                            )
                            gen_id = observer.create_generation(
                                user_msg, model=bridge.config.model, cached=True
                            )
                            if gen_id:
                                yield _sse_event("generation_id", {"generation_id": gen_id})

                        yield _sse_chunk(cached.answer)

                        if observer is not None and gen_id:
                            observer.end_generation(cached.answer)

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

                observer = None
                gen_id = None
                if _langfuse_client is not None and request.session_id:
                    observer = _langfuse_client.get_observer(
                        session_id=request.session_id,
                        user_id=user_id,
                    )
                    gen_id = observer.create_generation(
                        user_msg, model=bridge.config.model, cached=True
                    )

                response_headers = {
                    "X-Session-Id": request.session_id or "",
                    "X-Cached": "true",
                }
                if gen_id:
                    response_headers["X-Generation-Id"] = gen_id

                response_obj = JSONResponse(
                    content=ChatCompletionResponse(
                        id=f"chatcmpl-{request.session_id or ''}",
                        choices=[
                            ChatCompletionChoice(
                                message=ChatMessage(role="assistant", content=cached.answer),
                                finish_reason="stop",
                            )
                        ],
                    ).model_dump(),
                    headers=response_headers,
                )

                if observer is not None and gen_id:
                    observer.end_generation(cached.answer)

                return response_obj

        if request.stream:
            # SSE 流式输出
            async def event_stream():
                session_id = request.session_id
                full_answer = ""
                usage_info = {}

                async for chunk in bridge.chat_stream(user_msg, session_id, store=store, disable_cache=disable_cache, history=agent_history):
                    chunk_type = chunk.get("type", "")
                    if chunk_type == "generation_id":
                        gen_id = chunk.get("generation_id")
                        if gen_id:
                            yield _sse_event("generation_id", {"generation_id": gen_id})
                    elif chunk_type == "text":
                        full_answer += chunk.get("content", "")
                        yield _sse_chunk(chunk.get("content", ""))
                    elif chunk_type == "tool_call":
                        yield _sse_event("tool_call", {
                            "id": chunk.get("id"),
                            "name": chunk.get("name"),
                            "args": chunk.get("args"),
                            "kind": chunk.get("kind"),
                        })
                    elif chunk_type == "tool_result":
                        yield _sse_event("tool_result", {
                            "id": chunk.get("id"),
                            "name": chunk.get("name"),
                            "result": chunk.get("result"),
                            "cached": chunk.get("cached", False),
                            "kind": chunk.get("kind"),
                        })
                    elif chunk_type == "thinking":
                        yield _sse_event("thinking", {"content": chunk.get("content", "")})
                    elif chunk_type == "usage":
                        usage_info = {
                            "input_tokens": chunk.get("input_tokens", 0),
                            "output_tokens": chunk.get("output_tokens", 0),
                        }
                        yield _sse_event("usage", usage_info)
                    elif chunk_type == "error":
                        yield _sse_event("error", chunk)
                    elif chunk_type == "done":
                        # 在 yield done 之前写缓存，否则客户端收到 done 后断开
                        # 会导致 generator 被取消、set_answer 来不及执行
                        if store and not disable_cache and full_answer:
                            await store.set_answer(
                                question=user_msg,
                                answer=full_answer,
                                equipment_id=extract_equipment_id(user_msg),
                                scenario=infer_scenario(user_msg),
                            )
                        done_data = {"status": "complete"}
                        if usage_info:
                            done_data["usage"] = usage_info
                        yield _sse_event("done", done_data)

            return StreamingResponse(
                event_stream(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Session-Id": request.session_id or "",
                },
            )

        # 非流式：JSON 响应（转发完整多轮历史，使 runtime 路径也能衔接上一轮回复）
        result = await bridge.chat(user_msg, request.session_id, history=agent_history)
        response_text = result.get("response", "")
        session_id = result.get("session_id", request.session_id or "")
        generation_id = result.get("generation_id")

        # 澄清反问：与 _maybe_gate_response 非流式契约一致，显式附带 options，
        # 供非流式消费者（eval http / API 客户端）渲染可点击按钮。
        if result.get("clarify"):
            return JSONResponse(
                content={"type": "clarify", "content": response_text, "options": result.get("options") or []},
                headers={"X-Session-Id": session_id},
            )

        if store and not disable_cache and response_text:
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
        response_headers = {"X-Session-Id": session_id}
        if generation_id:
            response_headers["X-Generation-Id"] = generation_id
        return JSONResponse(
            content=resp.model_dump(),
            headers=response_headers,
        )

    # ----- 会话管理 -----

    @app.post("/sessions")
    async def create_session():
        """创建新会话"""
        bridge: HermesBridge = app.state.bridge
        session_id = await bridge.create_session()
        session = bridge.get_session(session_id)
        return {
            "session_id": session_id,
            "created_at": session.created_at if session else time.time(),
        }

    @app.get("/sessions")
    async def list_sessions():
        """列出所有活跃会话"""
        bridge: HermesBridge = app.state.bridge
        sessions = bridge.list_sessions()
        return {"sessions": sessions, "total": len(sessions)}

    @app.get("/sessions/{session_id}")
    async def get_session(session_id: str):
        """获取会话详情"""
        bridge: HermesBridge = app.state.bridge
        session = bridge.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return {
            "session_id": session.session_id,
            "history": session.history,
            "message_count": len(session.history),
            "created_at": session.created_at,
            "last_active": session.last_active,
        }

    @app.delete("/sessions/{session_id}")
    async def delete_session(session_id: str):
        """删除会话"""
        bridge: HermesBridge = app.state.bridge
        await bridge.close_session(session_id)
        return {"status": "deleted", "session_id": session_id}

    # ----- 工具/技能信息 -----

    @app.get("/skills")
    async def list_skills():
        """列出已安装的 Hermes Skills"""
        import os
        skills_dir = os.path.expanduser("~/.hermes/skills")
        skills = []
        if os.path.isdir(skills_dir):
            for f in sorted(os.listdir(skills_dir)):
                if f.endswith(".md"):
                    skills.append({"name": f[:-3], "file": f})
        return {
            "skills": skills,
            "total": len(skills),
            "source": "hermes_native",
        }

    @app.get("/tools")
    async def list_tools():
        """列出 MCP 制造业工具"""
        return {
            "tools": [
                {"name": "query_equipment_status", "source": "mcp:mfgbrain"},
                {"name": "query_sensor_trend", "source": "mcp:mfgbrain"},
                {"name": "query_workorders", "source": "mcp:mfgbrain"},
                {"name": "query_alarm_history", "source": "mcp:mfgbrain"},
                {"name": "query_fault_patterns", "source": "mcp:mfgbrain"},
                {"name": "query_spare_parts", "source": "mcp:mfgbrain"},
                {"name": "create_workorder", "source": "mcp:mfgbrain"},
                {"name": "get_equipment_subgraph", "source": "mcp:mfgbrain"},
            ],
            "total": 8,
            "mcp_server": "mfgbrain",
        }

    @app.post("/v1/chat/completions/{session_id}/feedback")
    async def chat_feedback(
        session_id: str,
        request: FeedbackRequest,
        current_user: UserInfo = (Depends(require_user) if require_user else None),
    ):
        """用户反馈 — 作为 Langfuse score 挂到对应 generation"""
        if _langfuse_client is None:
            raise HTTPException(status_code=503, detail="Langfuse not configured")
        _langfuse_client.score(
            trace_id=session_id,
            observation_id=request.generation_id,
            name="user-feedback",
            value=request.score,
            comment=request.comment,
        )
        return {"status": "ok"}

    return app


# ---------------------------------------------------------------------------
# 模块级应用实例
# ---------------------------------------------------------------------------

app = create_app()
