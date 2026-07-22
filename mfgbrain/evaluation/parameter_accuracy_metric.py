"""Parameter Accuracy — D 方案

评分规则：
- 工具未调用 → 覆盖率问题，交给 Tool Selection，PA 不计入分母
- 工具已调用但缺少参数 → mismatch，该项 0 分
- 参数值精确匹配 → 1.0
- 参数值别名匹配 → 0.9
- 参数值类型等价（"85.3" vs 85.3） → 0.9
- 数组参数顺序无关比较 → 1.0
- 使用默认值（参数缺失但工具有默认值） → 1.0（不扣分）
- 未知参数（不在工具 schema 中） → 每个 -0.1，最多扣 0.3
- 多余参数（有 schema 但值等于默认值） → 不扣分
"""

from __future__ import annotations

from typing import Any, ClassVar, Dict, List, Tuple

from deepeval.test_case import LLMTestCase

from .base_metric import BaseMfgMetric
from .utils_metric import get_test_case_metadata, get_tools_called
from .tool_selection_metric import NON_DOMAIN_TOOLS


# ── 工具合理默认参数白名单 ──────────────────────────────────────────
# Agent 调用工具时可以自行填这些参数（工具 schema 中有定义），不视为 unknown。
# 数据集的 expected_tools 只标注核心业务参数，这些"控制参数"由 Agent 按需补全。
_DEFAULT_PARAM_WHITELIST = frozenset({
    "alarm_limit",        # get_equipment_overview: 返回告警条数
    "limit",              # 通用分页/返回条数限制
    "include_summary",    # query_workorders: 是否包含聚合统计
    "depth",              # get_equipment_health: 子图遍历深度
    "sensor_types",       # get_equipment_health: 传感器类型过滤
    "hours",              # get_equipment_quality: 回溯小时数
})

# ── 自由文本参数：跳过严格匹配 ──────────────────────────────────────
# description 等字段是 Agent 生成的自然语言文本，golden 中的期望值往往是泛化
# 占位文案（如"状态异常，需维修"），Agent 会基于实际故障生成更具体描述
# （如"主轴温度异常维修"），二者语义等价但字符串不同。PA 仅做精确/别名/数值
# 匹配，无法判定自由文本语义等价，会误判为 mismatch 假阴性。故将这些字段
# 完全排除出 PA 严格匹配（不计入分母、不扣分），只校验 equipment_id/work_type/
# priority 等结构化参数。
_FREETEXT_PARAM_SKIP = frozenset({
    "description",       # create_workorder: 自然语言工单描述
})

# ── 别名表：参数值的等价映射 ──────────────────────────────────────────
ALIAS_TABLE: Dict[str, List[str]] = {
    "temperature": ["temperature", "temp", "温度", "thermal"],
    "pressure": ["pressure", "press", "压力"],
    "vibration": ["vibration", "vib", "振动", "acceleration"],
    "rpm": ["rpm", "speed", "转速", "rotation"],
    "current": ["current", "电流", "ammeter"],
    "flow": ["flow", "流量", "flow_rate"],
    "level": ["level", "液位", "level_transmitter"],
    "clamping_force": ["clamping_force", "合模力", "clamp_force", "clamping"],
    "spindle_load": ["spindle_load", "主轴负载", "load"],
    "high": ["high", "urgent", "高", "紧急"],  # priority 近义
    "medium": ["medium", "normal", "中", "普通"],
    "low": ["low", "低"],
}

_ALIAS_LOOKUP: Dict[str, str] = {}
for canonical, aliases in ALIAS_TABLE.items():
    for alias in aliases:
        _ALIAS_LOOKUP[alias.lower()] = canonical


def _normalize_tool_name(name: str) -> str:
    """归一化工具名：去除 mcp_manufacturing_ 前缀"""
    return name.replace("mcp_manufacturing_", "")


def _arrays_equal(a: Any, b: Any) -> bool:
    """数组顺序无关比较"""
    try:
        return set(map(str, a)) == set(map(str, b))
    except Exception:
        return False


def _score_value(expected: Any, actual: Any) -> Tuple[float, str]:
    """对单个参数值打分，返回 (score, reason_tag)"""
    e_str = str(expected).strip()
    a_str = str(actual).strip()

    # 精确匹配（忽略大小写）
    if e_str.lower() == a_str.lower():
        return 1.0, "exact"

    # 数组顺序无关比较
    if isinstance(expected, list) and isinstance(actual, list):
        if _arrays_equal(expected, actual):
            return 1.0, "array_order_independent"
        # 数组超集匹配：Agent 传了期望的全部 + 额外合理值
        # 典型场景：sensor_types 期望 ["spindle_load"]，Agent 传了 ["spindle_load", "vibration", "temperature"]
        # 诊断时多传相关传感器是合理行为，按覆盖率给分
        try:
            e_set = set(map(str.lower, expected))
            a_set = set(map(str.lower, actual))
            if e_set.issubset(a_set):
                coverage = len(e_set) / len(a_set)
                return max(0.5, coverage), "array_superset"
        except Exception:
            pass

    # 数值类型等价
    try:
        if abs(float(e_str) - float(a_str)) < 1e-6:
            return 0.9, "numeric"
    except (ValueError, TypeError):
        pass

    # 别名匹配
    e_canonical = _ALIAS_LOOKUP.get(e_str.lower())
    a_canonical = _ALIAS_LOOKUP.get(a_str.lower())
    if e_canonical and a_canonical and e_canonical == a_canonical:
        return 0.9, "alias"

    return 0.0, "mismatch"


