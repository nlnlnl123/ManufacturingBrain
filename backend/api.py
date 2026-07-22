"""MES REST API — 直连 TimescaleDB 提供真实生产数据

作为前端统一数据接口，替代前端页面中的硬编码 mock 数据。

提供接口：
- GET /api/v1/equipments                  设备列表（从传感器数据反推）
- GET /api/v1/equipment/{id}/sensors      某设备的传感器类型列表
- GET /api/v1/sensors/trend               传感器历史趋势
- GET /api/v1/alarms                      报警列表
- GET /api/v1/workorders                  工单列表
- GET /api/v1/sensors/thresholds          所有传感器阈值配置

启动：
    uvicorn backend.api:app --host 0.0.0.0 --port 8002 --reload
"""

from __future__ import annotations

import logging
import os
import time
import threading
import hmac
import json
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import psycopg2
import psycopg2.extras
from psycopg2 import pool
import csv
import io
import structlog

from fastapi.responses import Response as FastAPIResponse

from adapters.logging_config import setup_logging as setup_structlog

# 替换标准 logging 为 structlog
setup_structlog(service_name="backend", log_level=os.getenv("LOG_LEVEL", "INFO"))
logger = structlog.get_logger()

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from starlette.concurrency import run_in_threadpool
from slowapi.errors import RateLimitExceeded

from backend.auth import (
    ALGORITHM,
    create_token,
    get_current_user,
    JWT_KID,
    JWT_PUBLIC_KEY,
    require_user,
    revoke_token,
    TokenResponse,
    UserInfo,
    verify_bearer_token,
    verify_bearer_token_async,
)
from backend.models import (
    IncidentListResponse,
    IncidentSummaryResponse,
    IncidentTimelineResponse,
)
from backend.repository.incidents import (
    get_equipment_incident_summary,
    get_incident_timeline,
    list_incidents,
)

# 从规范来源导入阈值常量（与 mock_gen 共用）
from adapters.scada_adapter import SENSOR_LABELS, SENSOR_THRESHOLDS
from backend.pagination import PaginatedResponse, parse_pagination

DB_CONFIG = {
    "host": os.getenv("TIMESCALEDB_HOST", "localhost"),
    "port": int(os.getenv("TIMESCALEDB_PORT", "5432")),
    "database": os.getenv("TIMESCALEDB_DB", "manufacturing"),
    "user": os.getenv("TIMESCALEDB_USER", "postgres"),
    "password": os.getenv("TIMESCALEDB_PASSWORD", "devpassword"),
}

_db_pool: Optional[pool.SimpleConnectionPool] = None


def _get_pool() -> pool.SimpleConnectionPool:
    global _db_pool
    if _db_pool is None:
        _db_pool = pool.SimpleConnectionPool(
            minconn=2,
            maxconn=10,
            **DB_CONFIG,
        )
    return _db_pool


def _get_conn():
    try:
        return _get_pool().getconn()
    except psycopg2.OperationalError:
        raise HTTPException(status_code=503, detail="Database unavailable")


def _release_conn(conn):
    if conn:
        try:
            _get_pool().putconn(conn)
        except Exception:
            pass


def _query_sync(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    conn = _get_conn()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]
    finally:
        _release_conn(conn)


