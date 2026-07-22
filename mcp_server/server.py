"""MCP Server 主入口

基于 FastMCP 2.x 框架构建，注册 8 个标准工具。
通过 SSE 传输协议与 Hermes Agent 通信。

启动::

    python -m mcp_server.server

或在代码中::

    from mcp_server import create_server, run_server
    server = create_server()
    run_server(server)
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Dict, List, Optional

from fastmcp import FastMCP

from adapters.logging_config import setup_logging as setup_structlog

setup_structlog(service_name="mcp-server", log_level=os.getenv("LOG_LEVEL", "INFO"))
import structlog

logger = structlog.get_logger()

from .auth import MCPAuthMiddleware
from .cache import get_cache
from .config import MCPServerConfig, get_default_config
from .tools import ALL_TOOL_CLASSES, ToolContext
from .tools.base import truncate_to_budget

# ---------------------------------------------------------------------------
# 构建 FastMCP 实例
# ---------------------------------------------------------------------------

def create_server(config: Optional[MCPServerConfig] = None) -> FastMCP:
    """创建并配置 FastMCP 应用，注册全部工具

    Args:
        config: 服务配置（None 则使用全局默认）

    Returns:
        已注册工具的 FastMCP 实例
    """
    cfg = config or get_default_config()

    # 配置日志
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    )
    logger.info("Creating MCP Server", name=cfg.server_name, version=cfg.server_version)

    # 创建 FastMCP
    mcp = FastMCP(name=cfg.server_name)

    # 工具上下文
    ctx = ToolContext()
    if os.getenv("MCP_DISABLE_CACHE", "").lower() in ("true", "1", "yes"):
        ctx.cache_disabled = True
        logger.info("MCP cache disabled via MCP_DISABLE_CACHE env")

    # 启动时自动初始化 Neo4j 知识图谱（幂等，仅首次执行）
    try:
        from .init_db import ensure_graph_initialized
        ensure_graph_initialized()
    except Exception as exc:
        logger.warning("Neo4j graph auto-init skipped (non-fatal): %s", exc)

    # ---- 实例化工具 ----
    tools = {cls.TOOL_NAME: cls(ctx) for cls in ALL_TOOL_CLASSES}

    # ------------------------------------------------------------------
    # 注册工具到 FastMCP
    # ------------------------------------------------------------------

    @mcp.tool(name="get_equipment_overview")
    async def get_equipment_overview(
        equipment_id: str,
        alarm_limit: int = 10,
    ) -> str:
        """查询设备综合概览：运行状态 + 告警历史聚合。

        返回的 `valid_alarm_codes` 字段列出了该设备出现过的全部合法报警码，
        Agent 必须从此列表逐字引用报警码，禁止根据命名模式推断新报警码。

        Args:
            equipment_id: 设备ID，如 A-03-001
            alarm_limit: 返回告警明细条数上限，默认 10。告警统计不受此限制。
        """
        result = await tools["get_equipment_overview"].execute(
            equipment_id=equipment_id,
            alarm_limit=alarm_limit,
        )
        return _dump(result)

    @mcp.tool(name="get_equipment_health")
    async def get_equipment_health(
        equipment_id: str,
        sensor_types: Optional[List[str]] = None,
        depth: int = 1,
    ) -> str:
        """查询设备健康诊断数据：传感器趋势 + 故障模式 + 知识子图。

        输出体积控制（必读）：depth 对结果体积影响最大。
        - depth=1（推荐）：子图约 10-30K 字符，数据完整可用
        - depth=2：子图可能超过 150K 字符，会被截断
        - 更小：加 sensor_types 过滤或保留 depth=1
        - 如果结果被截断，请直接基于已有数据作答，不要换参数重试

        Args:
            equipment_id: 设备ID，如 A-03-001
            sensor_types: 传感器类型列表，如 ["temperature", "vibration"]；空则查询全部
            depth: 知识子图遍历深度。推荐 depth=1 以控制输出体积防止截断，默认 2 可能体积过大
        """
        result = await tools["get_equipment_health"].execute(
            equipment_id=equipment_id,
            sensor_types=sensor_types,
            depth=depth,
        )
        return _dump(result)

    @mcp.tool(name="query_workorders")
    async def query_workorders(
        status: Optional[str] = None,
        equipment_id: Optional[str] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        limit: int = 50,
        include_summary: bool = True,
    ) -> str:
        """查询工单列表。可按状态/设备/时间范围过滤。

        默认 (include_summary=True) 额外返回 description_summary 字段：
        按描述类型（去掉 '- 设备ID' 后缀）统计学精确的聚合计数，
        避免 Agent 手动数错。适用于需要汇报"X 类工单共 Y 条"的场景。

        Args:
            status: 工单状态：pending / in_progress / completed / cancelled
            equipment_id: 设备ID过滤
            start_time: 起始时间 ISO 格式
            end_time: 结束时间 ISO 格式
            limit: 最大返回条数，默认 50
            include_summary: 是否返回按描述类型的聚合统计
        """
        result = await tools["query_workorders"].execute(
            status=status,
            equipment_id=equipment_id,
            start_time=start_time,
            end_time=end_time,
            limit=limit,
            include_summary=include_summary,
        )
        return _dump(result)

    @mcp.tool(name="query_spare_parts")
    async def query_spare_parts(
        part_id: Optional[str] = None,
        equipment_id: Optional[str] = None,
        low_stock_only: bool = False,
        limit: int = 50,
    ) -> str:
        """查询备件库存。可按备件ID/关联设备过滤，或只看低库存预警。

        Args:
            part_id: 备件ID精确查询，如 SP-001
            equipment_id: 查某设备关联备件
            low_stock_only: 是否只返回低库存备件
            limit: 最大返回条数，默认 50
        """
        result = await tools["query_spare_parts"].execute(
            part_id=part_id,
            equipment_id=equipment_id,
            low_stock_only=low_stock_only,
            limit=limit,
        )
        return _dump(result)

    @mcp.tool(name="create_workorder")
    async def create_workorder(
        equipment_id: str,
        work_type: str,
        description: str,
        priority: str = "medium",
        assigned_to: Optional[str] = None,
    ) -> str:
        """创建维修/检修/巡检工单。

        Args:
            equipment_id: 目标设备ID
            work_type: 工单类型：maintenance / inspection / repair / calibration / upgrade
            description: 工单描述（必填）
            priority: 优先级：urgent(1) / high(2) / medium(3) / low(5)，默认 medium(3)
            assigned_to: 指定负责人
        """
        result = await tools["create_workorder"].execute(
            equipment_id=equipment_id,
            work_type=work_type,
            description=description,
            priority=priority,
            assigned_to=assigned_to,
        )
        return _dump(result)

    @mcp.tool(name="get_equipment_quality")
    async def get_equipment_quality(
        equipment_id: Optional[str] = None,
        hours: int = 24,
        limit: int = 200,
    ) -> str:
        """分析质量检测数据，返回质量摘要、缺陷分布和风险等级。

        Args:
            equipment_id: 按设备过滤
            hours: 分析最近 N 小时的数据，默认 24
            limit: 最大记录数，默认 200
        """
        result = await tools["get_equipment_quality"].execute(
            equipment_id=equipment_id,
            hours=hours,
            limit=limit,
        )
        return _dump(result)

    @mcp.tool(name="generate_report")
    async def generate_report() -> str:
        """生成综合日报，汇总传感器、报警、工单、质量、能耗五大模块数据。"""
        result = await tools["generate_report"].execute()
        return _dump(result)

    # ------------------------------------------------------------------
    # 管理工具
    # ------------------------------------------------------------------

    @mcp.tool(name="get_server_status")
    async def get_server_status() -> str:
        """获取 MCP Server 运行状态、缓存统计、熔断器状态。"""
        cache = get_cache()
        return _dump({
            "success": True,
            "server": cfg.server_name,
            "version": cfg.server_version,
            "cache": {
                "enabled": cache.enabled,
                "connected": cache.is_connected,
                "stats": cache.stats(),
            },
            "circuit_breakers": all_caller_stats(),
            "config": {
                "adapter_mode": cfg.adapter_mode,
                "redis_enabled": cfg.redis_enabled,
                "mfgbrain_url": cfg.mfgbrain_base_url,
            },
        })

    registered_tools = list(getattr(mcp._tool_manager, "_tools", {}).keys())
    logger.info("Registered %d tools + 1 management tool", tool_count=len(registered_tools))
    return mcp


# ---------------------------------------------------------------------------
# 结果序列化（带体积截断）
# ---------------------------------------------------------------------------
# 关键：Hermes 框架会在单条工具结果 >100K 字符时落盘到 /tmp/hermes-results 并只留
# 路径引用，导致 Agent 无法读取而答不出结论（见 mcp_server/tools/base.py 顶部说明）。
# 这里在序列化前先 truncate_to_budget，把每条结果压到阈值以内，避免落盘。
_RESULT_BUDGET = int(os.getenv("MCP_RESULT_CHAR_BUDGET", "90000"))


def _dump(result: Any) -> str:
    return json.dumps(
        truncate_to_budget(result, _RESULT_BUDGET),
        ensure_ascii=False,
        default=str,
    )



# ---------------------------------------------------------------------------
# 运行
# ---------------------------------------------------------------------------

def run_server(config: Optional[MCPServerConfig] = None) -> None:
    """创建并启动 MCP Server

    使用 Streamable HTTP 传输，监听 ``/mcp`` 路径。
    /health 通过 FastMCP 的 custom Starlette 路由添加。
    """
    cfg = config or get_default_config()
    mcp = create_server(cfg)
    logger.info("Starting MCP Server on %s:%d", cfg.host, cfg.port)

    # 添加 /health 路由
    from starlette.responses import JSONResponse as _JSONResponse
    from starlette.routing import Route

    async def _health(request):
        return _JSONResponse({"status": "ok"})

    # 获取 FastMCP 内置的 Starlette app，然后包装
    raw_app = mcp.http_app()

    from starlette.applications import Starlette
    from starlette.middleware import Middleware

    app = Starlette(
        routes=[
            Route("/health", _health),
        ],
        middleware=[],
        lifespan=raw_app.lifespan,
    )
    # 将 FastMCP 的路由挂载到 /mcp
    app.mount("/", raw_app)

    import uvicorn
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_level=cfg.log_level.lower())


# ---------------------------------------------------------------------------
# 模块级 mcp 实例（供 uvicorn 直接引用，惰性初始化）
# ---------------------------------------------------------------------------

_mcp_instance: Optional[FastMCP] = None
_app_instance: Any = None


def _get_mcp() -> FastMCP:
    """惰性获取 FastMCP 实例（仅在首次 import/启动时创建）"""
    global _mcp_instance
    if _mcp_instance is None:
        _mcp_instance = create_server()
    return _mcp_instance


def _get_app() -> Any:
    """惰性获取 ASGI app（包含 health 中间件）"""
    global _app_instance
    if _app_instance is None:
        from starlette.responses import JSONResponse as _JSONResponse
        from starlette.types import ASGIApp, Receive, Scope, Send

        mcp = _get_mcp()
        cfg = get_default_config()
        port = cfg.port
        raw_app = mcp.http_app()

        class _HealthMiddleware:
            """在 /health 返回 200，其余请求透传

            同时修复 Docker 网络中 host.docker.internal 的 Host header 问题。
            """
            def __init__(self, app: ASGIApp) -> None:
                self.app = app
                self._localhost_host = f"localhost:{port}".encode()

            async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
                if scope["type"] == "http":
                    if scope.get("path") == "/health":
                        response = _JSONResponse({"status": "ok"})
                        await response(scope, receive, send)
                        return
                headers = scope.get("headers", [])
                new_headers = []
                for name, value in headers:
                    if name == b"host" and b"host.docker.internal" in value:
                        new_headers.append((b"host", self._localhost_host))
                    else:
                        new_headers.append((name, value))
                scope["headers"] = new_headers
                if scope.get("server") and scope["server"][0] == "host.docker.internal":
                    scope["server"] = ("localhost", scope["server"][1])
                # 认证检查（/health 已在上面返回）
                if scope["type"] == "http":
                    headers_dict = {}
                    for name, value in new_headers:
                        headers_dict[name.decode()] = value.decode()
                    auth_result = MCPAuthMiddleware.authenticate(headers_dict)
                    if auth_result is None:
                        response = _JSONResponse(
                            {"error": "Unauthorized", "message": "Invalid or missing Bearer token"},
                            status_code=401,
                        )
                        await response(scope, receive, send)
                        return
                start = time.time()
                try:
                    await self.app(scope, receive, send)
                finally:
                    elapsed = time.time() - start
                    method = scope.get("method", "UNKNOWN") if scope["type"] == "http" else "UNKNOWN"
                    path = scope.get("path", "/unknown")
                    # MCP 是 JSON-RPC over HTTP POST，统一记录
                    logger.info("http_request", method=method, path=path, duration_ms=round(elapsed * 1000, 2))

        _app_instance = _HealthMiddleware(raw_app)
    return _app_instance


# 兼容旧引用：通过 __getattr__ 实现模块级惰性属性
mcp = None  # 实际由 __getattr__ 拦截
app = None   # 实际由 __getattr__ 拦截


def __getattr__(name):
    """模块级惰性属性"""
    if name == "mcp":
        return _get_mcp()
    if name == "app":
        return _get_app()
    raise AttributeError(f"module 'mcp_server.server' has no attribute {name!r}")


# ---------------------------------------------------------------------------
# CLI 入口：python -m mcp_server.server
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    run_server()
