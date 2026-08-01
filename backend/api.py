"""MES REST API — 直连 TimescaleDB 提供真实生产数据

作为前端统一数据接口，替代前端页面中的硬编码 mock 数据。

架构说明：
- 共享基础设施（DB 助手、阈值、Pydantic 模型、限流器）位于 backend/deps.py。
- 本文件仅保留：中间件、WebSocket / 健康检查等全局端点，以及路由装配。
- 各业务域路由已拆分到 backend/routers/ 子模块：
  - auth       认证 / 会话 / Redis 可观测性
  - equipment  设备列表 / 详情 / 传感器清单
  - sensor     传感器趋势 / 异常分段 / 多传感器对比
  - alarm      报警列表
  - workorder  工单列表 / 甘特图
  - overview   设备概览聚合（OEE / MTBF / 风险排行）
  - export     数据导出（CSV / XLSX）
  - incident   异常事件 / 时间线 / 事件摘要

启动：
    uvicorn backend.api:app --host 0.0.0.0 --port 8002 --reload
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from contextlib import asynccontextmanager
from typing import Optional

import structlog

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from adapters.logging_config import setup_logging as setup_structlog

# 替换标准 logging 为 structlog
setup_structlog(service_name="backend", log_level=os.getenv("LOG_LEVEL", "INFO"))
logger = structlog.get_logger()

from backend.auth import verify_bearer_token_async

# 共享基础设施（DB 助手 / 阈值 / 模型 / 限流器）
from backend.deps import (
    # 命名空间 re-export，保持外部 `from backend.api import X` 兼容
    limiter,
    _compute_threshold,
    _compute_thresholds,
    _downsample,
    _estimate_mtbf,
    _estimate_oee,
    _friendly_name,
    _get_conn,
    _get_pool,
    _query,
    _query_sync,
    _release_conn,
    DB_CONFIG,
    # Pydantic 模型
    AlarmItem,
    AnomalyEvent,
    AnomalySegment,
    BaselineSeries,
    DelayedWorkorder,
    EquipmentDetail,
    EquipmentOverviewItem,
    EquipmentOverviewResponse,
    EquipmentSummary,
    GanttEquipment,
    GanttLine,
    GanttResponse,
    GanttStats,
    GanttTimeRange,
    GanttWorkorder,
    LineStats,
    MiniTrend,
    OverviewSummary,
    RiskRankingItem,
    SensorCompareResponse,
    SensorCompareSeries,
    SensorReading,
    SensorSummary,
    SensorTrend,
    WorkorderItem,
)

__all__ = [
    "limiter",
    "_compute_threshold",
    "_compute_thresholds",
    "_downsample",
    "_estimate_mtbf",
    "_estimate_oee",
    "_friendly_name",
    "_get_conn",
    "_get_pool",
    "_query",
    "_query_sync",
    "_release_conn",
    "DB_CONFIG",
    "AlarmItem",
    "AnomalyEvent",
    "AnomalySegment",
    "BaselineSeries",
    "DelayedWorkorder",
    "EquipmentDetail",
    "EquipmentOverviewItem",
    "EquipmentOverviewResponse",
    "EquipmentSummary",
    "GanttEquipment",
    "GanttLine",
    "GanttResponse",
    "GanttStats",
    "GanttTimeRange",
    "GanttWorkorder",
    "LineStats",
    "MiniTrend",
    "OverviewSummary",
    "RiskRankingItem",
    "SensorCompareResponse",
    "SensorCompareSeries",
    "SensorReading",
    "SensorSummary",
    "SensorTrend",
    "WorkorderItem",
]


# ---------------------------------------------------------------------------
# Redis 报警监听（后台线程）
# ---------------------------------------------------------------------------


def _start_redis_alarm_listener():
    """后台线程：监听 Redis alarm:triggered 频道，广播给 WebSocket 客户端"""
    try:
        import redis as redis_lib
        pool = redis_lib.ConnectionPool(
            host=os.getenv("REDIS_HOST", "localhost"),
            port=int(os.getenv("REDIS_PORT", 6379)),
            db=int(os.getenv("REDIS_DB", "0")),
            max_connections=10,
            decode_responses=True,
            socket_connect_timeout=3,
            socket_timeout=None,  # pubsub 监听需要长连接，不设读取超时
            retry_on_timeout=True,
        )
        redis_client = redis_lib.Redis(connection_pool=pool)
        redis_client.ping()
    except Exception as e:
        logger.warning("Redis alarm listener not started: %s", e)
        return

    pubsub = redis_client.pubsub()
    pubsub.subscribe("alarm:triggered")

    for msg in pubsub.listen():
        if msg["type"] == "message":
            try:
                alarm = json.loads(msg["data"])
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    asyncio.ensure_future(alarm_manager.broadcast(alarm))
            except Exception as e:
                logger.warning("Failed to broadcast alarm: %s", e)


# ---------------------------------------------------------------------------
# FastAPI 应用
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("MES REST API starting, DB: %s:%s", DB_CONFIG["host"], DB_CONFIG["port"])
    # 启动 Redis 报警监听线程
    listener_thread = threading.Thread(target=_start_redis_alarm_listener, daemon=True)
    listener_thread.start()
    yield
    logger.info("MES REST API stopped")


app = FastAPI(title="MES REST API", version="0.1.0", lifespan=lifespan)

# 结构化日志 + 分布式追踪
from common.logging_config import setup_logging
from common.middleware.trace import trace_middleware

setup_logging(level=os.getenv("MCP_LOG_LEVEL", "INFO"), json_output=False)
app.middleware("http")(trace_middleware)

# 安全：CORS 白名单来自环境变量，禁止「通配符 + 凭据」的非法高危组合
_cors_origins = [
    o.strip()
    for o in os.getenv(
        "CORS_ALLOWED_ORIGINS", "http://localhost:5173,http://localhost:3000"
    ).split(",")
    if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=bool(_cors_origins and _cors_origins != ["*"]),
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Trace-ID"],
)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    """注入安全响应头（defence-in-depth；nginx 边缘亦可配置）。"""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; "
        "connect-src 'self' ws: wss:",
    )
    response.headers.setdefault(
        "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
    )
    return response


# ---- Rate Limiting ----
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


# ---------------------------------------------------------------------------
# WebSocket 报警推送
# ---------------------------------------------------------------------------

from fastapi import WebSocket, WebSocketDisconnect


class AlarmConnectionManager:
    """管理 WebSocket 连接并广播报警"""

    def __init__(self):
        self.active: list[WebSocket] = []

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.active.append(ws)

    def disconnect(self, ws: WebSocket):
        if ws in self.active:
            self.active.remove(ws)

    async def broadcast(self, alarm: dict):
        for ws in self.active[:]:
            try:
                await ws.send_json(alarm)
            except Exception:
                self.disconnect(ws)


alarm_manager = AlarmConnectionManager()


def _extract_ws_token(raw: str) -> Optional[str]:
    """从 WebSocket 首帧消息中解析 bearer token。

    支持两种格式：
      - 纯字符串："Bearer xxx"
      - JSON：{"token": "Bearer xxx"} 或 {"type": "auth", "token": "Bearer xxx"}
    """
    if not raw:
        return None
    raw = raw.strip()
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return None
        if isinstance(data, dict):
            tok = data.get("token") or data.get("access_token")
            return tok if isinstance(tok, str) else None
    return raw


@app.websocket("/ws/alarms")
async def ws_alarms(ws: WebSocket):
    """WebSocket 报警推送端点。

    鉴权方式：令牌通过首帧消息传递（避免出现在 URL 中，被日志/历史记录泄露）。
    dev 模式（AUTH_DEV_BYPASS=true）允许匿名连接。
    """
    await ws.accept()
    if os.getenv("AUTH_DEV_BYPASS", "true").lower() in ("true", "1", "yes"):
        authorized = True
    else:
        try:
            raw = await asyncio.wait_for(ws.receive_text(), timeout=10.0)
        except (WebSocketDisconnect, asyncio.TimeoutError):
            await ws.close(code=1008)
            return
        token = _extract_ws_token(raw)
        authorized = token is not None and await verify_bearer_token_async(token) is not None
        if not authorized:
            await ws.close(code=1008)
            return
    await alarm_manager.connect(ws)
    try:
        while True:
            await ws.receive_text()  # 维持连接，忽略后续消息
    except WebSocketDisconnect:
        alarm_manager.disconnect(ws)


@app.get("/health")
async def health():
    return {"status": "ok", "service": "mes-rest-api"}


# ---------------------------------------------------------------------------
# 业务域路由装配（各 router 拆分至 backend/routers/）
# ---------------------------------------------------------------------------
# 注意：include_router 位于共享定义之后，子模块从 backend.deps 导入基础设施，
# 不存在循环 import。

from backend.routers.auth import router as auth_router
from backend.routers.equipment import router as equipment_router
from backend.routers.sensor import router as sensor_router
from backend.routers.alarm import router as alarm_router
from backend.routers.workorder import router as workorder_router
from backend.routers.overview import router as overview_router
from backend.routers.export import router as export_router
from backend.routers.incident import router as incident_router

app.include_router(auth_router)
app.include_router(equipment_router)
app.include_router(sensor_router)
app.include_router(alarm_router)
app.include_router(workorder_router)
app.include_router(overview_router)
app.include_router(export_router)
app.include_router(incident_router)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8002)
