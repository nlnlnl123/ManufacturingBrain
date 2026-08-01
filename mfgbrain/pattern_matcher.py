"""MfgBrain 故障模式匹配

基于以下信号综合计算候选故障模式：
- **症状相似度**: 用户描述的症状 vs FaultPattern.symptoms (jieba 分词集合 Jaccard + 子串加权)
- **报警匹配度**: 触发报警 vs 设备的 HAS_ALARM/MATCHES_PATTERN 链路
- **模式自身置信度**: FaultPattern.confidence

排序公式（综合得分）::
    score = w_symptom * symptom_sim
          + w_alarm   * alarm_overlap
          + w_prior   * pattern_confidence

权重默认各 1/3，可通过配置调整。

只读模块，不修改图谱状态。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .config import MfgBrainConfig, get_default_config
from .repository import GraphRepository
from .schema import GraphSchema

logger = logging.getLogger(__name__)

try:
    import jieba
    _JIEBA_AVAILABLE = True
except ImportError:
    jieba = None  # type: ignore[assignment]
    _JIEBA_AVAILABLE = False


# ---------------------------------------------------------------------------
# 数据类
# ---------------------------------------------------------------------------

@dataclass
class PatternMatch:
    """单个故障模式匹配结果"""
    pattern_id: str
    pattern_name: str
    score: float  # 综合得分 (0..1)
    symptom_similarity: float = 0.0
    alarm_overlap: float = 0.0
    pattern_confidence: float = 0.5
    matched_symptoms: List[str] = field(default_factory=list)
    matched_alarms: List[str] = field(default_factory=list)
    solutions: List[str] = field(default_factory=list)
    required_parts: List[Dict[str, Any]] = field(default_factory=list)
    estimated_repair_time_minutes: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "pattern_id": self.pattern_id,
            "pattern_name": self.pattern_name,
            "score": round(self.score, 4),
            "symptom_similarity": round(self.symptom_similarity, 4),
            "alarm_overlap": round(self.alarm_overlap, 4),
            "pattern_confidence": round(self.pattern_confidence, 4),
            "matched_symptoms": self.matched_symptoms,
            "matched_alarms": self.matched_alarms,
            "solutions": self.solutions,
            "required_parts": self.required_parts,
            "estimated_repair_time_minutes": self.estimated_repair_time_minutes,
        }


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def _tokenize(text: str) -> set[str]:
    """中文分词：jieba 分词 + 单字回退，返回去重词集合

    策略：先用 jieba 精确模式分词；如果分词结果只有 1 个词（即整句被当作一个词），
    则退化为逐字切分，确保短词也能被匹配到。
    """
    text = text.strip()
    if not text:
        return set()

    if _JIEBA_AVAILABLE and jieba is not None:
        words = [w for w in jieba.cut(text) if w.strip()]
        # 单字回退：如果 jieba 把整句当作一个词，按字切分
        if len(words) <= 1 and len(text) > 1:
            words = list(text)
    else:
        words = list(text)

    return {w.lower() for w in words if w.strip()}


def _symptom_similarity(
    query: List[str],
    pattern_symptoms: List[str],
) -> tuple[float, List[str]]:
    """症状相似度：分词集合 Jaccard + 子串加权

    算法:
    1. 对每个查询症状和图谱症状分别 jieba 分词，得到词集合
    2. 计算 Jaccard 相似度 = |交集| / |并集|
    3. 子串匹配加权：如果查询词是图谱词的子串或反之，额外加分
    4. 综合 = min(1.0, Jaccard + 子串加权)

    相比 Levenshtein 的改进:
    - 语序无关："温度过高" 和 "过高温度" 分词后集合相同，Jaccard = 1.0
    - 近义词部分命中："温度偏高" 和 "温度过高" 共享 "温度" 词元，Jaccard > 0
    - 无 C 扩展依赖，纯 Python + jieba

    返回 (similarity, matched_symptoms)
    """
    if not query or not pattern_symptoms:
        return 0.0, []

    scores: list[float] = []
    matched: list[str] = []

    for q in query:
        q_tokens = _tokenize(q)
        if not q_tokens:
            continue

        best_score = 0.0
        best_match = ""

        for p in pattern_symptoms:
            p_tokens = _tokenize(p)
            if not p_tokens:
                continue

            # 1) Jaccard 相似度
            inter = q_tokens & p_tokens
            union = q_tokens | p_tokens
            jaccard = len(inter) / len(union) if union else 0.0

            # 2) 子串匹配加权（中文短句常用）
            substring_bonus = 0.0
            q_str = "".join(q_tokens)
            p_str = "".join(p_tokens)
            # 查询词是图谱词的子串，或反之
            if q_str and p_str:
                if q_str in p_str or p_str in q_str:
                    substring_bonus = 0.25
                # 逐词子串检查
                else:
                    hits = sum(1 for qt in q_tokens if any(qt in pt or pt in qt for pt in p_tokens))
                    substring_bonus = min(0.3, hits * 0.1)

            score = min(1.0, jaccard + substring_bonus)

            if score > best_score:
                best_score = score
                best_match = p

        scores.append(best_score)
        if best_match and best_score > 0.3:  # 分词匹配阈值比 Levenshtein 稍低
            matched.append(best_match)

    raw = sum(scores) / len(scores) if scores else 0.0
    similarity = max(0.0, min(1.0, raw))  # 显式钳制到 [0,1]，保证与 alarm_overlap 同量纲
    return similarity, matched


def _alarm_overlap(
    triggered: List[str],
    pattern_alarms: List[str],
) -> tuple[float, List[str]]:
    """报警重叠度：触发的报警中能在设备 HAS_ALARM 链路上找到的比例

    pattern_alarms 来源: 该设备已绑定的 AlarmCode.code 列表
    返回 (overlap_ratio, matched_codes)
    """
    if not triggered or not pattern_alarms:
        return 0.0, []
    s_trigger = {str(c) for c in triggered}
    s_pattern = {str(c) for c in pattern_alarms}
    matched = s_trigger & s_pattern
    raw = len(matched) / len(s_trigger) if s_trigger else 0.0
    return max(0.0, min(1.0, raw)), sorted(matched)  # 钳制到 [0,1]，与 symptom 同量纲


# ---------------------------------------------------------------------------
# PatternMatcher
# ---------------------------------------------------------------------------

class PatternMatcher:
    """故障模式匹配器

    用法::

        matcher = PatternMatcher(repo)
        results = matcher.match_combined(
            symptoms=["温度过高", "异响"],
            alarm_codes=["TEMP_HIGH_01"],
            equipment_id="A-03-001",
        )
        for r in results:
            print(r.pattern_id, r.score, r.matched_symptoms)
    """

    def __init__(
        self,
        repo: GraphRepository,
        config: Optional[MfgBrainConfig] = None,
    ):
        self.repo = repo
        self.config = config or get_default_config()

    # -----------------------------------------------------------------------
    # 公共 API
    # -----------------------------------------------------------------------

    def match_by_symptoms(
        self,
        symptoms: List[str],
        equipment_id: Optional[str] = None,
        top_k: Optional[int] = None,
    ) -> List[PatternMatch]:
        """仅基于症状匹配"""
        top_k = top_k or self.config.default_match_top_k
        if not symptoms:
            return []

        # 通过 GraphRepository 获取候选（先用首症状召回，再扩展）
        candidates: Dict[str, Dict[str, Any]] = {}
        for s in symptoms:
            rows = self.repo.find_patterns_by_symptom(s, top_k=top_k * 2)
            for r in rows:
                pid = r.get("pattern_id")
                if pid:
                    candidates[pid] = r

        # 如果有 equipment_id 限定，再叠加该设备相关的模式
        if equipment_id:
            chain = self.repo.get_equipment_alarm_chain(equipment_id)
            for row in chain:
                pid = row.get("pattern_id")
                if pid and pid not in candidates:
                    p = self.repo.get_fault_pattern(pid)
                    if p:
                        candidates[pid] = p

        return self._rank(
            candidates=candidates,
            symptoms=symptoms,
            alarm_codes=[],
            equipment_id=equipment_id,
            top_k=top_k,
            weight_symptom=0.6,
            weight_alarm=0.0,
            weight_prior=0.4,
        )

    def match_by_alarms(
        self,
        alarm_codes: List[str],
        equipment_id: Optional[str] = None,
        top_k: Optional[int] = None,
    ) -> List[PatternMatch]:
        """仅基于报警码匹配"""
        top_k = top_k or self.config.default_match_top_k
        if not alarm_codes:
            return []

        rows = self.repo.find_patterns_by_alarms(alarm_codes, top_k=top_k * 2)
        candidates = {r.get("pattern_id"): r for r in rows if r.get("pattern_id")}

        # 叠加 equipment_id 限制
        if equipment_id:
            chain = self.repo.get_equipment_alarm_chain(equipment_id)
            for row in chain:
                pid = row.get("pattern_id")
                if pid and pid not in candidates:
                    p = self.repo.get_fault_pattern(pid)
                    if p:
                        candidates[pid] = p

        return self._rank(
            candidates=candidates,
            symptoms=[],
            alarm_codes=alarm_codes,
            equipment_id=equipment_id,
            top_k=top_k,
            weight_symptom=0.0,
            weight_alarm=0.7,
            weight_prior=0.3,
        )

    def match_combined(
        self,
        symptoms: List[str] = None,
        alarm_codes: List[str] = None,
        equipment_id: Optional[str] = None,
        top_k: Optional[int] = None,
    ) -> List[PatternMatch]:
        """综合匹配：症状 + 报警 + 设备上下文"""
        symptoms = symptoms or []
        alarm_codes = alarm_codes or []
        top_k = top_k or self.config.default_match_top_k
        if not symptoms and not alarm_codes:
            return []

        # 1) 通过症状召回
        candidates: Dict[str, Dict[str, Any]] = {}
        for s in symptoms:
            for r in self.repo.find_patterns_by_symptom(s, top_k=top_k * 2):
                pid = r.get("pattern_id")
                if pid:
                    candidates[pid] = r

        # 2) 通过报警召回
        if alarm_codes:
            for r in self.repo.find_patterns_by_alarms(alarm_codes, top_k=top_k * 2):
                pid = r.get("pattern_id")
                if pid:
                    candidates[pid] = r

        # 3) 通过设备上下文召回
        if equipment_id:
            for row in self.repo.get_equipment_alarm_chain(equipment_id):
                pid = row.get("pattern_id")
                if pid and pid not in candidates:
                    p = self.repo.get_fault_pattern(pid)
                    if p:
                        candidates[pid] = p

        if not candidates:
            return []

        return self._rank(
            candidates=candidates,
            symptoms=symptoms,
            alarm_codes=alarm_codes,
            equipment_id=equipment_id,
            top_k=top_k,
            weight_symptom=0.4,
            weight_alarm=0.4,
            weight_prior=0.2,
        )

    # -----------------------------------------------------------------------
    # 内部：排序 + 富化
    # -----------------------------------------------------------------------

    def _rank(
        self,
        candidates: Dict[str, Dict[str, Any]],
        symptoms: List[str],
        alarm_codes: List[str],
        equipment_id: Optional[str],
        top_k: int,
        weight_symptom: float,
        weight_alarm: float,
        weight_prior: float,
    ) -> List[PatternMatch]:
        # 归一化权重
        w_sum = weight_symptom + weight_alarm + weight_prior
        if w_sum <= 0:
            w_sum = 1.0
        w_sym = weight_symptom / w_sum
        w_alm = weight_alarm / w_sum
        w_prior = weight_prior / w_sum

        # 设备的报警集合（用于 alarm_overlap 计算）
        eq_alarms: List[str] = []
        if equipment_id:
            for a in self.repo.list_alarms_by_equipment(equipment_id):
                if a.get("code"):
                    eq_alarms.append(a["code"])

        # 批量富化：一次性读取所有候选模式的备件和解决方案
        candidate_ids = [pid for pid in candidates if pid]
        solutions_map = self.repo.batch_get_solutions(candidate_ids)
        parts_map = self.repo.batch_get_parts(candidate_ids)

        results: List[PatternMatch] = []
        for pid, p in candidates.items():
            if not pid:
                continue
            sym_sim, matched_syms = _symptom_similarity(
                symptoms, list(p.get("symptoms") or [])
            )
            alm_ov, matched_alms = _alarm_overlap(
                alarm_codes or eq_alarms, eq_alarms
            )
            pattern_conf = float(p.get("confidence") or 0.5)

            score = w_sym * sym_sim + w_alm * alm_ov + w_prior * pattern_conf

            # 富化：从批量结果中读取
            parts = parts_map.get(pid, [])
            solutions = solutions_map.get(pid, [])
            est_time = p.get("estimated_repair_time_minutes")

            results.append(PatternMatch(
                pattern_id=pid,
                pattern_name=p.get("name", ""),
                score=score,
                symptom_similarity=sym_sim,
                alarm_overlap=alm_ov,
                pattern_confidence=pattern_conf,
                matched_symptoms=matched_syms,
                matched_alarms=matched_alms,
                solutions=solutions,
                required_parts=[
                    {"part_id": pt.get("part_id"),
                     "name": pt.get("name"),
                     "stock_quantity": pt.get("stock_quantity", 0)}
                    for pt in parts
                ],
                estimated_repair_time_minutes=est_time,
            ))

        # 按 score 降序，截断 top_k
        results.sort(key=lambda x: x.score, reverse=True)
        results = results[:top_k]

        logger.info(
            "PatternMatcher matched %d candidates -> top %d (symptoms=%d, alarms=%d, eq=%s)",
            len(candidates), len(results), len(symptoms), len(alarm_codes), equipment_id,
        )
        return results


__all__ = ["PatternMatcher", "PatternMatch"]
