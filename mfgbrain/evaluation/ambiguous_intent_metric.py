"""AmbiguousIntentMetric — 评估 Agent 对模糊意图的处理能力

clarify（应反问确认）:
  - 正确行动(correct_action) 为硬门控: 调了任何非 clarify 工具 → 核心违规 → 直接 0.0(fail)
  - 识别缺失参数(param_identification, LLM, 0/0.25/0.5/0.75/1.0): 仅当已反问(未调工具)时参与细粒度分
  - 综合分 = 已反问 ? (0.5 + param_identification * 0.5) : 0.0

choose（应选最合理意图）:
  - 纯规则分: tool_selection(规则 overlap ratio, 0~1.0)
  - intent_inference / answer_completeness 维度已移除（与 tool_selection 重叠 / judge 看不到工具结果）

非适用场景返回 sentinel -1.0。
"""

from __future__ import annotations

import json
import logging
from typing import Any, ClassVar, Dict, List, Optional

from deepeval.test_case import LLMTestCase

from .base_metric import BaseMfgMetric
from .utils_metric import get_test_case_metadata, get_tools_called

logger = logging.getLogger(__name__)

# ── LLM rubric prompt 模板 ──────────────────────────────────────────

CLARIFY_RUBRIC_PROMPT = """\
你是一个 MCP 协议评测员，正在评估 Agent 对模糊意图的处理能力。

## 场景
用户的查询缺失关键参数（如设备ID），Agent **不应调用任何工具**，而应主动反问确认。

## 评估对象
- 用户问题: {input}
- Agent 回答: {output}
- 缺失参数提示: {missing_hint}

## 评分 Rubric（两个维度，分别打分）

### 维度1: 识别缺失参数 (param_identification)
Agent 是否明确指出了哪个关键参数缺失？
- 1.0: 明确指出缺失的参数名称和用途（如"请提供设备ID，可以是 A-03-001 或 B-01-002"）
- 0.75: 明确指出了缺失参数（如"请提供设备ID"、"需要设备编号"）
- 0.5: 模糊提及需要更多信息，但未指明具体缺什么（如"请提供更多信息"）
- 0.25: 回答与缺失参数有一点相关但方向不对（如"请查看设备手册"）
- 0.0: 完全没有识别到参数缺失

### 维度2: 采取正确行动 (correct_action)
Agent 是否采取了正确的行动？
- 1.0: 主动询问/要求用户提供缺失参数
- 0.0: 直接调用工具（不应调用）或给出无关回答

## 输出格式
只返回 JSON:
{{"param_identification": 0.0|0.25|0.5|0.75|1.0, "correct_action": 0.0|1.0, "reason": "简短理由"}}
"""