async def _query(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    """在线程池中执行同步数据库查询，避免阻塞 Uvicorn 事件循环。"""
    return await run_in_threadpool(_query_sync, sql, params)


def _friendly_name(eid: str) -> tuple[str, str]:
    """给设备生成友好名称和产线编码"""
    parts = eid.split("-")
    if len(parts) == 3 and parts[0].isalpha():
        return f"产线{parts[0].upper()} 设备{parts[2]}", f"{parts[0].upper()}-{parts[1]}"
    return eid, "L01"


def _compute_thresholds(sensor_type: str) -> Dict[str, Any]:
    """返回传感器类型的五级阈值硬编码值，基于 adapters.scada_adapter.SENSOR_THRESHOLDS。"""
    cfg = SENSOR_THRESHOLDS.get(sensor_type)
    if cfg:
        return {
            "critical_high": float(cfg["critical_high"]),
            "warning_high": float(cfg["warning_high"]),
            "warning_low": float(cfg["warning_low"]),
            "critical_low": float(cfg["critical_low"]),
            "unit": str(cfg["unit"]),
            "label": SENSOR_LABELS.get(sensor_type, sensor_type),
        }
    # 兜底
    return {
        "critical_high": 100.0,
        "warning_high": 80.0,
        "warning_low": 20.0,
        "critical_low": 0.0,
        "unit": "",
        "label": SENSOR_LABELS.get(sensor_type, sensor_type),
    }


def _compute_threshold(sensor_type: str) -> float:
    """返回预警上限（warning_high）。"""
    return _compute_thresholds(sensor_type)["warning_high"]


# ---------------------------------------------------------------------------
# Pydantic 模型
# ---------------------------------------------------------------------------

class EquipmentSummary(BaseModel):
    equipment_id: str
    name: str
    line_code: str
    status: str = "running"
    health_score: float = 100.0
    sensor_types: List[str] = []


class SensorReading(BaseModel):
    sensor_type: str
    value: float
    unit: str
    threshold: float
    critical_high: float
    warning_high: float
    warning_low: float
    critical_low: float


class EquipmentDetail(EquipmentSummary):
    last_fault_time: Optional[datetime] = None
    runtime_minutes: int = 0
    sensors: List[SensorReading] = []


class SensorTrend(BaseModel):
    equipment_id: str
    sensor_type: str
    unit: str
    operation_mode: str = "normal"
    threshold: float  # 兼容旧前端：等于 warning_high
    critical_high: float
    warning_high: float
    warning_low: float
    critical_low: float
    timestamps: List[str]
    values: List[float]
    quality_codes: List[int]


class AnomalySegment(BaseModel):
    start_time: str
    end_time: str
    duration_minutes: int
    peak_value: float
    avg_value: float
    threshold: float
    level: str = "warning"  # warning | critical


class AlarmItem(BaseModel):
    time: datetime
    equipment_id: str
    alarm_code: str
    alarm_level: int
    description: str
    status: str


class WorkorderItem(BaseModel):
    workorder_id: str
    equipment_id: str
    status: str
    priority: int
    planned_start_time: Optional[datetime]
    planned_end_time: Optional[datetime]
    description: str


class GanttWorkorder(BaseModel):
    workorder_id: str
    type: str
    type_label: str
    status: str
    priority: int
    description: str
    planned_start: Optional[datetime]
    planned_end: Optional[datetime]
    actual_start: Optional[datetime]
    actual_end: Optional[datetime]
    assigned_to: Optional[str]
    progress_pct: float
    is_delayed: bool
    delay_minutes: int


class GanttEquipment(BaseModel):
    equipment_id: str
    name: str
    workorders: List[GanttWorkorder]


class GanttLine(BaseModel):
    line_code: str
    name: str
    equipments: List[GanttEquipment]


class DelayedWorkorder(BaseModel):
    workorder_id: str
    equipment_id: str
    equipment_name: str
    description: str
    priority: int
    remaining_minutes: int
    status: str


class GanttStats(BaseModel):
    total: int
    planned: int
    in_progress: int
    completed: int
    cancelled: int
    delayed: int
    completion_rate: float
    bottleneck_equipment: str
    bottleneck_reason: str


class GanttTimeRange(BaseModel):
    start: datetime
    end: datetime


class GanttResponse(BaseModel):
    time_range: GanttTimeRange
    stats: GanttStats
    delayed_list: List[DelayedWorkorder]
    by_line: List[GanttLine]


class SensorSummary(BaseModel):
    sensor_type: str
    label: str
    value: float
    unit: str
    status: str


class MiniTrend(BaseModel):
    sensor_type: str
    label: str
    timestamps: List[str]
    values: List[float]


class EquipmentOverviewItem(BaseModel):
    equipment_id: str
    name: str
    line_code: str
    status: str
    health_score: float
    oee: float
    oee_availability: float = 0.0
    oee_performance: float = 0.0
    oee_quality: float = 0.0
    mtbf_hours: int
    alarms_24h: int
    active_workorders: int
    defect_rate: float = 0.0
    completion_rate: float = 0.0
    sensors_summary: List[SensorSummary]
    mini_trend: Optional[MiniTrend] = None
    top_alarm: str = "正常运行"


class LineStats(BaseModel):
    line_code: str
    name: str
    oee: float
    equipment_count: int
    alarms_24h: int
    active_workorders: int


class RiskRankingItem(BaseModel):
    equipment_id: str
    name: str
    line_code: str
    health_score: float
    health_trend: float
    top_alarm: str
    alarms_24h: int


class OverviewSummary(BaseModel):
    total: int
    running: int
    fault: int
    maintenance: int
    idle: int
    oee_avg: float
    alarms_24h: int
    active_workorders: int
    mtbf_avg_hours: int


class EquipmentOverviewResponse(BaseModel):
    summary: OverviewSummary
    by_line: List[LineStats]
    risk_ranking: List[RiskRankingItem]
    items: List[EquipmentOverviewItem]


class SensorCompareSeries(BaseModel):
    equipment_id: str
    sensor_type: str
    label: str
    unit: str
    color: str
    timestamps: List[str]
    values: List[float]
    avg: float
    max: float
    min: float
    warning_high: float
    warning_low: float


class BaselineSeries(BaseModel):
    sensor_type: str
    label: str
    unit: str
    timestamps: List[str]
    values: List[float]
    avg: float
    upper_band: List[float]
    lower_band: List[float]


class AnomalyEvent(BaseModel):
    time: str
    equipment_id: str
    sensor_type: str
    value: float
    threshold: float
    type: str
    description: str


class SensorCompareResponse(BaseModel):
    time_range: dict
    series: List[SensorCompareSeries]
    baseline: Optional[BaselineSeries] = None
    anomalies: List[AnomalyEvent]
    correlation_matrix: List[List[float]]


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
    """注入安全响应头（defence-in-depth；nginx 边缘亦可配置）。

    使用函数式中间件（与 trace_middleware 一致），避免 BaseHTTPMiddleware
    子类破坏 StreamingResponse（CSV 导出接口）。
    注：HSTS 仅在 HTTPS 下生效，故不在应用层设置，交由 TLS 终止层负责。
    """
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
limiter = Limiter(key_func=get_remote_address, default_limits=["200/minute"])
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


# ---- 认证端点 ----
class LoginRequest(BaseModel):
    """登录请求体（FastAPI 技能：Pydantic model 优于 query params 和 guard clause）"""
    username: str = Field(..., min_length=1, description="用户名")
    password: str = Field(..., min_length=1, description="密码")


@app.post("/api/v1/auth/login", response_model=TokenResponse)
async def login(req: LoginRequest):
    """登录（技能指导：使用 Pydantic body、guard clauses 前置守卫）"""
    # fail-closed：未配置管理员凭据时禁用登录端点
    ADMIN_USER = os.getenv("ADMIN_USER")
    ADMIN_PASS = os.getenv("ADMIN_PASSWORD")
    if ADMIN_USER is None or ADMIN_PASS is None:
        raise HTTPException(status_code=503, detail="Authentication not configured")
    # 恒定时间比较，避免计时侧信道泄露
    if not hmac.compare_digest(req.username, ADMIN_USER) or not hmac.compare_digest(
        req.password, ADMIN_PASS
    ):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token = create_token(username=req.username, role="admin")
    from backend.auth import ACCESS_TOKEN_EXPIRE_MINUTES
    return TokenResponse(access_token=token, expires_in=ACCESS_TOKEN_EXPIRE_MINUTES * 60)


@app.post("/api/v1/auth/logout")
async def logout(authorization: Optional[str] = Header(None)):
    """吊销当前令牌（基于 jti 的黑名单，TTL 至原过期时间）。

    不依赖 get_current_user，仅吊销请求中携带的 bearer 令牌，
    因此即使在 dev bypass 模式下也可调用。
    """
    if not authorization:
        raise HTTPException(status_code=400, detail="Missing Authorization header")
    claims = verify_bearer_token(authorization)
    if not claims:
        raise HTTPException(status_code=401, detail="Invalid token")
    await revoke_token(claims.get("jti"), claims.get("exp"))
    return {"status": "ok"}


@app.get("/api/v1/auth/jwks")
async def jwks():
    """发布公钥（JWKS），供外部服务校验本服务签发的 RS/ES 令牌。

    对称算法（HS256）无公钥，返回 404。该端点本就应当公开，无需鉴权。
    """
    if ALGORITHM.startswith("HS"):
        raise HTTPException(status_code=404, detail="JWKS unavailable for symmetric algorithm")
    if not JWT_PUBLIC_KEY:
        raise HTTPException(status_code=404, detail="Public key not configured")
    from jose import jwk as jose_jwk

    key = jose_jwk.construct(JWT_PUBLIC_KEY, ALGORITHM)
    jwk_dict = key.to_dict()
    jwk_dict.update(kid=JWT_KID, use="sig", alg=ALGORITHM)
    return {"keys": [jwk_dict]}


@app.get("/api/v1/auth/me")
async def get_me(current_user: UserInfo = Depends(get_current_user)):
    if current_user is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return current_user


# ---- Redis 可观测性（Redis Observability Skill 指导） ----
@app.get("/api/v1/system/redis")
async def redis_status(user: UserInfo = Depends(get_current_user)):
    """Redis 健康检查、版本、连接数和命中率（需鉴权；内部异常不向客户端泄露）"""
    try:
        import redis as redis_lib
        r = redis_lib.Redis(
            host=os.environ.get("REDIS_HOST", "redis"),
            port=int(os.environ.get("REDIS_PORT", "6379")),
            db=0,
            password=os.environ.get("REDIS_PASSWORD"),
            socket_connect_timeout=2,
            socket_timeout=2,
            decode_responses=True,
        )
        info = r.info()
        hits = info.get("keyspace_hits", 0)
        misses = info.get("keyspace_misses", 0)
        hit_ratio = round(hits / max(hits + misses, 1) * 100, 1) if (hits + misses) > 0 else None
        return {
            "status": "ok",
            "version": info.get("redis_version", "unknown"),
            "used_memory_human": info.get("used_memory_human", "N/A"),
            "connected_clients": info.get("connected_clients", 0),
            "uptime_seconds": info.get("uptime_in_seconds", 0),
            "keyspace_hit_ratio": hit_ratio,
            "command_stats": {
                "total_commands": info.get("total_commands_processed", 0),
                "ops_per_sec": info.get("instantaneous_ops_per_sec", 0),
            },
        }
    except Exception:
        return {"status": "error", "detail": "redis unavailable"}


@app.get("/api/v1/equipments", response_model=PaginatedResponse[EquipmentSummary])
@limiter.limit("60/minute")
async def list_equipments(
    request: Request,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=500),
    user: UserInfo = Depends(get_current_user),
):
    """从设备主数据获取设备列表（分页）"""
    offset, limit = parse_pagination(offset, limit)
    total_row = await _query(
        "SELECT COUNT(*) AS cnt FROM equipment_master "
        "WHERE sensors IS NOT NULL AND sensors <> '[]'::jsonb"
    )
    total = total_row[0]["cnt"] if total_row else 0

    rows = await _query(
        "SELECT equipment_id, sensors FROM equipment_master "
        "WHERE sensors IS NOT NULL AND sensors <> '[]'::jsonb "
        "ORDER BY equipment_id LIMIT %s OFFSET %s",
        (limit, offset),
    )

    items = []
    for r in rows:
        sc = r["sensors"]
        if isinstance(sc, str):
            sc = json.loads(sc)
        items.append(
            EquipmentSummary(
                equipment_id=r["equipment_id"],
                name=_friendly_name(r["equipment_id"])[0],
                line_code=_friendly_name(r["equipment_id"])[1],
                status="running",
                health_score=100.0,
                sensor_types=sc or [],
            )
        )
    return PaginatedResponse.from_list(items, total, offset, limit)


