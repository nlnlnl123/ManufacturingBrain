"""分布式追踪中间件

为每个 HTTP 请求生成或传播 trace_id，绑定到 structlog contextvars，
使得同一请求在所有服务中的日志可通过 trace_id 串联。

用法:
    from common.middleware.trace import trace_middleware
    app.middleware("http")(trace_middleware)
"""
from __future__ import annotations

import uuid

import structlog
from starlette.requests import Request
from starlette.responses import Response


async def trace_middleware(request: Request, call_next) -> Response:
    """FastAPI 中间件：注入 trace_id 到日志上下文"""
    trace_id = request.headers.get("X-Trace-ID", str(uuid.uuid4()))
    service_name = request.app.title if hasattr(request.app, "title") else "unknown"

    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        trace_id=trace_id,
        service=service_name,
    )

    response = await call_next(request)
    response.headers["X-Trace-ID"] = trace_id
    return response