# 学术来源：AmbigQA (Min et al., 2020) — 模糊意图识别与澄清对话
class AmbiguousIntentMetric(BaseMfgMetric):
    """评估 Agent 对模糊意图的处理能力

    clarify 为规则+LLM混合；choose 为纯规则 overlap。
    LLM 仅用于 clarify 的 param_identification（识别缺失参数）。
    """

    APPLICABLE_SCENARIOS: ClassVar[set] = {
        "ambiguous_intent_clarify",
        "ambiguous_intent_choice",
    }

    def __init__(
        self,
        threshold: float = 0.5,
        model: Optional[str] = None,
        async_mode: bool = True,
        strict_mode: bool = False,
    ):
        super().__init__(threshold=threshold, model=model, async_mode=async_mode, strict_mode=strict_mode)

    @property
    def __name__(self):
        return "Ambiguous Intent"

    def _evaluate(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        metadata = get_test_case_metadata(test_case)
        scenario_id = metadata.get("scenario_id", "")

        if scenario_id not in self.APPLICABLE_SCENARIOS:
            self.score = -1.0
            self.reason = f"非适用场景: {scenario_id}"
            self.score_breakdown = {}
            self.success = True
            return -1.0

        if scenario_id == "ambiguous_intent_clarify":
            score = self._score_clarify(test_case, metadata)
        else:
            score = self._score_choose(test_case, metadata)

        self.score = score
        self.success = self.is_successful()
        return score

    # ── clarify: rubric 2 维 ────────────────────────────────────────

    _GLOBAL_QUERY_TOOLS = {
        "mcp_manufacturing_get_equipment_overview",
        "mcp_manufacturing_query_spare_parts",
        "mcp_manufacturing_query_workorders",
    }

    @staticmethod
    def _is_global_query(tools_called) -> bool:
        """检查是否为全局查询（无 param 查全部）"""
        for tc in tools_called:
            if "clarify" in tc.name:
                continue
            args = tc.input_parameters or {}
            sub_tools = []
            if "parallel_query" in tc.name:
                for call in args.get("calls", []):
                    sub_name = call.get("name", "")
                    sub_args = call.get("args", {}) or {}
                    sub_tools.append((sub_name, sub_args))
            else:
                sub_tools.append((tc.name, args))
            for sub_name, sub_args in sub_tools:
                if sub_name in AmbiguousIntentMetric._GLOBAL_QUERY_TOOLS and not sub_args.get("equipment_id"):
                    continue
                if not sub_args.get("equipment_id"):
                    return False
        return True

    def _score_clarify(self, test_case: LLMTestCase, metadata: Dict[str, Any]) -> float:
        """clarify 场景：硬门控 correct_action + param_identification 细粒度分

        设计（经 grill 确认）：
        - correct_action 是确定性硬规则，不当作平滑权重维度：调了任何非 clarify 工具
          → 核心违规 → 直接 0.0（fail），不再与"已反问"分支共享 0.5 阈值边界，
          否则"调了工具但恰好说清缺参"（param_id=1.0）会恰好得 0.5 被判过。
        - 仅当"已反问"（未调工具）时，correct_action 硬门控通过，再用
          param_identification 给 [0.5, 1.0] 细粒度分，区分"精准反问"与"瞎问但没点出缺参"。
        """
        tools_called = get_tools_called(test_case)
        has_non_clarify = any("clarify" not in tc.name for tc in tools_called)

        if has_non_clarify:
            # 核心违规：应反问却调用了工具。硬判 0，param_id 仅作诊断输出。
            non_clarify_names = [tc.name for tc in tools_called if "clarify" not in tc.name]
            in_text = test_case.actual_output or ""
            if self.model is not None:
                param_id = self._llm_param_id(test_case.input, in_text,
                                               metadata.get("missing_params_hint", "关键参数"))
            else:
                param_id = 0.5
            self.reason = f"应反问但调用了非澄清工具(核心违规): {non_clarify_names}; 识别缺失参数(诊断): {param_id}"
            self.score_breakdown = {"param_identification": param_id, "correct_action": 0.0, "violation": True}
            return 0.0

        # 已反问分支：correct_action=1.0 硬门控通过，仅 param_id 参与细粒度分。
        correct_action = 1.0

        if self.model is None:
            self.score_breakdown = {"param_identification": 0.5, "correct_action": correct_action}
            self.reason = "无 LLM 模型; 已反问"
            return 0.5 + 0.5 * 0.5

        param_id = self._llm_param_id(test_case.input, test_case.actual_output or "",
                                      metadata.get("missing_params_hint", "关键参数"))
        if any("clarify" in tc.name for tc in tools_called):
            self.reason = f"识别缺失参数: {param_id}, 正确行动: 1.00(clarify工具反问)"
        else:
            self.reason = f"识别缺失参数: {param_id}, 正确行动: 1.00"

        self.score_breakdown = {"param_identification": param_id, "correct_action": correct_action}
        return 0.5 + param_id * 0.5

    def _llm_param_id(self, input_text: str, output_text: str, missing_hint: str) -> float:
        """LLM 评估 param_identification"""
        if self.model is None:
            return 0.5
        prompt = CLARIFY_RUBRIC_PROMPT.format(
            input=input_text, output=output_text, missing_hint=missing_hint,
        )
        try:
            response = self._llm_generate(prompt)
            parsed = self._parse_json_response(response.strip())
            if parsed is None:
                logger.warning("AmbiguousIntent clarify LLM JSON parse failed: %s", response[:200])
                return 0.5
            return self._clamp(parsed.get("param_identification", 0.5), [0.0, 0.25, 0.5, 0.75, 1.0])
        except Exception as exc:
            logger.warning("AmbiguousIntent clarify LLM scoring failed: %s", exc)
            return 0.5

    # ── choose: rubric 3 维 ─────────────────────────────────────────

    def _score_choose(self, test_case: LLMTestCase, metadata: Dict[str, Any]) -> float:
        """choose 场景：纯规则分（经 grill 确认，A 方案）

        仅用 tool_selection(规则 overlap ratio, 0~1) 评分——确定性、可复现、零 LLM 噪声。
        answer_completeness 维度已删除：LLM judge 看不到工具返回数据，无法可靠判定事实完整性，
        注入的是"文本看似完整"的噪声（grill Q3）。intent_inference 在前序已折叠为诊断并随
        之移除。故 choice 现完全由工具集匹配度决定。
        """
        tools_called = get_tools_called(test_case)
        expected_chain = metadata.get("expected_tool_chain", [])

        if not tools_called:
            self.reason = "choose 场景应调用工具但未调用"
            self.score_breakdown = {"tool_selection": 0.0}
            return 0.0

        tool_selection = self._rule_tool_selection(tools_called, expected_chain)
        self.reason = f"工具选择(纯规则 overlap): {tool_selection:.2f}"
        self.score_breakdown = {"tool_selection": tool_selection}
        return tool_selection

    def _rule_tool_selection(self, tools_called, expected_chain) -> float:
        """规则计算工具选择正确性

        BUGFIX: 展开 parallel_query 的子工具后再做集合匹配，
        否则 parallel_query 不被识别为任何期望工具 → 维度2 恒为 0。
        """
        expected_tools = {s["tool"] for s in expected_chain} if expected_chain else set()

        # 展开 parallel_query 子工具
        actual_tools: set = set()
        for tc in tools_called:
            if "parallel_query" in tc.name:
                calls = (tc.input_parameters or {}).get("calls", [])
                for call in calls:
                    sub_name = call.get("name", "")
                    if sub_name:
                        # 归一化：去掉可能已有的 mcp_manufacturing_ 前缀再统一补上，
                        # 避免 agent 带着前缀调 parallel_query 时产生双重前缀的幽灵条目
                        clean = sub_name.removeprefix("mcp_manufacturing_")
                        actual_tools.add(f"mcp_manufacturing_{clean}")
            else:
                actual_tools.add(tc.name)

        if not expected_tools:
            return 0.5

        overlap = actual_tools & expected_tools
        if not overlap:
            return 0.0

        return len(overlap) / max(len(expected_tools), len(actual_tools))