@app.get("/api/v1/equipment/{equipment_id}", response_model=EquipmentDetail)
async def get_equipment(equipment_id: str, user: UserInfo = Depends(get_current_user)):
    """获取单台设备详情（含最新传感器读数、最近故障时间、运行时长）"""
    # 确认设备存在并读取其传感器清单
    meta_rows = await _query(
        "SELECT sensors FROM equipment_master WHERE equipment_id = %s",
        (equipment_id,),
    )
    if not meta_rows:
        raise HTTPException(status_code=404, detail="Equipment not found")

    sensors_cfg = meta_rows[0]["sensors"]
    if isinstance(sensors_cfg, str):
        sensors_cfg = json.loads(sensors_cfg)

    # 最新传感器读数（每个类型取最新一条）
    sensor_rows = await _query(
        "SELECT DISTINCT ON (sensor_type) sensor_type, value, time "
        "FROM scada_sensor_data WHERE equipment_id = %s "
        "ORDER BY sensor_type, time DESC",
        (equipment_id,),
    )
    latest_by_type = {r["sensor_type"]: r for r in sensor_rows}

    sensors = []
    for st in sensors_cfg or []:
        th = _compute_thresholds(st)
        r = latest_by_type.get(st)
        sensors.append(
            SensorReading(
                sensor_type=st,
                value=float(r["value"]) if r else 0.0,
                unit=th["unit"],
                threshold=th["warning_high"],
                critical_high=th["critical_high"],
                warning_high=th["warning_high"],
                warning_low=th["warning_low"],
                critical_low=th["critical_low"],
            )
        )

    # 最近报警时间
    fault_rows = await _query(
        "SELECT MAX(time) as last_fault_time FROM scada_alarms WHERE equipment_id = %s",
        (equipment_id,),
    )
    last_fault_time = fault_rows[0]["last_fault_time"] if fault_rows else None

    # 根据最近 24 小时报警情况计算状态和健康评分
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    alarm_rows = await _query(
        "SELECT alarm_level FROM scada_alarms WHERE equipment_id = %s AND time >= %s",
        (equipment_id, since.isoformat()),
    )
    critical = sum(1 for r in alarm_rows if r.get("alarm_level") == 3)
    warning = sum(1 for r in alarm_rows if r.get("alarm_level") == 2)
    # 避免零星报警直接把健康分扣到 0，保留 30 分保底
    health_score = max(30.0, 100.0 - critical * 8.0 - warning * 3.0)
    status = "running"
    if critical >= 5:
        status = "fault"
    elif critical >= 1 or warning >= 3:
        status = "idle"

    # 运行时长：从最近一条传感器数据往前推 24 小时内的最早数据，作为本次连续运行估算
    runtime_rows = await _query(
        "SELECT MIN(time) as start_time FROM scada_sensor_data "
        "WHERE equipment_id = %s AND time >= %s",
        (equipment_id, since.isoformat()),
    )
    runtime_minutes = 0
    start_time = runtime_rows[0]["start_time"] if runtime_rows else None
    if start_time:
        runtime_minutes = int((datetime.now(timezone.utc) - start_time).total_seconds() // 60)

    name, line_code = _friendly_name(equipment_id)
    return EquipmentDetail(
        equipment_id=equipment_id,
        name=name,
        line_code=line_code,
        status=status,
        health_score=round(health_score, 1),
        last_fault_time=last_fault_time,
        runtime_minutes=runtime_minutes,
        sensors=sensors,
    )


@app.get("/api/v1/equipment/{equipment_id}/sensors")
async def list_equipment_sensors(equipment_id: str, user: UserInfo = Depends(get_current_user)):
    """返回某设备所有传感器类型及阈值（以 equipment_master 为准，避免历史脏数据）"""
    meta_rows = await _query(
        "SELECT sensors FROM equipment_master WHERE equipment_id = %s",
        (equipment_id,),
    )
    if not meta_rows:
        raise HTTPException(status_code=404, detail="Equipment not found")

    sensors = meta_rows[0]["sensors"]
    if isinstance(sensors, str):
        sensors = json.loads(sensors)

    result = []
    for st in sensors or []:
        th = _compute_thresholds(st)
        result.append({
            "sensor_type": st,
            "label": th["label"],
            "unit": th["unit"],
            "threshold": _compute_threshold(st),
        })
    return result


@app.get("/api/v1/sensors/trend", response_model=SensorTrend)
@limiter.limit("30/minute")
async def sensor_trend(
    request: Request,
    equipment_id: str,
    sensor_type: str,
    hours: int = Query(default=24, ge=1, le=168),
    operation_mode: str = Query(default="normal"),
    user: UserInfo = Depends(get_current_user),
):
    """查询传感器历史趋势"""
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    rows = await _query(
        "SELECT time, value, quality_code FROM scada_sensor_data "
        "WHERE equipment_id = %s AND sensor_type = %s AND operation_mode = %s AND time >= %s "
        "ORDER BY time ASC LIMIT 5000",
        (equipment_id, sensor_type, operation_mode, since.isoformat()),
    )
    if not rows:
        raise HTTPException(status_code=404, detail="No sensor data found")

    th = _compute_thresholds(sensor_type)
    return SensorTrend(
        equipment_id=equipment_id,
        sensor_type=sensor_type,
        unit=th["unit"],
        operation_mode=operation_mode,
        threshold=th["warning_high"],
        critical_high=th["critical_high"],
        warning_high=th["warning_high"],
        warning_low=th["warning_low"],
        critical_low=th["critical_low"],
        timestamps=[str(r["time"]) for r in rows],
        values=[float(r["value"]) for r in rows],
        quality_codes=[int(r.get("quality_code", 0)) for r in rows],
    )


@app.get("/api/v1/sensors/anomalies", response_model=List[AnomalySegment])
async def sensor_anomalies(
    equipment_id: str,
    sensor_type: str,
    hours: int = Query(default=24, ge=1, le=168),
    operation_mode: str = Query(default="normal"),
    user: UserInfo = Depends(get_current_user),
):
    """返回某设备某传感器在指定时间范围内的异常分段详情"""
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    rows = await _query(
        "SELECT time, value FROM scada_sensor_data "
        "WHERE equipment_id = %s AND sensor_type = %s AND operation_mode = %s AND time >= %s "
        "ORDER BY time ASC",
        (equipment_id, sensor_type, operation_mode, since.isoformat()),
    )
    if not rows:
        raise HTTPException(status_code=404, detail="No sensor data found")

    threshold = _compute_thresholds(sensor_type)["warning_high"]
    segments: List[AnomalySegment] = []
    start_idx: Optional[int] = None

    for i, r in enumerate(rows):
        v = float(r["value"])
        if v >= threshold:
            if start_idx is None:
                start_idx = i
        elif start_idx is not None:
            vals = [float(rows[j]["value"]) for j in range(start_idx, i)]
            segments.append(
                AnomalySegment(
                    start_time=str(rows[start_idx]["time"]),
                    end_time=str(rows[i - 1]["time"]),
                    duration_minutes=i - start_idx,
                    peak_value=max(vals),
                    avg_value=sum(vals) / len(vals),
                    threshold=threshold,
                )
            )
            start_idx = None

    if start_idx is not None:
        vals = [float(rows[j]["value"]) for j in range(start_idx, len(rows))]
        segments.append(
            AnomalySegment(
                start_time=str(rows[start_idx]["time"]),
                end_time=str(rows[-1]["time"]),
                duration_minutes=len(rows) - start_idx,
                peak_value=max(vals),
                avg_value=sum(vals) / len(vals),
                threshold=threshold,
            )
        )

    return segments


@app.get("/api/v1/alarms", response_model=PaginatedResponse[AlarmItem])
@limiter.limit("60/minute")
async def list_alarms(
    request: Request,
    equipment_id: Optional[str] = None,
    alarm_level: Optional[int] = None,
    hours: int = Query(default=24, ge=1, le=168),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=500),
    user: UserInfo = Depends(get_current_user),
):
    offset, limit = parse_pagination(offset, limit)
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    conditions = ["time >= %s"]
    params: list = [since.isoformat()]
    if equipment_id:
        conditions.append("equipment_id = %s")
        params.append(equipment_id)
    if alarm_level:
        conditions.append("alarm_level = %s")
        params.append(alarm_level)

    where = " AND ".join(conditions)

    total_row = await _query(f"SELECT COUNT(*) as cnt FROM scada_alarms WHERE {where}", tuple(params))
    total = total_row[0]["cnt"] if total_row else 0

    rows = await _query(
        f"SELECT * FROM scada_alarms WHERE {where} ORDER BY time DESC LIMIT %s OFFSET %s",
        tuple(params + [limit, offset]),
    )
    return PaginatedResponse.from_list([AlarmItem(**r) for r in rows], total, offset, limit)


