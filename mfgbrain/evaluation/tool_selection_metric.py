"""Tool Precision/Recall/F1 — rule-based 替代 ToolCorrectness + MCPUse (LLM)

新设计下不再展开 parallel_query（该工具已废弃），直接按归一化工具名做集合匹配。
"""

from __future__ import annotations

from typing import ClassVar, Set

from .base_metric import BaseMfgMetric
from .utils_metric import get_tools_called, get_test_case_metadata


# 评测约束明确禁止的工具：文件系统 / 代码执行类。
FORBIDDEN_TOOLS = {
    "terminal", "read_file", "search_files",
    "bash", "python", "run_code", "shell", "write_file", "edit_file",
}

# Hermes 内置工具：Agent 调用这些查看技能定义或澄清意图，
# 不应计入工具选择精度/召回，也不应计入工具数上限。
_HERMES_BUILTIN_TOOLS = {
    "skill_view", "skill_list", "skill_search",
    "memory_view", "memory_search",
}

# 解析胶水工具：execute_code 是 Agent 用来解析大结果文件的"胶水"，
# 不应计入工具选择精度/召回，也不应计入工具数上限。
NON_DOMAIN_TOOLS = FORBIDDEN_TOOLS | {"execute_code"} | _HERMES_BUILTIN_TOOLS


def _normalize_tool_name(name: str) -> str:
    """归一化工具名：去除 mcp_manufacturing_ 前缀"""
    return name.replace("mcp_manufacturing_", "")


def _domain_tools_called(tools_called) -> Set[str]:
    """领域工具集合，用于 precision/recall 集合匹配"""
    result: Set[str] = set()
    for tc in tools_called:
        name = tc.name
        if "clarify" in name:
            continue
        norm = _normalize_tool_name(name)
        if norm in NON_DOMAIN_TOOLS:
            continue
        result.add(norm)
    return result


def _tool_call_count_for_cap(tools_called) -> int:
    """用于"工具数 HARD LIMIT"的调用计数"""
    count = 0
    for tc in tools_called:
        name = tc.name
        if "clarify" in name:
            continue
        if _normalize_tool_name(name) in NON_DOMAIN_TOOLS:
            continue
        count += 1
    return count


def _flat_domain_invocations(tools_called) -> list[tuple]:
    """展开为调用清单，保留重复次数用于冗余检测"""
    invs: list[tuple] = []
    for tc in tools_called:
        name = tc.name
        if "clarify" in name:
            continue
        norm = _normalize_tool_name(name)
        if norm in NON_DOMAIN_TOOLS:
            continue
        args = tc.input_parameters or {}
        invs.append((norm, str(sorted(args.items()))))
    return invs


