"""query_fault_patterns - 故障模式查询与诊断工具

直连 Neo4j 查询故障模式和诊断匹配。
从 mfgbrain/pattern_matcher.py 迁移核心逻辑。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from .base import BaseTool, ToolContext, success_response, error_response

logger = logging.getLogger(__name__)


def _normalize(text: str) -> str:
    return "".join(text.split()).lower()


def _jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 0.0
    inter = a & b
    union = a | b
    return len(inter) / len(union) if union else 0.0


def _symptom_similarity(query: List[str], pattern_symptoms: List[str]) -> tuple:
    if not query or not pattern_symptoms:
        return 0.0, []
    q_norm = {_normalize(s) for s in query if s}
    p_norm = {_normalize(s) for s in pattern_symptoms if s}
    if not q_norm or not p_norm:
        return 0.0, []
    jaccard = _jaccard(q_norm, p_norm)
    substring_hits = sum(1 for q in q_norm for p in p_norm if q in p or p in q)
    similarity = min(1.0, jaccard + min(0.5, substring_hits * 0.2))
    matched = [s for s in pattern_symptoms if _normalize(s) in q_norm
               or any(_normalize(s) in _normalize(q) or _normalize(q) in _normalize(s) for q in query)]
    return similarity, matched


class QueryFaultPatternsTool(BaseTool):
    TOOL_NAME = "query_fault_patterns"
    CACHE_TTL_ATTR = "cache_ttl_fault_pattern"

    async def _execute(
        self,
        pattern_id: Optional[str] = None,
        symptoms: Optional[List[str]] = None,
        alarm_codes: Optional[List[str]] = None,
        equipment_id: Optional[str] = None,
        top_k: int = 5,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        db = self.ctx.neo4j

        try:
            if pattern_id:
                # 单模式查询
                detail = db.query_one(
                    "MATCH (n:FaultPattern {pattern_id: $pid}) RETURN n",
                    {"pid": pattern_id},
                )
                if not detail:
                    return error_response(f"故障模式 {pattern_id} 不存在", self.TOOL_NAME)
                pattern = detail.get("n", detail)
                confidence = float(pattern.get("confidence", 0.5))
                return success_response({
                    "pattern": pattern,
                    "confidence": confidence,
                }, self.TOOL_NAME)

            if symptoms or alarm_codes:
                # 诊断匹配
                candidates = {}

                # 1) 症状召回（UNWIND 批量查询，避免 N+1）
                if symptoms:
                    rows = db.query(
                        """UNWIND $symptoms AS symptom
                        MATCH (n:FaultPattern)
                        WHERE any(sym IN coalesce(n.symptoms, []) WHERE toLower(sym) CONTAINS toLower(symptom))
                        RETURN DISTINCT n
                        LIMIT $limit""",
                        {"symptoms": symptoms, "limit": top_k * 2},
                    )
                    for r in rows:
                        p = r.get("n", r)
                        pid = p.get("pattern_id")
                        if pid:
                            candidates[pid] = p

                # 2) 报警码召回
                if alarm_codes:
                    rows = db.query(
                        """MATCH (e:Equipment)-[:HAS_ALARM]->(a:AlarmCode)
                              <-[:MATCHES_PATTERN]-(p:FaultPattern)
                        WHERE a.code IN $codes
                        WITH p, count(DISTINCT a) AS matched
                        RETURN p, matched
                        ORDER BY matched DESC, p.confidence DESC
                        LIMIT $limit""",
                        {"codes": alarm_codes, "limit": top_k * 2},
                    )
                    for r in rows:
                        p = r.get("p", r)
                        pid = p.get("pattern_id")
                        if pid:
                            candidates[pid] = p

                # 3) 评分排序
                results = []
                for pid, p in candidates.items():
                    sym_sim, matched_syms = _symptom_similarity(
                        symptoms or [], list(p.get("symptoms") or [])
                    )
                    pattern_conf = float(p.get("confidence") or 0.5)
                    score = 0.4 * sym_sim + 0.4 * (len(matched_syms) / max(len(symptoms or []), 1)) + 0.2 * pattern_conf
                    results.append({
                        "pattern_id": pid,
                        "pattern_name": p.get("name", ""),
                        "score": round(score, 4),
                        "symptom_similarity": round(sym_sim, 4),
                        "pattern_confidence": round(pattern_conf, 4),
                        "matched_symptoms": matched_syms,
                        "solutions": p.get("solutions", []),
                    })

                results.sort(key=lambda x: x["score"], reverse=True)
                results = results[:top_k]

                return success_response({
                    "diagnosis": results,
                    "query": {"symptoms": symptoms or [], "alarm_codes": alarm_codes or [], "equipment_id": equipment_id},
                }, self.TOOL_NAME)

            # 3) 无参数：返回全部故障模式列表（防止 Agent 因工具报错而编造 ID）
            if equipment_id:
                # 设备分支：直接取该设备关联的故障模式，并沿 MATCHES_PATTERN 关系
                # 补出每个模式关联的报警码（related_alarm_codes）。
                # 这能在数据层暴露「模式↔报警码」对应关系：Agent 据此可判断某模式
                # 是否真与用户症状相关（如流量过低应匹配 FLOW_LOW_01，而非被 TEMP_HIGH_01
                # 牵着选温度型模式），避免 fault_diagnosis_flow_rate_low_006 的硬关联幻觉。
                rows = db.query(
                    """MATCH (e:Equipment {equipment_id: $eid})-[:HAS_FAULT_PATTERN]->(fp:FaultPattern)
                       OPTIONAL MATCH (fp)-[:MATCHES_PATTERN]->(a:AlarmCode)
                       RETURN fp AS node, collect(DISTINCT a.code) AS related_alarm_codes""",
                    {"eid": equipment_id},
                )
                patterns = []
                for r in rows:
                    p = r.get("node", r)
                    patterns.append({
                        "pattern_id": p.get("pattern_id", ""),
                        "pattern_name": p.get("name", ""),
                        "symptoms": p.get("symptoms", []),
                        "solutions": p.get("solutions", []),
                        "confidence": float(p.get("confidence", 0.5)),
                        "related_alarm_codes": r.get("related_alarm_codes", []),
                    })
                queried_by_equipment = bool(patterns)
                if not patterns:
                    # 该设备无关联模式时回退到全量（与旧逻辑一致）
                    rows = db.query(
                        "MATCH (n:FaultPattern) RETURN n ORDER BY n.pattern_id LIMIT 100",
                        {},
                    )
                    patterns = [{
                        "pattern_id": r.get("n", r).get("pattern_id", ""),
                        "pattern_name": r.get("n", r).get("name", ""),
                        "symptoms": r.get("n", r).get("symptoms", []),
                        "solutions": r.get("n", r).get("solutions", []),
                        "confidence": float(r.get("n", r).get("confidence", 0.5)),
                        "related_alarm_codes": [],
                    } for r in rows]
                    queried_by_equipment = False
                # 确定性防"编造截断"：本分支结果未被任何预算截断（仅受设备关联数限制），
                # 显式置 truncated=False、returned=total，使 Agent 任何"后续模式因截断未展示"
                # 的声明都被该字段直接证伪（fault_diagnosis_flow_rate_low_006）。
                # pattern_ids 为扁平编号列表：把答案浮到顶层，Agent 无需钻 patterns[].pattern_id
                # 即可直接读到全部编号，根治"数据含 FP-xxxx 却声称未包含编号"的漏读幻觉。
                return success_response({
                    "total": len(patterns),
                    "returned": len(patterns),
                    "truncated": False,
                    "pattern_ids": [p["pattern_id"] for p in patterns if p.get("pattern_id")],
                    "patterns": patterns,
                    "queried_by_equipment": queried_by_equipment,
                }, self.TOOL_NAME)
            else:
                rows = db.query(
                    "MATCH (n:FaultPattern) RETURN n ORDER BY n.pattern_id LIMIT 100",
                    {},
                )
                patterns = []
                for r in rows:
                    p = r.get("n", r)
                    patterns.append({
                        "pattern_id": p.get("pattern_id", ""),
                        "pattern_name": p.get("name", ""),
                        "symptoms": p.get("symptoms", []),
                        "solutions": p.get("solutions", []),
                        "confidence": float(p.get("confidence", 0.5)),
                        "related_alarm_codes": [],
                    })
                return success_response({
                    "total": len(patterns),
                    "returned": len(patterns),
                    "truncated": len(patterns) >= 100,
                    "pattern_ids": [p["pattern_id"] for p in patterns if p.get("pattern_id")],
                    "patterns": patterns,
                    "queried_by_equipment": False,
                }, self.TOOL_NAME)
        except Exception as exc:
            self.logger.error("query_fault_patterns failed: %s", exc)
            return error_response(
                f"故障模式查询失败: {exc}", self.TOOL_NAME,
                hint="请检查 Neo4j 服务是否正常运行",
            )