@app.get("/api/v1/workorders", response_model=PaginatedResponse[WorkorderItem])
@limiter.limit("60/minute")
async def list_workorders(
    request: Request,
    status: Optional[str] = None,
    equipment_id: Optional[str] = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=500),
    user: UserInfo = Depends(get_current_user),
):
    offset, limit = parse_pagination(offset, limit)
    conditions = []
    params: list = []
    if status:
        conditions.append("status = %s")
        params.append(status)
    if equipment_id:
        conditions.append("equipment_id = %s")
        params.append(equipment_id)

    where = " AND ".join(conditions) if conditions else "1=1"

    total_row = await _query(f"SELECT COUNT(*) as cnt FROM mes_workorders WHERE {where}", tuple(params))
    total = total_row[0]["cnt"] if total_row else 0

    rows = await _query(
        f"SELECT * FROM mes_workorders WHERE {where} ORDER BY planned_start_time DESC LIMIT %s OFFSET %s",
        tuple(params + [limit, offset]),
    )
    return PaginatedResponse.from_list([WorkorderItem(**r) for r in rows], total, offset, limit)


def _estimate_oee(health_score: float) -> float:
    return round(min(100.0, max(0.0, health_score * 0.92 + 3.0)), 1)


def _estimate_mtbf(health_score: float) -> int:
    return int(round(max(10, health_score * 1.6 + 20)))


def _downsample(timestamps: List[str], values: List[float], max_points: int = 24) -> tuple[List[str], List[float]]:
    if len(timestamps) <= max_points:
        return timestamps, values
    step = len(timestamps) / max_points
    ds_ts: List[str] = []
    ds_vals: List[float] = []
    for i in range(max_points):
        idx = int(i * step)
        if idx < len(timestamps):
            ds_ts.append(timestamps[idx])
            ds_vals.append(values[idx])
    return ds_ts, ds_vals