# 学术来源：Tool Selection Accuracy (ToolEmu, MetaTool) + DeepEval Tool Correctness
class ToolSelectionMetric(BaseMfgMetric):
    """Rule-based Tool Precision/Recall/F1 — Recall-weighted

    制造业场景中，Agent 调用额外有用的工具（FP）比漏掉必要工具（FN）问题小得多。
    因此使用 Recall-weighted Fβ (β=2) 作为最终分数，Recall 权重是 Precision 的 4 倍。
    """

    APPLICABLE_SCENARIOS: ClassVar[set] = set()
    BETA = 2.0

    def __init__(self, threshold: float = 0.7, **kwargs):
        kwargs.setdefault('model', None)
        super().__init__(threshold=threshold, **kwargs)
        self.precision = 0.0
        self.recall = 0.0

    @property
    def __name__(self):
        return "Tool Selection"

    def _evaluate(self, test_case) -> float:
        tools_called = get_tools_called(test_case)

        expected = {_normalize_tool_name(tc.name) for tc in test_case.expected_tools} if test_case.expected_tools else set()
        actual = _domain_tools_called(tools_called)

        # 可选工具：golden 通过 metadata["optional_tool_names"] 标注。
        # 调用了算对（不计入 extra / 不影响 precision），不调用也不算缺失（不影响 recall）。
        # 仅当必选工具（expected - optional）缺失时才扣 recall。
        meta = get_test_case_metadata(test_case)
        optional = {_normalize_tool_name(n) for n in (meta.get("optional_tool_names") or [])}
        acceptable = expected | optional

        if not expected and not actual:
            self.precision = self.recall = 1.0
            self.score = 1.0
            self.success = True
            self.reason = "No tools expected or called"
            return 1.0

        if not expected and actual:
            self.precision = self.recall = 0.0
            self.score = 0.0
            self.success = False
            self.reason = f"Expected no tools, but agent called {len(actual)} tool(s): {sorted(actual)}"
            self.score_breakdown = {"precision": 0.0, "recall": 0.0, "f1": 0.0, "fbeta": 0.0}
            return 0.0

        matched = actual & acceptable          # 命中（含可选工具）
        extra = actual - acceptable            # 真正多余的调用
        mandatory = expected - optional        # 必选工具
        missing = mandatory - actual           # 仅必选工具缺失才计入 recall

        tp_precision = len(matched)            # 合理调用数（含可选工具）
        tp_recall = len(actual & mandatory)    # 必选工具命中数
        fn = len(missing)

        # 合理额外工具降权
        fp_raw = len(extra)
        fp = fp_raw * 0.5 if fp_raw <= len(expected) else fp_raw

        self.precision = tp_precision / (tp_precision + fp) if (tp_precision + fp) > 0 else 1.0
        self.recall = tp_recall / (tp_recall + fn) if (tp_recall + fn) > 0 else 1.0

        beta2 = self.BETA ** 2
        fbeta = (1 + beta2) * self.precision * self.recall / \
            (beta2 * self.precision + self.recall) \
            if (beta2 * self.precision + self.recall) > 0 else 0.0

        f1 = 2 * self.precision * self.recall / (self.precision + self.recall) \
            if (self.precision + self.recall) > 0 else 0.0

        self.score = fbeta
        base_reason = (
            f"Fβ={fbeta:.2f}(β={self.BETA}), "
            f"P={self.precision:.2f}, R={self.recall:.2f}; "
            f"matched={sorted(matched)}, extra={sorted(extra)}, missing={sorted(missing)}"
        )

        # 禁止工具越界惩罚
        forbidden_penalty = 0.0
        called_forbidden = sorted(
            {_normalize_tool_name(tc.name) for tc in tools_called
             if _normalize_tool_name(tc.name) in FORBIDDEN_TOOLS}
        )
        if called_forbidden:
            forbidden_penalty = 0.15 * len(called_forbidden)
            base_reason += f"; 禁止工具越界:{called_forbidden}(扣{forbidden_penalty:.2f})"

        # 工具数 HARD LIMIT
        expected_count = len(acceptable) if acceptable else 1
        max_tools = expected_count + 1
        tool_count = _tool_call_count_for_cap(tools_called)
        over_limit_penalty = 0.0
        if tool_count > max_tools:
            decay = max_tools / tool_count
            over_limit_penalty = 1.0 - decay
            base_reason += f"; 工具数超限:{tool_count}>{max_tools}(衰减×{decay:.2f})"

        # 冗余调用惩罚
        invocations = _flat_domain_invocations(tools_called)
        total_inv = len(invocations)
        distinct_inv = len(set(invocations))
        redundant_inv = total_inv - distinct_inv
        redundancy_factor = max(0.3, 1.0 - 0.3 * redundant_inv) if redundant_inv > 0 else 1.0
        if redundant_inv > 0:
            base_reason += f"; 冗余调用:{redundant_inv}次(衰减×{redundancy_factor:.2f})"

        raw_score = self.score
        capacity_factor = min(1.0, max_tools / tool_count) if tool_count > 0 else 1.0
        self.score = max(0.0, raw_score * capacity_factor * redundancy_factor - forbidden_penalty)
        self.reason = base_reason
        self.score_breakdown = {
            "precision": self.precision,
            "recall": self.recall,
            "f1": f1,
            "fbeta": fbeta,
            "beta": self.BETA,
            "forbidden_tools": called_forbidden,
            "forbidden_penalty": forbidden_penalty,
            "tool_count": tool_count,
            "tool_limit": max_tools,
            "over_limit_penalty": over_limit_penalty,
            "raw_fbeta": raw_score,
            "total_invocations": total_inv,
            "distinct_invocations": distinct_inv,
            "redundant_invocations": redundant_inv,
            "redundancy_factor": redundancy_factor,
        }
        self.success = self.score >= self.threshold if self.score >= 0 else True
        return self.score
