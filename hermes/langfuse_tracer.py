"""Langfuse 封装：为 Hermes Agent 对话链路提供 trace/generation/span 生命周期管理。"""

from __future__ import annotations

import logging
import os
import uuid
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

try:
    from langfuse import Langfuse
except ImportError:
    Langfuse = None


class LangfuseClient:
    """Langfuse SDK 单例封装。"""

    _instance: Optional["LangfuseClient"] = None

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self, public_key: str, secret_key: str, host: str):
        if self._initialized:
            return
        self._langfuse = Langfuse(
            public_key=public_key,
            secret_key=secret_key,
            host=host,
        )
        self._initialized = True

    @classmethod
    def from_env(cls) -> Optional["LangfuseClient"]:
        if os.getenv("LANGFUSE_ENABLED", "false").lower() != "true":
            return None
        if Langfuse is None:
            logger.warning("langfuse package not installed")
            return None
        public_key = os.getenv("LANGFUSE_PUBLIC_KEY")
        secret_key = os.getenv("LANGFUSE_SECRET_KEY")
        host = os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com")
        if not public_key or not secret_key:
            logger.warning("LANGFUSE_ENABLED=true but keys missing")
            return None
        return cls(public_key=public_key, secret_key=secret_key, host=host)

    def get_observer(
        self,
        session_id: str,
        user_id: Optional[str] = None,
    ) -> "ChatObserver":
        return ChatObserver(self._langfuse, session_id=session_id, user_id=user_id)

    def score(
        self,
        trace_id: str,
        observation_id: Optional[str],
        name: str,
        value: float,
        comment: Optional[str] = None,
    ) -> None:
        try:
            kwargs: Dict[str, Any] = {
                "trace_id": trace_id,
                "name": name,
                "value": value,
            }
            if observation_id:
                kwargs["observation_id"] = observation_id
            if comment:
                kwargs["comment"] = comment
            self._langfuse.score(**kwargs)
        except Exception as exc:
            logger.warning("Failed to send langfuse score: %s", exc)

    def flush(self) -> None:
        try:
            self._langfuse.flush()
        except Exception as exc:
            logger.warning("Failed to flush langfuse: %s", exc)


class ChatObserver:
    """一次对话的 Langfuse observation 生命周期管理器。"""

    def __init__(
        self,
        langfuse: Any,
        session_id: str,
        user_id: Optional[str] = None,
    ):
        self._langfuse = langfuse
        self.session_id = session_id
        self.user_id = user_id
        self._trace: Optional[Any] = None
        self._generation: Optional[Any] = None
        self._spans: Dict[str, Any] = {}

    def _safe_call(self, method, *args, **kwargs):
        try:
            return method(*args, **kwargs)
        except Exception as exc:
            logger.warning("Langfuse observation call failed: %s", exc)
            return None

    def start_trace(self, user_message: str, metadata: Optional[dict] = None) -> Optional[Any]:
        if self._trace is not None:
            return self._trace
        # Langfuse v4+ 移除了 lf.trace() API，用 @observe 装饰器替代
        if not hasattr(self._langfuse, "trace"):
            logger.warning("Langfuse SDK v4+ detected — lf.trace() not available, tracing disabled")
            return None
        meta = {"session_id": self.session_id}
        if metadata:
            meta.update(metadata)
        self._trace = self._safe_call(
            self._langfuse.trace,
            id=self.session_id,
            name="hermes-chat",
            user_id=self.user_id,
            metadata=meta,
            input=user_message,
        )
        return self._trace

    def create_generation(
        self,
        user_message: str,
        model: Optional[str] = None,
        cached: bool = False,
    ) -> Optional[str]:
        self.start_trace(user_message, metadata={"cached": cached})
        if self._trace is None:
            return None
        gen_id = f"gen-{uuid.uuid4().hex[:12]}"
        self._generation = self._safe_call(
            self._trace.generation,
            id=gen_id,
            name="hermes-llm",
            input=user_message,
            model=model or "default",
            metadata={"cached": cached},
        )
        return gen_id

    def start_tool_span(self, tool_name: str, args: dict) -> Optional[str]:
        if self._generation is None:
            return None
        span_id = f"span-{uuid.uuid4().hex[:12]}"
        span = self._safe_call(
            self._generation.span,
            id=span_id,
            name=tool_name,
            input=args,
        )
        if span is not None:
            self._spans[span_id] = span
        return span_id

    def end_tool_span(
        self,
        span_id: Optional[str],
        result: Any,
        cached: bool = False,
        kind: str = "mcp_call",
    ) -> None:
        span = self._spans.pop(span_id, None) if span_id else None
        if span is None:
            return
        self._safe_call(
            span.update,
            output=result,
            metadata={"cached": cached, "kind": kind},
        )

    def update_usage(
        self,
        input_tokens: int,
        output_tokens: int,
        cached_tokens: int = 0,
    ) -> None:
        if self._generation is None:
            return
        usage: Dict[str, Any] = {
            "input": input_tokens,
            "output": output_tokens,
            "total": input_tokens + output_tokens,
            "unit": "TOKENS",
        }
        metadata: Dict[str, Any] = {}
        if cached_tokens:
            metadata["prompt_cached_tokens"] = cached_tokens
        self._safe_call(
            self._generation.update,
            usage=usage,
            metadata=metadata,
        )

    def end_generation(self, output: str) -> None:
        if self._generation is None:
            return
        self._safe_call(self._generation.update, output=output)
        self._generation = None

    def record_error(self, message: str) -> None:
        if self._generation is not None:
            self._safe_call(self._generation.update, metadata={"error": message})
        if self._trace is not None:
            self._safe_call(self._trace.update, metadata={"error": message})