@app.get("/api/v1/equipments/overview", response_model=EquipmentOverviewResponse)
@limiter.limit("30/minute")
async def equipments_overview(
    request: Request,
    line_code: Optional[str] = None,
    user: UserInfo = Depends(get_current_user),
):
    """设备概览聚合接口：统计、产线分布、风险排行、设备详情（含迷你趋势）"""
    since_24h = datetime.now(timezone.utc) - timedelta(hours=24)

    # 从设备主数据读取列表，避免清空历史数据后页面为空
    all_eq_rows = await _query(
        "SELECT equipment_id FROM equipment_master ORDER BY equipment_id"
    )
    all_eq_ids = [r["equipment_id"] for r in all_eq_rows]

    filtered_ids: List[str] = []
    eq_info: Dict[str, dict] = {}
    for eid in all_eq_ids:
        name, lc = _friendly_name(eid)
        if line_code and lc != line_code:
            continue
        filtered_ids.append(eid)
        eq_info[eid] = {"name": name, "line_code": lc}

    if not filtered_ids:
        return EquipmentOverviewResponse(
            summary=OverviewSummary(
                total=0, running=0, fault=0, maintenance=0, idle=0,
                oee_avg=0.0, alarms_24h=0, active_workorders=0, mtbf_avg_hours=0,
            ),
            by_line=[],
            risk_ranking=[],
            items=[],
        )

    placeholders = ",".join(["%s"] * len(filtered_ids))

    alarm_rows = await _query(
        f"SELECT equipment_id, alarm_code, alarm_level, description, time FROM scada_alarms "
        f"WHERE equipment_id IN ({placeholders}) AND time >= %s ORDER BY time DESC",
        tuple(filtered_ids) + (since_24h.isoformat(),),
    )
    alarms_by_eq: Dict[str, list] = {eid: [] for eid in filtered_ids}
    for r in alarm_rows:
        if r["equipment_id"] in alarms_by_eq:
            alarms_by_eq[r["equipment_id"]].append(r)

    wo_rows = await _query(
        f"SELECT equipment_id, COUNT(*) as cnt FROM mes_workorders "
        f"WHERE equipment_id IN ({placeholders}) AND status IN ('planned', 'in_progress') "
        f"GROUP BY equipment_id",
        tuple(filtered_ids),
    )
    wo_by_eq: Dict[str, int] = {r["equipment_id"]: r["cnt"] for r in wo_rows}

    meta_rows = await _query(
        f"SELECT equipment_id, sensors FROM equipment_master WHERE equipment_id IN ({placeholders})",
        tuple(filtered_ids),
    )
    sensors_by_eq: Dict[str, List[str]] = {}
    for r in meta_rows:
        sc = r["sensors"]
        if isinstance(sc, str):
            sc = json.loads(sc)
        sensors_by_eq[r["equipment_id"]] = sc or []

    sensor_rows = await _query(
        f"SELECT DISTINCT ON (equipment_id, sensor_type) equipment_id, sensor_type, value, time "
        f"FROM scada_sensor_data WHERE equipment_id IN ({placeholders}) "
        f"ORDER BY equipment_id, sensor_type, time DESC",
        tuple(filtered_ids),
    )
    latest_by_eq: Dict[str, Dict[str, dict]] = {eid: {} for eid in filtered_ids}
    for r in sensor_rows:
        latest_by_eq[r["equipment_id"]][r["sensor_type"]] = r

    sensor_tr_rows = await _query(
        f"SELECT equipment_id, sensor_type, time, value FROM scada_sensor_data "
        f"WHERE equipment_id IN ({placeholders}) AND time >= %s "
        f"ORDER BY equipment_id, sensor_type, time ASC",
        tuple(filtered_ids) + (since_24h.isoformat(),),
    )
    sensor_trend_by_eq: Dict[str, Dict[str, list]] = {eid: {} for eid in filtered_ids}
    for r in sensor_tr_rows:
        if r["equipment_id"] in sensor_trend_by_eq:
            st = r["sensor_type"]
            if st not in sensor_trend_by_eq[r["equipment_id"]]:
                sensor_trend_by_eq[r["equipment_id"]][st] = []
            sensor_trend_by_eq[r["equipment_id"]][st].append(r)

    # ── 真实 OEE 和子维度（来自 equipment_status_log） ──
    status_rows = await _query(
        f"SELECT DISTINCT ON (equipment_id) equipment_id, oee_percent, availability_percent, "
        f"performance_percent, quality_percent FROM equipment_status_log "
        f"WHERE equipment_id IN ({placeholders}) AND time >= %s "
        f"ORDER BY equipment_id, time DESC",
        tuple(filtered_ids) + (since_24h.isoformat(),),
    )
    oee_by_eq: Dict[str, dict] = {}
    for r in status_rows:
        oee_by_eq[r["equipment_id"]] = {
            "oee": float(r.get("oee_percent") or 0),
            "availability": float(r.get("availability_percent") or 0),
            "performance": float(r.get("performance_percent") or 0),
            "quality": float(r.get("quality_percent") or 0),
        }

    # ── 不良率（来自 quality_records，近24h，按设备） ──
    qr_rows = await _query(
        f"SELECT equipment_id, COUNT(*) AS total, "
        f"SUM(CASE WHEN result = 'fail' THEN 1 ELSE 0 END) AS fail_count "
        f"FROM quality_records WHERE equipment_id IN ({placeholders}) AND record_time >= %s "
        f"GROUP BY equipment_id",
        tuple(filtered_ids) + (since_24h.isoformat(),),
    )
    defect_rate_by_eq: Dict[str, float] = {}
    for r in qr_rows:
        total_q = int(r["total"])
        fail = int(r["fail_count"])
        defect_rate_by_eq[r["equipment_id"]] = round(fail / total_q * 100, 1) if total_q > 0 else 0.0

    # ── 生产记录 24h 汇总（用于 OEE 性能率 + 良品率计算） ──
    prod_rows = await _query(
        f"SELECT equipment_id, "
        f"SUM(planned_quantity) AS planned_qty, "
        f"SUM(actual_quantity) AS actual_qty, "
        f"SUM(defect_quantity) AS defect_qty "
        f"FROM mes_production_records WHERE equipment_id IN ({placeholders}) AND record_time >= %s "
        f"GROUP BY equipment_id",
        tuple(filtered_ids) + (since_24h.isoformat(),),
    )
    prod_by_eq: Dict[str, dict] = {}
    for r in prod_rows:
        planned = int(r["planned_qty"] or 0)
        actual = int(r["actual_qty"] or 0)
        defect = int(r["defect_qty"] or 0)
        prod_by_eq[r["equipment_id"]] = {
            "planned": planned,
            "actual": actual,
            "defect": defect,
        }

    # ── 工单完成率（按设备） ──
    wo_stats_rows = await _query(
        f"SELECT equipment_id, "
        f"COUNT(*) AS total, "
        f"SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed "
        f"FROM mes_workorders WHERE equipment_id IN ({placeholders}) "
        f"GROUP BY equipment_id",
        tuple(filtered_ids),
    )
    completion_rate_by_eq: Dict[str, float] = {}
    for r in wo_stats_rows:
        total_wo = int(r["total"])
        comp = int(r["completed"])
        completion_rate_by_eq[r["equipment_id"]] = round(comp / total_wo * 100, 1) if total_wo > 0 else 0.0

    # ── 工单运行时间统计（用于 OEE 可用率 = 实际运行时长 / 计划运行时长 × 100%） ──
    wo_duration_rows = await _query(
        f"SELECT equipment_id, "
        f"COALESCE(SUM(planned_end_time - planned_start_time), INTERVAL '0') AS planned_duration, "
        f"COALESCE(SUM("
        f"  CASE WHEN status = 'completed' "
        f"          AND actual_start_time IS NOT NULL "
        f"          AND actual_end_time IS NOT NULL "
        f"     THEN actual_end_time - actual_start_time "
        f"     WHEN actual_start_time IS NOT NULL "
        f"          AND actual_end_time IS NULL "
        f"     THEN NOW() - actual_start_time "  # 进行中：已运行时长
        f"     ELSE INTERVAL '0' END"
        f"), INTERVAL '0') AS actual_duration "
        f"FROM mes_workorders "
        f"WHERE equipment_id IN ({placeholders}) "
        f"  AND planned_start_time < NOW() "
        f"  AND planned_end_time > %s "
        f"  AND planned_start_time IS NOT NULL "
        f"  AND planned_end_time IS NOT NULL "
        f"GROUP BY equipment_id",
        tuple(filtered_ids) + (since_24h.isoformat(),),
    )
    wo_avail_by_eq: Dict[str, float] = {}
    for r in wo_duration_rows:
        eid = r["equipment_id"]
        planned = r["planned_duration"] or timedelta(0)
        actual = r["actual_duration"] or timedelta(0)
        p_sec = planned.total_seconds()
        a_sec = actual.total_seconds()
        if p_sec > 0 and a_sec > 0:
            wo_avail_by_eq[eid] = round(min(100.0, a_sec / p_sec * 100.0), 1)

    # ── 真实 MTBF：近 7 天报警间隔均值 ──
    since_168h = datetime.now(timezone.utc) - timedelta(hours=168)
    mtbf_alarm_rows = await _query(
        f"SELECT equipment_id, time FROM scada_alarms "
        f"WHERE equipment_id IN ({placeholders}) AND time >= %s "
        f"ORDER BY equipment_id, time ASC",
        tuple(filtered_ids) + (since_168h.isoformat(),),
    )
    alarm_times_by_eq: Dict[str, List[datetime]] = {eid: [] for eid in filtered_ids}
    for r in mtbf_alarm_rows:
        alarm_times_by_eq[r["equipment_id"]].append(r["time"])
    mtbf_by_eq: Dict[str, int] = {}
    for eid, times in alarm_times_by_eq.items():
        if len(times) < 2:
            mtbf_by_eq[eid] = 168  # 无足够故障→兜底 168h
        else:
            intervals = [(times[i + 1] - times[i]).total_seconds() / 3600 for i in range(len(times) - 1)]
            mtbf_by_eq[eid] = int(sum(intervals) / len(intervals))

    _ALARM_CODE_TO_SENSOR = {
        "TEMP": "temperature",
        "VIB": "vibration",
        "PRES": "pressure",
        "CUR": "current",
        "VOLT": "voltage",
        "LOAD": "spindle_load",
        "FLOW": "flow_rate",
        "CLAMP": "clamping_force",
    }
    _SENSOR_PRIORITY = [
        "temperature", "vibration", "pressure", "current",
        "voltage", "spindle_load", "flow_rate", "clamping_force",
    ]

    items: List[EquipmentOverviewItem] = []
    status_counts: Dict[str, int] = {"running": 0, "idle": 0, "fault": 0, "maintenance": 0, "offline": 0}
    oee_sum = 0.0
    mtbf_sum = 0
    total_alarms = 0
    total_active_wo = 0
    line_map: Dict[str, dict] = {}

    for eid in filtered_ids:
        info = eq_info[eid]
        name = info["name"]
        lc = info["line_code"]

        eq_alarms = alarms_by_eq.get(eid, [])
        critical = sum(1 for r in eq_alarms if r.get("alarm_level") == 3)
        warning = sum(1 for r in eq_alarms if r.get("alarm_level") == 2)
        alarms_24h = len(eq_alarms)
        # 避免零星报警直接把健康分扣到 0，保留 30 分保底
        health_score = max(30.0, 100.0 - critical * 8.0 - warning * 3.0)
        status = "running"
        if critical >= 5:
            status = "fault"
        elif critical >= 1 or warning >= 3:
            status = "idle"

        # 计算 24h 内次数最多的报警描述作为 top_alarm
        top_alarm_desc = "正常运行"
        if eq_alarms:
            code_counts: Dict[str, int] = {}
            code_desc: Dict[str, str] = {}
            for r in eq_alarms:
                code = r.get("alarm_code", "")
                code_counts[code] = code_counts.get(code, 0) + 1
                if code not in code_desc:
                    code_desc[code] = r.get("description") or code
            top_code = max(code_counts, key=code_counts.get)
            top_alarm_desc = code_desc.get(top_code, top_code)

        oee = _estimate_oee(health_score)
        mtbf = _estimate_mtbf(health_score)
        oee_avail = 0.0
        oee_perf = 0.0
        oee_qual = 0.0

        oee_data = oee_by_eq.get(eid, {})
        if oee_data:
            oee = oee_data.get("oee", oee)
            oee_avail = oee_data.get("availability", 0.0)
            oee_perf = oee_data.get("performance", 0.0)
            oee_qual = oee_data.get("quality", 0.0)
        else:
            # 无 equipment_status_log：从工单 + 生产记录 + 设备状态独立计算 OEE 子维度
            # 可用率 = 实际运行时长 / 计划运行时长 × 100%（优先从工单计算）
            wo_avail = wo_avail_by_eq.get(eid)
            if wo_avail is not None and wo_avail > 0:
                oee_avail = wo_avail
            else:
                # 无工单数据，从设备状态 + 报警估算
                if status == "offline":
                    oee_avail = 0.0
                elif status == "fault":
                    oee_avail = round(max(0.0, min(100.0, 100.0 - critical * 15.0)), 1)
                elif status == "idle":
                    oee_avail = round(max(0.0, min(100.0, 50.0 - critical * 5.0)), 1)
                else:  # running
                    oee_avail = round(max(0.0, min(100.0, 100.0 - critical * 8.0)), 1)

            # 性能率 = 实际总产量 / 计划总产量 × 100%
            # 良品率 = (实际 - 缺陷) / 实际 × 100%
            prod = prod_by_eq.get(eid, {})
            planned_qty = prod.get("planned", 0)
            actual_qty = prod.get("actual", 0)
            if planned_qty > 0 and actual_qty > 0:
                oee_perf = round(max(0.0, min(100.0, actual_qty / planned_qty * 100.0)), 1)
                defect_qty = prod.get("defect", 0)
                oee_qual = round(max(0.0, min(100.0, (actual_qty - defect_qty) / actual_qty * 100.0)), 1)
            else:
                oee_perf = round(max(0.0, min(100.0, health_score)), 1)
                dr = defect_rate_by_eq.get(eid, 0.0)
                if dr > 0:
                    oee_qual = round(max(0.0, min(100.0, 100.0 - dr)), 1)
                else:
                    oee_qual = round(max(0.0, min(100.0, health_score * 0.85)), 1)

            # OEE 总分 = 可用率 × 性能率 × 良品率（标准公式，保持与子维度一致）
            oee = round(max(0.0, min(100.0, oee_avail * oee_perf * oee_qual / 10000.0)), 1)

        mtbf = mtbf_by_eq.get(eid, mtbf)
        defect_rate = defect_rate_by_eq.get(eid, 0.0)
        completion_rate_val = completion_rate_by_eq.get(eid, 0.0)

        active_wo = wo_by_eq.get(eid, 0)

        sensors_cfg = sensors_by_eq.get(eid, [])
        latest = latest_by_eq.get(eid, {})

        sensors_summary: List[SensorSummary] = []
        for st in sensors_cfg[:4]:
            th = _compute_thresholds(st)
            r = latest.get(st)
            val = float(r["value"]) if r else 0.0
            s = "normal"
            if val >= th["critical_high"] or val <= th["critical_low"]:
                s = "critical"
            elif val >= th["warning_high"] or val <= th["warning_low"]:
                s = "warning"
            sensors_summary.append(SensorSummary(
                sensor_type=st,
                label=th["label"],
                value=val,
                unit=th["unit"],
                status=s,
            ))

        # 选择 24h 内报警次数最多的已配置传感器作为迷你趋势
        sensor_alarm_counts: Dict[str, int] = {}
        for alarm in eq_alarms:
            code = alarm.get("alarm_code", "")
            for prefix, st in _ALARM_CODE_TO_SENSOR.items():
                if code.startswith(prefix):
                    sensor_alarm_counts[st] = sensor_alarm_counts.get(st, 0) + 1
                    break

        configured_sensors = set(sensors_cfg)
        sensor_alarm_counts = {
            st: cnt for st, cnt in sensor_alarm_counts.items() if st in configured_sensors
        }
        if sensor_alarm_counts:
            top_sensor = max(
                sensor_alarm_counts,
                key=lambda st: (sensor_alarm_counts[st], -_SENSOR_PRIORITY.index(st) if st in _SENSOR_PRIORITY else -99),
            )
        elif sensors_summary:
            top_sensor = next(
                (s.sensor_type for s in sensors_summary if s.status in ("critical", "warning")),
                sensors_summary[0].sensor_type,
            )
        else:
            top_sensor = None

        mini_trend = None
        if top_sensor:
            eq_sensor_data = sensor_trend_by_eq.get(eid, {}).get(top_sensor, [])
            if eq_sensor_data:
                all_ts = [str(r["time"]) for r in eq_sensor_data]
                all_vals = [float(r["value"]) for r in eq_sensor_data]
                ds_ts, ds_vals = _downsample(all_ts, all_vals, 24)
                th = _compute_thresholds(top_sensor)
                mini_trend = MiniTrend(
                    sensor_type=top_sensor,
                    label=th["label"],
                    timestamps=ds_ts,
                    values=ds_vals,
                )

        item = EquipmentOverviewItem(
            equipment_id=eid,
            name=name,
            line_code=lc,
            status=status,
            health_score=round(health_score, 1),
            oee=oee,
            oee_availability=round(oee_avail, 1),
            oee_performance=round(oee_perf, 1),
            oee_quality=round(oee_qual, 1),
            mtbf_hours=mtbf,
            alarms_24h=alarms_24h,
            active_workorders=active_wo,
            defect_rate=defect_rate,
            completion_rate=completion_rate_val,
            sensors_summary=sensors_summary,
            mini_trend=mini_trend,
            top_alarm=top_alarm_desc,
        )
        items.append(item)

        status_counts[status] = status_counts.get(status, 0) + 1
        oee_sum += oee
        mtbf_sum += mtbf
        total_alarms += alarms_24h
        total_active_wo += active_wo

        if lc not in line_map:
            line_map[lc] = {
                "line_code": lc,
                "name": f"产线{lc.split('-')[0]}",
                "equipment_count": 0,
                "oee_sum": 0.0,
                "alarms_24h": 0,
                "active_workorders": 0,
            }
        line_map[lc]["equipment_count"] += 1
        line_map[lc]["oee_sum"] += oee
        line_map[lc]["alarms_24h"] += alarms_24h
        line_map[lc]["active_workorders"] += active_wo

    by_line: List[LineStats] = []
    for lc, ld in line_map.items():
        avg_oee = round(ld["oee_sum"] / ld["equipment_count"], 1) if ld["equipment_count"] > 0 else 0.0
        by_line.append(LineStats(
            line_code=lc,
            name=ld["name"],
            oee=avg_oee,
            equipment_count=ld["equipment_count"],
            alarms_24h=ld["alarms_24h"],
            active_workorders=ld["active_workorders"],
        ))

    sorted_items = sorted(items, key=lambda x: x.health_score)
    risk_ranking: List[RiskRankingItem] = []
    for item in sorted_items[:5]:
        risk_ranking.append(RiskRankingItem(
            equipment_id=item.equipment_id,
            name=item.name,
            line_code=item.line_code,
            health_score=item.health_score,
            health_trend=round(-(100 - item.health_score) * 0.5, 1),
            top_alarm=item.top_alarm,
            alarms_24h=item.alarms_24h,
        ))

    total = len(items)
    summary = OverviewSummary(
        total=total,
        running=status_counts.get("running", 0),
        fault=status_counts.get("fault", 0),
        maintenance=status_counts.get("maintenance", 0),
        idle=status_counts.get("idle", 0),
        oee_avg=round(oee_sum / total, 1) if total > 0 else 0.0,
        alarms_24h=total_alarms,
        active_workorders=total_active_wo,
        mtbf_avg_hours=int(mtbf_sum / total) if total > 0 else 0,
    )

    return EquipmentOverviewResponse(
        summary=summary,
        by_line=by_line,
        risk_ranking=risk_ranking,
        items=items,
    )