# 学术来源：DeepEval Argument Correctness + parameter name F1 (TaskBench, Shen et al. 2024)
class ParameterAccuracyMetric(BaseMfgMetric):
    """Parameter Accuracy — D 方案"""

    APPLICABLE_SCENARIOS: ClassVar[set] = set()

    def __init__(self, threshold: float = 0.7, **kwargs):
        kwargs.setdefault('model', None)
        super().__init__(threshold=threshold, **kwargs)

    @property
    def __name__(self):
        return "Parameter Accuracy"

    def _evaluate(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        meta = get_test_case_metadata(test_case)
        expected_chain = meta.get("expected_tool_chain", [])

        # 从 Golden 的 expected_tools 兜底构建
        if not expected_chain and test_case.expected_tools:
            expected_chain = [
                {"tool": tc.name, "params": tc.input_parameters or {}}
                for tc in test_case.expected_tools
            ]

        if not expected_chain:
            self.score = -1.0
            self.reason = "No expected_tool_chain in metadata"
            self.success = True
            return -1.0

        raw_tools = get_tools_called(test_case)

        # 实际工具调用列表（过滤 Hermes 内置和禁止工具，不再展开 parallel_query）
        actual_tools: List[Tuple[str, Dict[str, Any]]] = []
        for tc in raw_tools:
            norm = _normalize_tool_name(tc.name)
            if norm not in NON_DOMAIN_TOOLS:
                actual_tools.append((tc.name, tc.input_parameters or {}))

        total_score = 0.0          # 所有参数项得分累加
        total_params = 0           # 期望参数项总数（仅已调用工具）
        exact_matches = 0
        alias_or_numeric = 0
        mismatches = 0
        unknown_params = 0
        matched_tools = 0
        unmatched_tools = 0
        mismatch_details: List[str] = []
        used_indices: set = set()

        for expected_step in expected_chain:
            expected_tool = expected_step["tool"]
            expected_params = expected_step.get("params", {})
            optional_params = set(expected_step.get("optional_params", []))
            expected_tool_norm = _normalize_tool_name(expected_tool)

            # 找第一个未被消耗且工具名匹配的 actual 调用
            matching_idx = -1
            actual_params: Dict[str, Any] = {}
            for i, (aname, aparams) in enumerate(actual_tools):
                if i in used_indices:
                    continue
                if _normalize_tool_name(aname) == expected_tool_norm:
                    matching_idx = i
                    actual_params = aparams
                    break

            if matching_idx < 0:
                unmatched_tools += 1
                continue

            used_indices.add(matching_idx)
            matched_tools += 1

            # 未知参数惩罚（不在期望参数中的实际参数）
            # 但跳过"工具合理默认参数"白名单：Agent 可以自行填这些值
            for actual_key in actual_params:
                if actual_key not in expected_params and actual_key not in _DEFAULT_PARAM_WHITELIST:
                    unknown_params += 1

            # 评估每个期望参数
            for key, expected_val in expected_params.items():
                # 自由文本字段：跳过严格匹配（不计入分母、不扣分）
                if key in _FREETEXT_PARAM_SKIP:
                    continue

                if key not in actual_params:
                    # optional 参数缺失不扣分
                    if key in optional_params:
                        continue
                    # 有合理默认值的参数缺失不扣分（如 hours=24 不传等价于传 24）
                    if key in _DEFAULT_PARAM_WHITELIST:
                        continue
                    total_params += 1
                    mismatches += 1
                    mismatch_details.append(f"{expected_tool}.{key}: expected={expected_val}, actual=<missing>")
                    continue

                total_params += 1
                actual_val = actual_params[key]
                score, tag = _score_value(expected_val, actual_val)
                total_score += score

                if tag in ("exact", "array_order_independent", "array_superset"):
                    exact_matches += 1
                elif tag in ("alias", "numeric"):
                    alias_or_numeric += 1
                else:
                    mismatches += 1
                    mismatch_details.append(f"{expected_tool}.{key}: expected={expected_val}, actual={actual_val}")

        if total_params == 0:
            self.score = -1.0
            self.reason = "No expected tools were called; parameter accuracy N/A (see Tool Selection)"
            self.score_breakdown = {}
            self.success = True
            return -1.0

        # 未知参数惩罚：每个 -0.1，最多 -0.3
        unknown_penalty = min(0.3, 0.1 * unknown_params)
        final_score = max(0.0, total_score / total_params - unknown_penalty)

        self.score = final_score
        reason = (
            f"Params: {total_score:.2f}/{total_params} "
            f"(exact={exact_matches}, alias/numeric={alias_or_numeric}, mismatch={mismatches}), "
            f"unknown_params={unknown_params}(扣{unknown_penalty:.1f}), "
            f"Tools matched: {matched_tools}/{len(expected_chain)}"
        )
        if unmatched_tools > 0:
            reason += f"; {unmatched_tools} 期望工具未调用(覆盖率→Tool Selection)"
        if mismatch_details and mismatches > 0:
            detail_str = "; ".join(mismatch_details[:3])
            reason += f" | 明细: {detail_str}"
        self.reason = reason
        self.score_breakdown = {
            "correct_score": total_score,
            "exact_matches": exact_matches,
            "alias_or_numeric": alias_or_numeric,
            "mismatches": mismatches,
            "total_params": total_params,
            "unknown_params": unknown_params,
            "unknown_penalty": unknown_penalty,
            "unmatched_tools": unmatched_tools,
        }
        if mismatch_details:
            self.score_breakdown["mismatch_details"] = mismatch_details[:5]
        self.success = final_score >= self.threshold if final_score >= 0 else True
        return final_score
