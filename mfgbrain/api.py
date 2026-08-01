"""MfgBrain FastAPI 服务

将知识图谱引擎能力通过 HTTP API 暴露：

- 设备/故障模式 CRUD 查询
- 基于症状 + 报警的故障诊断
- 设备/模式子图抽取（支持多种可视化格式）
- 反馈闭环（置信度动态调整）

启动::

    uvicorn mfgbrain.api:app --host 0.0.0.0 --port 8080

或在容器内通过::

    python -m mfgbrain.api
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response as FastAPIResponse

from neo4j.graph import Node as Neo4jNode, Relationship as Neo4jRelationship

from adapters.logging_config import setup_logging as setup_structlog

setup_structlog(service_name="mfgbrain", log_level=os.getenv("LOG_LEVEL", "INFO"))
import structlog

logger = structlog.get_logger().bind()

from .auth import get_current_user, UserInfo, verify_service_token

from .client import (
    MfgBrainConnectionError,
    MfgBrainError,
    MfgBrainQueryError,
    Neo4jClient,
)
from .config import MfgBrainConfig, get_default_config
from .feedback import FeedbackLoop, FeedbackSignal
from .pattern_matcher import PatternMatcher
from .repository import GraphRepository
from .schema import GraphSchema
from .schemas import (
    DiagnoseRequest,
    DiagnoseResponse,
    DiagnoseTraceGraph,
    DiagnoseTraceMatch,
    DiagnoseTraceRequest,
    DiagnoseTraceResponse,
    EquipmentSummary,
    FeedbackRequest,
    FeedbackResponse,
    HealthResponse,
    ImpactAnalysisResponse,
    IncidentSyncRequest,
    KnowledgeGraphLink,
    KnowledgeGraphNode,
    KnowledgeGraphQueryRequest,
    KnowledgeGraphResponse,
    ReadyResponse,
    SubgraphFormat,
)
from .subgraph import SubgraphExtractor


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------

def serialize_neo4j_value(value: Any) -> Any:
    """把 Neo4j 专用类型（Date/DateTime/Duration/Point 等）转成 JSON 可序列化类型"""
    if value is None:
        return None
    if isinstance(value, dict):
        return {k: serialize_neo4j_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [serialize_neo4j_value(v) for v in value]
    if isinstance(value, tuple):
        return [serialize_neo4j_value(v) for v in value]
    # neo4j.time.Date / DateTime / Time / Duration / Point
    module_name = type(value).__module__
    if module_name.startswith("neo4j.time"):
        if hasattr(value, "iso_format"):
            return value.iso_format()
        if hasattr(value, "__str__"):
            return str(value)
        return value.isoformat() if hasattr(value, "isoformat") else str(value)
    return value


# ---------------------------------------------------------------------------
# Pydantic 模型已迁移到 mfgbrain/schemas.py
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 应用工厂
# ---------------------------------------------------------------------------

def create_app(config: Optional[MfgBrainConfig] = None) -> FastAPI:
    """构建 FastAPI 应用实例

    Parameters
    ----------
    config : MfgBrainConfig | None
        自定义配置；为 None 时使用默认配置（从环境变量加载）

    Returns
    -------
    FastAPI
        配置好路由、生命周期、依赖注入的应用
    """

    cfg = config or get_default_config()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """应用生命周期：启动时建立 Neo4j 连接，关闭时释放"""
        client: Optional[Neo4jClient] = None
        try:
            client = Neo4jClient(cfg)
            # 立即触发一次连接验证（不强制要求成功，支持 graceful degradation）
            try:
                client.connect()
                healthy = client.healthcheck()
                logger.info("Neo4j connected, healthy=%s", healthy)
                try:
                    GraphSchema.ensure_all(client)
                    logger.info("Graph schema ensured")
                except Exception as e:
                    logger.warning("Graph schema ensure failed: %s", e)
            except MfgBrainConnectionError as e:
                logger.warning(
                    "Neo4j unreachable at startup (%s); running in degraded mode", e
                )
                healthy = False

            repo = GraphRepository(client)
            matcher = PatternMatcher(repo, cfg)
            extractor = SubgraphExtractor(repo, cfg)
            feedback = FeedbackLoop(repo, cfg)

            app.state.config = cfg
            app.state.client = client
            app.state.repo = repo
            app.state.matcher = matcher
            app.state.extractor = extractor
            app.state.feedback = feedback
            app.state.neo4j_healthy = healthy

            yield

        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    logger.exception("Error closing Neo4j client")

    app = FastAPI(
        title="MfgBrain Knowledge Graph API",
        version="0.1.0",
        description=(
            "制造业知识图谱引擎：故障模式匹配、子图可视化、反馈闭环。\n\n"
            "所有 API 路径前缀为 `/api/v1`。"
        ),
        lifespan=lifespan,
    )

    # 结构化日志 + 分布式追踪
    from common.logging_config import setup_logging
    from common.middleware.trace import trace_middleware

    setup_logging(level=os.getenv("MCP_LOG_LEVEL", "INFO"), json_output=False)
    app.middleware("http")(trace_middleware)

    _register_exception_handlers(app)
    _register_routes(app)
    return app


# ---------------------------------------------------------------------------
# 异常处理
# ---------------------------------------------------------------------------

def _register_exception_handlers(app: FastAPI) -> None:
    """统一异常响应格式"""

    @app.exception_handler(MfgBrainConnectionError)
    async def _conn_err_handler(_: Request, exc: MfgBrainConnectionError):
        return JSONResponse(
            status_code=503,
            content={
                "error": "neo4j_unavailable",
                "message": str(exc),
            },
        )

    @app.exception_handler(MfgBrainQueryError)
    async def _query_err_handler(_: Request, exc: MfgBrainQueryError):
        return JSONResponse(
            status_code=500,
            content={
                "error": "query_failed",
                "message": str(exc),
                "cypher": exc.cypher,
            },
        )

    @app.exception_handler(MfgBrainError)
    async def _mfg_err_handler(_: Request, exc: MfgBrainError):
        return JSONResponse(
            status_code=500,
            content={"error": "mfgbrain_error", "message": str(exc)},
        )


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------

def _register_routes(app: FastAPI) -> None:
    """注册所有 HTTP 路由"""

    # -----------------------------------------------------------------------
    # 健康/就绪（不依赖 Neo4j）
    # -----------------------------------------------------------------------

    @app.get("/api/v1/health", response_model=HealthResponse, tags=["health"])
    async def health():
        """进程级健康检查 - 始终 200"""
        return HealthResponse()

    @app.get("/api/v1/ready", response_model=ReadyResponse, tags=["health"])
    async def ready(request: Request):
        """就绪检查 - 包含 Neo4j 状态"""
        client: Optional[Neo4jClient] = getattr(request.app.state, "client", None)
        if client is None:
            return ReadyResponse(
                status="unavailable",
                neo4j=False,
                message="Neo4j client not initialized",
            )
        try:
            ok = client.healthcheck()
        except Exception as e:  # noqa: BLE001
            return ReadyResponse(
                status="unavailable",
                neo4j=False,
                message=str(e),
            )
        if not ok:
            return ReadyResponse(
                status="degraded",
                neo4j=False,
                message="Neo4j connected but healthcheck failed",
            )
        return ReadyResponse(status="ready", neo4j=True, message="OK")

    # -----------------------------------------------------------------------
    # 内部接口：事件同步到知识图谱
    # -----------------------------------------------------------------------

    @app.post("/internal/sync-incident-to-graph", tags=["internal"])
    async def sync_incident_to_graph(
        request: Request,
        payload: IncidentSyncRequest,
        _svc: UserInfo = Depends(verify_service_token),
    ):
        """把事件中的工单/维修记录同步到知识图谱，建立 TRIGGERED_BY/ADDRESSES/RECORDED_FOR 关系"""
        repo: GraphRepository = request.app.state.repo
        result: Dict[str, Any] = {"synced": []}

        if payload.workorder_id:
            wo = {
                "workorder_id": payload.workorder_id,
                "equipment_id": payload.equipment_id,
                "status": "open",
                "type": "emergency_repair",
            }
            repo.create_workorder(
                wo,
                alarm_code=payload.alarm_code,
                pattern_id=payload.pattern_id,
            )
            result["synced"].append(f"workorder:{payload.workorder_id}")

        if payload.maintenance_id:
            mr = {
                "record_id": payload.maintenance_id,
                "equipment_id": payload.equipment_id,
                "status": "completed",
            }
            repo.create_maintenance_record(mr)
            result["synced"].append(f"maintenance:{payload.maintenance_id}")

        return result

    # -----------------------------------------------------------------------
    # 设备
    # -----------------------------------------------------------------------

    @app.get(
        f"/api/v1/equipment/{{equipment_id}}",
        tags=["equipment"],
    )
    async def get_equipment(equipment_id: str, request: Request, user: UserInfo = Depends(get_current_user)):
        """获取设备详情"""
        repo: GraphRepository = request.app.state.repo
        eq = serialize_neo4j_value(repo.get_equipment(equipment_id))
        if eq is None:
            raise HTTPException(
                status_code=404,
                detail={
                    "error": "equipment_not_found",
                    "equipment_id": equipment_id,
                },
            )
        return eq

    @app.get(
        "/api/v1/equipments",
        response_model=List[EquipmentSummary],
        tags=["equipment"],
    )
    async def list_equipments(
        request: Request,
        user: UserInfo = Depends(get_current_user),
        status: Optional[str] = Query(
            default=None,
            description="按状态过滤: running/standby/maintenance/alarm/offline",
        ),
        line_code: Optional[str] = Query(default=None, description="按产线过滤"),
        limit: int = Query(default=100, ge=1, le=500),
    ):
        """设备列表"""
        repo: GraphRepository = request.app.state.repo
        items = repo.list_equipments(status=status, line_code=line_code, limit=limit)
        return [
            EquipmentSummary(
                equipment_id=e.get("equipment_id", ""),
                name=e.get("name", ""),
                model=e.get("model"),
                line_code=e.get("line_code"),
                status=e.get("status", "running"),
                health_score=float(e.get("health_score", 100.0)),
                critical_level=int(e.get("critical_level", 2)),
            )
            for e in items
        ]

    # -----------------------------------------------------------------------
    # 诊断
    # -----------------------------------------------------------------------

    @app.post(
        "/api/v1/diagnose",
        response_model=DiagnoseResponse,
        tags=["diagnosis"],
    )
    async def diagnose(payload: DiagnoseRequest, request: Request, user: UserInfo = Depends(get_current_user)):
        """基于症状 + 报警的故障诊断

        返回按综合得分（症状相似度 + 报警重合度 + 模式先验置信度）排序的 Top-K 候选模式。
        """
        if not payload.symptoms and not payload.alarm_codes:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "empty_query",
                    "message": "symptoms 和 alarm_codes 至少需提供一个非空",
                },
            )

        matcher: PatternMatcher = request.app.state.matcher
        matches = matcher.match_combined(
            symptoms=payload.symptoms,
            alarm_codes=payload.alarm_codes,
            equipment_id=payload.equipment_id,
            top_k=payload.top_k,
        )

        return DiagnoseResponse(
            query={
                "symptoms": payload.symptoms,
                "alarm_codes": payload.alarm_codes,
                "equipment_id": payload.equipment_id,
                "top_k": payload.top_k,
            },
            matches=[m.to_dict() for m in matches],
            count=len(matches),
        )

    @app.post(
        "/api/v1/diagnose/trace",
        response_model=DiagnoseTraceResponse,
        tags=["diagnosis"],
    )
    async def diagnose_trace(
        payload: DiagnoseTraceRequest,
        request: Request,
        user: UserInfo = Depends(get_current_user),
    ):
        """故障溯源：从设备+症状/报警出发，返回带路径高亮的诊断结果和图谱数据"""
        if not payload.symptoms and not payload.alarm_codes:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "empty_query",
                    "message": "symptoms 和 alarm_codes 至少需提供一个非空",
                },
            )

        matcher: PatternMatcher = request.app.state.matcher
        repo: GraphRepository = request.app.state.repo

        eq = serialize_neo4j_value(repo.get_equipment(payload.equipment_id))
        if eq is None:
            raise HTTPException(
                status_code=404,
                detail={"error": "equipment_not_found", "equipment_id": payload.equipment_id},
            )

        matches = matcher.match_combined(
            symptoms=payload.symptoms,
            alarm_codes=payload.alarm_codes,
            equipment_id=payload.equipment_id,
            top_k=payload.top_k,
        )

        eq_id = eq.get("equipment_id", payload.equipment_id)
        eq_name = eq.get("name") or eq_id
        center_node = KnowledgeGraphNode(
            id=f"eq-{eq_id}",
            labels=["Equipment"],
            properties={
                "equipment_id": eq_id,
                "name": eq_name,
                **eq,
            },
        )

        nodes_dict: Dict[str, KnowledgeGraphNode] = {}
        links_dict: Dict[str, KnowledgeGraphLink] = {}
        highlight_paths: List[List[str]] = []

        nodes_dict[center_node.id] = center_node

        # 批量预加载：所有匹配模式的详细信息和所有相关报警
        matched_pattern_ids = [m.pattern_id for m in matches]
        pattern_info_map = repo.batch_get_patterns(matched_pattern_ids)
        all_alarm_codes = list({
            code for m in matches for code in m.matched_alarms
        })
        alarm_info_map = repo.batch_get_alarms(all_alarm_codes)
        solutions_map = repo.batch_get_solutions(matched_pattern_ids)
        parts_map = repo.batch_get_parts(matched_pattern_ids)

        trace_matches: List[DiagnoseTraceMatch] = []
        for idx, m in enumerate(matches):
            rank = idx + 1
            pattern_id = m.pattern_id
            pattern_node_id = f"pat-{pattern_id}"
            path_ids: List[str] = [center_node.id]

            for alarm_code in m.matched_alarms:
                alarm_node_id = f"alm-{alarm_code}"
                if alarm_node_id not in nodes_dict:
                    alarm_info = serialize_neo4j_value(alarm_info_map.get(alarm_code) or {})
                    nodes_dict[alarm_node_id] = KnowledgeGraphNode(
                        id=alarm_node_id,
                        labels=["AlarmCode"],
                        properties={
                            "code": alarm_code,
                            "name": alarm_info.get("name") or alarm_code,
                            **alarm_info,
                        },
                    )
                link_key = f"{center_node.id}-{alarm_node_id}"
                if link_key not in links_dict:
                    links_dict[link_key] = KnowledgeGraphLink(
                        source=center_node.id,
                        target=alarm_node_id,
                        type="HAS_ALARM",
                        properties={"label": "有报警"},
                    )
                path_ids.append(alarm_node_id)

                pat_link_key = f"{alarm_node_id}-{pattern_node_id}"
                if pat_link_key not in links_dict:
                    links_dict[pat_link_key] = KnowledgeGraphLink(
                        source=alarm_node_id,
                        target=pattern_node_id,
                        type="MATCHES_PATTERN",
                        properties={"label": "匹配模式"},
                    )

            if not m.matched_alarms:
                direct_link_key = f"{center_node.id}-{pattern_node_id}"
                if direct_link_key not in links_dict:
                    links_dict[direct_link_key] = KnowledgeGraphLink(
                        source=center_node.id,
                        target=pattern_node_id,
                        type="ASSOCIATED_WITH",
                        properties={"label": "关联"},
                    )

            pattern_info = serialize_neo4j_value(pattern_info_map.get(pattern_id) or {})
            nodes_dict[pattern_node_id] = KnowledgeGraphNode(
                id=pattern_node_id,
                labels=["FaultPattern"],
                properties={
                    "pattern_id": pattern_id,
                    "name": m.pattern_name,
                    "confidence": m.score,
                    "rank": rank,
                    **pattern_info,
                },
            )
            path_ids.append(pattern_node_id)

            solutions = solutions_map.get(pattern_id, [])
            sol_dicts: List[Dict[str, Any]] = []
            for s_idx, sol in enumerate(solutions):
                sol_id = f"sol-{pattern_id}-{s_idx}"
                sol_node_id = sol_id
                nodes_dict[sol_node_id] = KnowledgeGraphNode(
                    id=sol_node_id,
                    labels=["Solution"],
                    properties={
                        "solution_id": sol_id,
                        "description": sol,
                        "index": s_idx,
                    },
                )
                sol_link_key = f"{pattern_node_id}-{sol_node_id}"
                links_dict[sol_link_key] = KnowledgeGraphLink(
                    source=pattern_node_id,
                    target=sol_node_id,
                    type="SOLVED_BY",
                    properties={"label": "解决方案"},
                )
                path_ids.append(sol_node_id)
                sol_dicts.append({"id": sol_id, "description": sol})

            parts = parts_map.get(pattern_id, [])
            part_dicts: List[Dict[str, Any]] = []
            for part in serialize_neo4j_value(parts):
                part_id = part.get("part_id", "unknown")
                part_node_id = f"part-{part_id}"
                if part_node_id not in nodes_dict:
                    nodes_dict[part_node_id] = KnowledgeGraphNode(
                        id=part_node_id,
                        labels=["SparePart"],
                        properties={
                            "part_id": part_id,
                            "name": part.get("name") or part_id,
                            **part,
                        },
                    )
                part_link_key = f"{pattern_node_id}-{part_node_id}"
                if part_link_key not in links_dict:
                    links_dict[part_link_key] = KnowledgeGraphLink(
                        source=pattern_node_id,
                        target=part_node_id,
                        type="NEEDS_PART",
                        properties={"label": "需要备件"},
                    )
                part_dicts.append({
                    "part_id": part_id,
                    "name": part.get("name") or part_id,
                    "quantity": part.get("quantity", 1),
                })

            highlight_paths.append(path_ids)

            summary_parts = []
            if m.matched_symptoms:
                summary_parts.append(f"症状: {', '.join(m.matched_symptoms[:2])}")
            if m.matched_alarms:
                summary_parts.append(f"报警: {', '.join(m.matched_alarms[:2])}")
            summary = "；".join(summary_parts) or "综合特征匹配"

            root_cause = pattern_info.get("root_cause") or pattern_info.get("description") or f"{m.pattern_name}相关故障"

            trace_matches.append(DiagnoseTraceMatch(
                pattern_id=pattern_id,
                pattern_name=m.pattern_name,
                confidence=round(m.score, 4),
                rank=rank,
                summary=summary,
                path_node_ids=path_ids,
                root_cause=root_cause,
                solutions=sol_dicts,
                required_parts=part_dicts,
            ))

        return DiagnoseTraceResponse(
            query={
                "equipment_id": payload.equipment_id,
                "symptoms": payload.symptoms,
                "alarm_codes": payload.alarm_codes,
                "top_k": payload.top_k,
            },
            center_node=center_node,
            matches=trace_matches,
            graph=DiagnoseTraceGraph(
                nodes=list(nodes_dict.values()),
                links=list(links_dict.values()),
                highlight_paths=highlight_paths,
            ),
        )

    # -----------------------------------------------------------------------
    # 故障模式
    # -----------------------------------------------------------------------

    @app.get(
        "/api/v1/pattern/{pattern_id}",
        tags=["pattern"],
    )
    async def get_pattern(pattern_id: str, request: Request, user: UserInfo = Depends(get_current_user)):
        """获取故障模式详情（含解决方案 + 所需备件）"""
        repo: GraphRepository = request.app.state.repo
        pat = repo.get_fault_pattern(pattern_id)
        if pat is None:
            raise HTTPException(
                status_code=404,
                detail={
                    "error": "pattern_not_found",
                    "pattern_id": pattern_id,
                },
            )
        # 富化：解决方案 + 备件
        pat["solutions"] = repo.get_solutions_for_pattern(pattern_id)
        pat["required_parts"] = repo.get_parts_for_pattern(pattern_id)
        return pat

    @app.get(
        "/api/v1/pattern/{pattern_id}/confidence",
        tags=["pattern"],
    )
    async def get_pattern_confidence(pattern_id: str, request: Request, user: UserInfo = Depends(get_current_user)):
        """获取模式当前置信度"""
        feedback: FeedbackLoop = request.app.state.feedback
        conf = feedback.get_pattern_confidence(pattern_id)
        return {
            "pattern_id": pattern_id,
            "confidence": conf,
        }

    # -----------------------------------------------------------------------
    # 子图
    # -----------------------------------------------------------------------

    @app.get(
        "/api/v1/equipment/{equipment_id}/subgraph",
        tags=["subgraph"],
    )
    async def get_equipment_subgraph(
        equipment_id: str,
        request: Request,
        user: UserInfo = Depends(get_current_user),
        depth: int = Query(default=2, ge=1, le=4),
        max_nodes: int = Query(default=500, ge=10, le=2000),
        fmt: Literal["dict", "cytoscape", "vis", "d3"] = Query(
            default="dict",
            description="输出格式: dict / cytoscape / vis / d3",
        ),
    ):
        """设备子图（支持多种可视化格式）"""
        extractor: SubgraphExtractor = request.app.state.extractor
        result = extractor.extract_equipment_subgraph(
            equipment_id=equipment_id,
            depth=depth,
            max_nodes=max_nodes,
        )
        if not result.nodes:
            raise HTTPException(
                status_code=404,
                detail={
                    "error": "equipment_not_found",
                    "equipment_id": equipment_id,
                },
            )
        return _format_subgraph(result, fmt)

    @app.get(
        "/api/v1/equipment/{equipment_id}/impact-analysis",
        response_model=ImpactAnalysisResponse,
        tags=["subgraph"],
    )
    async def equipment_impact_analysis(
        equipment_id: str,
        request: Request,
        user: UserInfo = Depends(get_current_user),
        direction: Literal["upstream", "downstream", "both"] = Query(
            default="both",
            description="分析方向: upstream / downstream / both",
        ),
        depth: int = Query(default=2, ge=1, le=4),
    ):
        """设备影响面分析：分析设备故障对上下游的影响"""
        repo: GraphRepository = request.app.state.repo

        eq = serialize_neo4j_value(repo.get_equipment(equipment_id))
        if eq is None:
            raise HTTPException(
                status_code=404,
                detail={"error": "equipment_not_found", "equipment_id": equipment_id},
            )

        eq_name = eq.get("name") or equipment_id
        eq_id = eq.get("equipment_id", equipment_id)

        upstream: Dict[str, Any] = {
            "production_lines": [],
            "previous_equipment": [],
            "key_parts": [],
        }
        downstream: Dict[str, Any] = {
            "next_equipment": [],
            "active_workorders": 0,
            "affected_products": [],
            "estimated_impact": "",
        }

        nodes_dict: Dict[str, KnowledgeGraphNode] = {}
        links_dict: Dict[str, KnowledgeGraphLink] = {}

        center_node = KnowledgeGraphNode(
            id=f"eq-{eq_id}",
            labels=["Equipment"],
            properties={
                "equipment_id": eq_id,
                "name": eq_name,
                **eq,
            },
        )
        nodes_dict[center_node.id] = center_node

        if direction in ("upstream", "both"):
            line_code = eq.get("line_code")
            if line_code:
                line_node_id = f"line-{line_code}"
                nodes_dict[line_node_id] = KnowledgeGraphNode(
                    id=line_node_id,
                    labels=["ProductionLine"],
                    properties={
                        "line_code": line_code,
                        "name": f"产线{line_code}",
                    },
                )
                links_dict[f"{center_node.id}-{line_node_id}"] = KnowledgeGraphLink(
                    source=center_node.id,
                    target=line_node_id,
                    type="BELONGS_TO_LINE",
                    properties={"label": "属于产线"},
                )
                upstream["production_lines"].append({
                    "line_code": line_code,
                    "name": f"产线{line_code}",
                })

            parts = repo.get_parts_for_pattern("DUMMY") if False else []
            try:
                cypher = f"""
                MATCH (e:{GraphSchema.LABEL_EQUIPMENT} {{equipment_id: $eid}})
                      -[:{GraphSchema.REL_USES_PART}]->(p:{GraphSchema.LABEL_PART})
                RETURN p
                ORDER BY p.stock_quantity ASC
                LIMIT 10
                """
                records = repo.client.execute_query(cypher, {"eid": equipment_id})
                for r in records:
                    part = serialize_neo4j_value(dict(r["p"]))
                    part_id = part.get("part_id", "unknown")
                    part_node_id = f"part-{part_id}"
                    nodes_dict[part_node_id] = KnowledgeGraphNode(
                        id=part_node_id,
                        labels=["SparePart"],
                        properties=part,
                    )
                    links_dict[f"{center_node.id}-{part_node_id}"] = KnowledgeGraphLink(
                        source=center_node.id,
                        target=part_node_id,
                        type="USES_PART",
                        properties={"label": "使用备件"},
                    )
                    upstream["key_parts"].append({
                        "part_id": part_id,
                        "name": part.get("name") or part_id,
                        "stock": part.get("stock_quantity", 0),
                    })
            except Exception:
                pass

        if direction in ("downstream", "both"):
            workorders = serialize_neo4j_value(
                repo.list_workorders_by_equipment(
                    equipment_id, status="in_progress", limit=20
                )
            )
            downstream["active_workorders"] = len(workorders)

            products_set = set()
            for wo in workorders:
                wo_id = wo.get("workorder_id", "unknown")
                wo_node_id = f"wo-{wo_id}"
                nodes_dict[wo_node_id] = KnowledgeGraphNode(
                    id=wo_node_id,
                    labels=["WorkOrder"],
                    properties=wo,
                )
                links_dict[f"{center_node.id}-{wo_node_id}"] = KnowledgeGraphLink(
                    source=center_node.id,
                    target=wo_node_id,
                    type="HAS_WORKORDER",
                    properties={"label": "有工单"},
                )
                if wo.get("product"):
                    products_set.add(wo["product"])

            downstream["affected_products"] = list(products_set)

            wo_count = len(workorders)
            if wo_count > 0:
                downstream["estimated_impact"] = (
                    f"当前有 {wo_count} 个在制工单，如果停机2小时，"
                    f"将影响约 {wo_count * 10} 件产品产出"
                )
            else:
                downstream["estimated_impact"] = "当前无在制工单，停机影响较小"

        graph_nodes = list(nodes_dict.values())
        graph_links = list(links_dict.values())

        return ImpactAnalysisResponse(
            equipment_id=eq_id,
            equipment_name=eq_name,
            direction=direction,
            upstream=upstream,
            downstream=downstream,
            graph={
                "nodes": [n.model_dump() for n in graph_nodes],
                "links": [l.model_dump() for l in graph_links],
            },
        )

    @app.get(
        "/api/v1/pattern/{pattern_id}/subgraph",
        tags=["subgraph"],
    )
    async def get_pattern_subgraph(
        pattern_id: str,
        request: Request,
        user: UserInfo = Depends(get_current_user),
        depth: int = Query(default=1, ge=1, le=3),
        max_nodes: int = Query(default=300, ge=10, le=2000),
        fmt: Literal["dict", "cytoscape", "vis", "d3"] = Query(default="dict"),
    ):
        """故障模式子图"""
        extractor: SubgraphExtractor = request.app.state.extractor
        result = extractor.extract_pattern_subgraph(
            pattern_id=pattern_id,
            depth=depth,
            max_nodes=max_nodes,
        )
        if not result.nodes:
            raise HTTPException(
                status_code=404,
                detail={
                    "error": "pattern_not_found",
                    "pattern_id": pattern_id,
                },
            )
        return _format_subgraph(result, fmt)

    # -----------------------------------------------------------------------
    # 知识图谱查询
    # -----------------------------------------------------------------------

    @app.post(
        "/api/v1/knowledge-graph/query",
        response_model=KnowledgeGraphResponse,
        tags=["knowledge-graph"],
    )
    async def knowledge_graph_query(
        payload: KnowledgeGraphQueryRequest,
        request: Request,
        user: UserInfo = Depends(get_current_user),
    ):
        """执行 Cypher 只读查询并返回 nodes / links 可视化格式

        自动从返回记录中提取 Node 和 Relationship 对象，去重后返回。
        仅允许只读查询，并限制最大返回记录数。
        """
        MAX_GRAPH_RESULTS = 1000
        WRITE_KEYWORDS = ("create", "merge", "delete", "remove", "set", "drop")

        lower_query = payload.query.strip().lower()
        if any(kw in lower_query for kw in WRITE_KEYWORDS):
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_query", "message": "仅允许只读 Cypher 查询"},
            )

        query = payload.query
        if "limit" not in lower_query:
            query = f"{query.rstrip(';')} LIMIT {MAX_GRAPH_RESULTS}"

        client: Neo4jClient = request.app.state.client
        try:
            records = client.execute_query(query)
        except MfgBrainConnectionError as e:
            raise HTTPException(
                status_code=503,
                detail={"error": "neo4j_unavailable", "message": str(e)},
            ) from e

        nodes: Dict[str, KnowledgeGraphNode] = {}
        links: List[KnowledgeGraphLink] = []

        def _serial(value: Any) -> Any:
            """将 Neo4j 原生类型转为 JSON 可序列化 Python 值"""
            import datetime as _dt

            if value is None:
                return None
            if isinstance(value, (str, int, float, bool)):
                return value
            if isinstance(value, (list, tuple)):
                return [_serial(v) for v in value]
            if isinstance(value, dict):
                return {k: _serial(v) for k, v in value.items()}
            # neo4j 日期 / 时间类型
            if hasattr(value, "isoformat"):
                return value.isoformat()
            if isinstance(value, _dt.date):
                return value.isoformat()
            if isinstance(value, _dt.datetime):
                return value.isoformat()
            return str(value)

        for record in records:
            for value in record.values():
                if isinstance(value, Neo4jNode):
                    node_id = value.element_id
                    nodes[node_id] = KnowledgeGraphNode(
                        id=node_id,
                        labels=list(value.labels),
                        properties={k: _serial(v) for k, v in value.items()},
                    )
                elif isinstance(value, Neo4jRelationship):
                    links.append(
                        KnowledgeGraphLink(
                            source=value.start_node.element_id,
                            target=value.end_node.element_id,
                            type=value.type,
                            properties={k: _serial(v) for k, v in value.items()},
                        )
                    )

        return KnowledgeGraphResponse(
            nodes=list(nodes.values()),
            links=links,
        )

    # -----------------------------------------------------------------------
    # 反馈
    # -----------------------------------------------------------------------

    @app.post(
        "/api/v1/feedback",
        response_model=FeedbackResponse,
        tags=["feedback"],
    )
    async def submit_feedback(payload: FeedbackRequest, request: Request, user: UserInfo = Depends(get_current_user)):
        """提交对诊断结果的反馈，触发置信度调整"""
        feedback: FeedbackLoop = request.app.state.feedback
        signal = FeedbackSignal(
            pattern_id=payload.pattern_id,
            accepted=payload.accepted,
            actual_pattern_id=payload.actual_pattern_id,
            note=payload.note,
            operator=payload.operator,
        )
        try:
            result = feedback.apply_feedback(signal)
        except ValueError as e:
            raise HTTPException(status_code=400, detail={"error": "invalid_feedback", "message": str(e)})

        return FeedbackResponse(
            changes=result.changes,
            total=result.total if hasattr(result, "total") else len(result.changes),
            pattern_id=payload.pattern_id,
            accepted=payload.accepted,
        )

    @app.post(
        "/api/v1/admin/decay-stale",
        tags=["feedback"],
    )
    async def decay_stale(
        request: Request,
        days_threshold: int = Query(default=90, ge=1, le=3650),
        decay_rate: float = Query(default=0.05, ge=0.0, le=0.5),
    ):
        """管理员操作：对长期未被命中的模式按比例衰减置信度

        返回被衰减的模式数量。
        """
        feedback: FeedbackLoop = request.app.state.feedback
        count = feedback.decay_stale_patterns(
            days_threshold=days_threshold,
            decay_rate=decay_rate,
        )
        return {
            "decayed_count": count,
            "days_threshold": days_threshold,
            "decay_rate": decay_rate,
        }


def _format_subgraph(result: Any, fmt: str) -> Dict[str, Any]:
    """根据 fmt 参数返回对应格式的子图"""
    if fmt == "cytoscape":
        return {"format": "cytoscape", "elements": result.to_cytoscape().get("elements", [])}
    if fmt == "vis":
        return {"format": "vis", "data": result.to_vis()}
    if fmt == "d3":
        return {"format": "d3", "graph": result.to_d3()}
    # 默认通用 dict
    return {"format": "dict", **result.to_dict()}


# ---------------------------------------------------------------------------
# 模块级 app 实例（供 uvicorn 加载）
# ---------------------------------------------------------------------------

app = create_app()


# ---------------------------------------------------------------------------
# CLI 入口：python -m mfgbrain.api
# ---------------------------------------------------------------------------

def main() -> None:
    """模块直接启动入口"""
    import uvicorn

    cfg = get_default_config()
    logger.info("Starting MfgBrain", host=cfg.api_host, port=cfg.api_port)
    uvicorn.run(
        app,
        host=cfg.api_host,
        port=cfg.api_port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