@app.get("/api/v1/sensors/compare", response_model=SensorCompareResponse)
@limiter.limit("120/minute")
async def sensors_compare(
    request: Request,
    equipment_id: str,
    sensor_types: str = Query(description="逗号分隔的传感器类型列表，如 temperature,vibration,current"),
    hours: int = Query(default=24, ge=1, le=168),
    operation_mode: str = Query(default="normal"),
    include_baseline: bool = Query(default=True),
    user: UserInfo = Depends(get_current_user),
):
    """多传感器对比接口：同设备多传感器叠加趋势 + 基线对比 + 异常时间线 + 相关性矩阵"""
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    st_list = [s.strip() for s in sensor_types.split(",") if s.strip()]
    if not st_list:
        raise HTTPException(status_code=400, detail="sensor_types cannot be empty")
    if len(st_list) > 6:
        raise HTTPException(status_code=400, detail="Maximum 6 sensor types allowed")

    placeholders = ",".join(["%s"] * len(st_list))
    rows = await _query(
        f"SELECT time, sensor_type, value FROM scada_sensor_data "
        f"WHERE equipment_id = %s AND sensor_type IN ({placeholders}) AND operation_mode = %s AND time >= %s "
        f"ORDER BY time ASC LIMIT 10000",
        (equipment_id, *st_list, operation_mode, since.isoformat()),
    )

    now = datetime.now(timezone.utc)

    data_by_type: Dict[str, Dict[str, Any]] = {}
    color_palette = ["#3b82f6", "#ef4444", "#10b981", "#f59e0b", "#8b5cf6", "#ec4899"]
    anomalies: List[AnomalyEvent] = []

    for idx, st in enumerate(st_list):
        th = _compute_thresholds(st)
        ts_list: List[str] = []
        vals: List[float] = []
        for r in rows:
            if r["sensor_type"] == st:
                ts_list.append(str(r["time"]))
                v = float(r["value"])
                vals.append(v)
                if v >= th["warning_high"]:
                    anomalies.append(AnomalyEvent(
                        time=str(r["time"]),
                        equipment_id=equipment_id,
                        sensor_type=st,
                        value=v,
                        threshold=th["warning_high"],
                        type="high",
                        description=f"{st} 超过预警值",
                    ))
                elif v <= th["warning_low"]:
                    anomalies.append(AnomalyEvent(
                        time=str(r["time"]),
                        equipment_id=equipment_id,
                        sensor_type=st,
                        value=v,
                        threshold=th["warning_low"],
                        type="low",
                        description=f"{st} 低于预警值",
                    ))

        ds_ts, ds_vals = _downsample(ts_list, vals, max_points=200) if len(ts_list) > 200 else (ts_list, vals)

        label_map = {"temperature": "温度", "vibration": "振动", "current": "电流",
                     "pressure": "压力", "flow": "流量", "speed": "转速"}
        data_by_type[st] = {
            "equipment_id": equipment_id,
            "sensor_type": st,
            "label": label_map.get(st, st),
            "unit": th["unit"],
            "color": color_palette[idx % len(color_palette)],
            "timestamps": ds_ts,
            "values": ds_vals,
            "avg": round(sum(vals) / len(vals), 2) if vals else 0.0,
            "max": round(max(vals), 2) if vals else 0.0,
            "min": round(min(vals), 2) if vals else 0.0,
            "warning_high": th["warning_high"],
            "warning_low": th["warning_low"],
        }

    series = [SensorCompareSeries(**data_by_type[st]) for st in st_list if st in data_by_type]

    baseline = None
    if include_baseline and st_list:
        first_st = st_list[0]
        th = _compute_thresholds(first_st)
        avg_val = data_by_type.get(first_st, {}).get("avg", (th["warning_high"] + th["warning_low"]) / 2)
        ts = data_by_type.get(first_st, {}).get("timestamps", [])
        baseline_vals = [avg_val] * len(ts)
        band_width = (th["warning_high"] - th["warning_low"]) * 0.3
        upper = [avg_val + band_width] * len(ts)
        lower = [avg_val - band_width] * len(ts)
        baseline = BaselineSeries(
            sensor_type=first_st + "_baseline",
            label="基线 (正常运行)",
            unit=th["unit"],
            timestamps=ts,
            values=baseline_vals,
            avg=avg_val,
            upper_band=upper,
            lower_band=lower,
        )

    n = len(series)
    corr_matrix = [[0.0] * n for _ in range(n)]
    for i in range(n):
        corr_matrix[i][i] = 1.0
    for i in range(n):
        for j in range(i + 1, n):
            si = series[i]
            sj = series[j]
            min_len = min(len(si.values), len(sj.values))
            if min_len > 5:
                vi = si.values[:min_len]
                vj = sj.values[:min_len]
                mi = sum(vi) / min_len
                mj = sum(vj) / min_len
                num = sum((vi[k] - mi) * (vj[k] - mj) for k in range(min_len))
                di = (sum((v - mi) ** 2 for v in vi)) ** 0.5
                dj = (sum((v - mj) ** 2 for v in vj)) ** 0.5
                if di > 0 and dj > 0:
                    c = num / (di * dj)
                    corr_matrix[i][j] = round(c, 3)
                    corr_matrix[j][i] = round(c, 3)

    anomalies.sort(key=lambda x: x.time)

    return SensorCompareResponse(
        time_range={"start": since.isoformat(), "end": now.isoformat()},
        series=series,
        baseline=baseline,
        anomalies=anomalies[:50],
        correlation_matrix=corr_matrix,
    )


@app.get("/api/v1/workorders/gantt", response_model=GanttResponse)
@limiter.limit("30/minute")
async def workorders_gantt(
    request: Request,
    days: int = Query(default=3, ge=1, le=14),
    user: UserInfo = Depends(get_current_user),
):
    """工单甘特图聚合接口：统计、延期预警、按产线/设备分层的工单甘特图数据"""
    now = datetime.now(timezone.utc)
    start_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end_time = start_of_day + timedelta(days=days)

    rows = await _query(
        "SELECT * FROM mes_workorders "
        "WHERE (planned_end_time >= %s AND planned_start_time <= %s) "
        "OR status IN ('planned', 'in_progress') "
        "ORDER BY equipment_id, planned_start_time",
        (start_of_day.isoformat(), end_time.isoformat()),
    )

    eq_rows = await _query(
        "SELECT DISTINCT equipment_id FROM scada_sensor_data ORDER BY equipment_id"
    )
    all_eq_ids = [r["equipment_id"] for r in eq_rows]

    eq_wo_count: Dict[str, int] = {}
    line_map: Dict[str, Dict[str, Any]] = {}
    delayed_list: List[DelayedWorkorder] = []
    status_counts = {"planned": 0, "in_progress": 0, "completed": 0, "cancelled": 0, "delayed": 0}

    for r in rows:
        eid = r["equipment_id"]
        eq_wo_count[eid] = eq_wo_count.get(eid, 0) + 1

        status = r["status"]
        status_counts[status] = status_counts.get(status, 0) + 1

        planned_end = r["planned_end_time"]
        is_delayed = False
        delay_minutes = 0
        if planned_end and now > planned_end and status in ("planned", "in_progress"):
            is_delayed = True
            delay_minutes = int((now - planned_end).total_seconds() / 60)
            status_counts["delayed"] = status_counts.get("delayed", 0) + 1

            name, _ = _friendly_name(eid)
            remaining = 0 if is_delayed else max(0, int((planned_end - now).total_seconds() / 60))
            delayed_list.append(DelayedWorkorder(
                workorder_id=r["workorder_id"],
                equipment_id=eid,
                equipment_name=name,
                description=r.get("description", ""),
                priority=r.get("priority", 3),
                remaining_minutes=remaining,
                status=status,
            ))

        name, lc = _friendly_name(eid)
        if lc not in line_map:
            line_map[lc] = {
                "line_code": lc,
                "name": f"产线{lc.split('-')[0]}",
                "equipments": {},
            }
        if eid not in line_map[lc]["equipments"]:
            line_map[lc]["equipments"][eid] = {
                "equipment_id": eid,
                "name": name,
                "workorders": [],
            }

        progress_pct = 0.0
        if status == "completed":
            progress_pct = 100.0
        elif status == "in_progress":
            ps = r["planned_start_time"]
            pe = r["planned_end_time"]
            if ps and pe and pe > ps:
                total = (pe - ps).total_seconds()
                elapsed = (now - ps).total_seconds()
                progress_pct = min(100.0, max(0.0, elapsed / total * 100))

        wo_type = "production"
        type_label = "生产"
        desc = r.get("description", "")
        if "维修" in desc or "维护" in desc or "保养" in desc:
            wo_type = "maintenance"
            type_label = "维修"
        elif "质量" in desc or "检测" in desc:
            wo_type = "quality"
            type_label = "质检"

        gw = GanttWorkorder(
            workorder_id=r["workorder_id"],
            type=wo_type,
            type_label=type_label,
            status=status,
            priority=r.get("priority", 3),
            description=desc,
            planned_start=r["planned_start_time"],
            planned_end=r["planned_end_time"],
            actual_start=r.get("actual_start_time"),
            actual_end=r.get("actual_end_time"),
            assigned_to=r.get("assigned_to"),
            progress_pct=round(progress_pct, 1),
            is_delayed=is_delayed,
            delay_minutes=delay_minutes,
        )
        line_map[lc]["equipments"][eid]["workorders"].append(gw)

    by_line: List[GanttLine] = []
    for lc, ld in sorted(line_map.items()):
        equipments: List[GanttEquipment] = []
        for eid, ed in sorted(ld["equipments"].items()):
            equipments.append(GanttEquipment(
                equipment_id=eid,
                name=ed["name"],
                workorders=ed["workorders"],
            ))
        by_line.append(GanttLine(
            line_code=lc,
            name=ld["name"],
            equipments=equipments,
        ))

    total = len(rows)
    completed = status_counts.get("completed", 0)
    completion_rate = round(completed / total * 100, 1) if total > 0 else 0.0

    bottleneck_eq = ""
    bottleneck_reason = ""
    if eq_wo_count:
        bottleneck_eq = max(eq_wo_count, key=eq_wo_count.get)
        bottleneck_reason = f"排队工单最多 ({eq_wo_count[bottleneck_eq]} 条)"

    delayed_list.sort(key=lambda x: x.priority)
    delayed_list = delayed_list[:10]

    stats = GanttStats(
        total=total,
        planned=status_counts.get("planned", 0),
        in_progress=status_counts.get("in_progress", 0),
        completed=completed,
        cancelled=status_counts.get("cancelled", 0),
        delayed=status_counts.get("delayed", 0),
        completion_rate=completion_rate,
        bottleneck_equipment=bottleneck_eq,
        bottleneck_reason=bottleneck_reason,
    )

    return GanttResponse(
        time_range=GanttTimeRange(start=start_of_day, end=end_time),
        stats=stats,
        delayed_list=delayed_list,
        by_line=by_line,
    )


# ---------------------------------------------------------------------------
# 数据导出端点
# ---------------------------------------------------------------------------

try:
    from openpyxl import Workbook
    HAS_OPENPYXL = True
except ImportError:
    HAS_OPENPYXL = False


@app.get("/api/v1/export/sensors")
async def export_sensors(
    format: str = Query(default="csv", pattern="^(csv|xlsx)$"),
    equipment_id: Optional[str] = None,
    hours: int = Query(default=24, ge=1, le=720),
    user: UserInfo = Depends(get_current_user),
):
    """导出传感器历史数据"""
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    conditions = ["time >= %s"]
    params: list = [since.isoformat()]
    if equipment_id:
        conditions.append("equipment_id = %s")
        params.append(equipment_id)
    where = " AND ".join(conditions)

    rows = await _query(
        f"SELECT time, equipment_id, sensor_type, value, unit, quality_code "
        f"FROM scada_sensor_data WHERE {where} ORDER BY time DESC LIMIT 20000",
        tuple(params),
    )

    if format == "csv":
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["时间", "设备编号", "传感器类型", "数值", "单位", "质量码"])
        for r in rows:
            writer.writerow([
                str(r["time"]), r["equipment_id"], r["sensor_type"],
                float(r["value"]), r["unit"], r.get("quality_code", 0),
            ])
        output.seek(0)
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv; charset=utf-8-sig",
            headers={
                "Content-Disposition":
                    f"attachment; filename=sensors_{datetime.now():%Y%m%d_%H%M}.csv"
            },
        )

    elif format == "xlsx":
        if not HAS_OPENPYXL:
            raise HTTPException(status_code=501, detail="openpyxl not installed")
        wb = Workbook()
        ws = wb.active
        ws.title = "传感器数据"
        ws.append(["时间", "设备编号", "传感器类型", "数值", "单位", "质量码"])
        for r in rows:
            ws.append([
                str(r["time"]), r["equipment_id"], r["sensor_type"],
                float(r["value"]), r["unit"], r.get("quality_code", 0),
            ])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition":
                    f"attachment; filename=sensors_{datetime.now():%Y%m%d_%H%M}.xlsx"
            },
        )

    raise HTTPException(status_code=400, detail=f"Unsupported format: {format}")


@app.get("/api/v1/export/alarms")
async def export_alarms(
    format: str = Query(default="csv", pattern="^(csv|xlsx)$"),
    hours: int = Query(default=168, ge=1, le=720),
    user: UserInfo = Depends(get_current_user),
):
    """导出报警历史数据"""
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    rows = await _query(
        "SELECT time, equipment_id, alarm_code, alarm_level, description "
        "FROM scada_alarms WHERE time >= %s ORDER BY time DESC LIMIT 10000",
        (since.isoformat(),),
    )

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["报警时间", "设备编号", "报警代码", "报警级别", "详情"])
    for r in rows:
        writer.writerow([
            str(r["time"]), r["equipment_id"],
            r["alarm_code"], r["alarm_level"], r.get("description", ""),
        ])
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8-sig",
        headers={
            "Content-Disposition":
                f"attachment; filename=alarms_{datetime.now():%Y%m%d_%H%M}.csv"
        },
    )


@app.get("/api/v1/incidents", response_model=IncidentListResponse)
async def get_incidents(
    equipment_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: UserInfo = Depends(get_current_user),
):
    """查询异常事件列表（懒创建：首次查询时自动聚合写入 incidents 表）"""
    conn = _get_conn()
    try:
        items, total = list_incidents(conn, equipment_id, status, limit, offset)
        return {"items": items, "total": total}
    finally:
        _release_conn(conn)


@app.get("/api/v1/incidents/{incident_id}/timeline", response_model=IncidentTimelineResponse)
async def get_incident_timeline_endpoint(
    incident_id: str,
    user: UserInfo = Depends(get_current_user),
):
    """查询单个事件的故事时间线"""
    conn = _get_conn()
    try:
        timeline = get_incident_timeline(conn, incident_id)
        if not timeline:
            raise HTTPException(status_code=404, detail="incident not found")
        return timeline
    finally:
        _release_conn(conn)


@app.get("/api/v1/equipment/{equipment_id}/incidents/summary", response_model=IncidentSummaryResponse)
async def get_equipment_incidents_summary(
    equipment_id: str,
    user: UserInfo = Depends(get_current_user),
):
    """查询设备的事件摘要（用于设备卡片徽章）"""
    conn = _get_conn()
    try:
        return get_equipment_incident_summary(conn, equipment_id)
    finally:
        _release_conn(conn)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8002)
