"""MultiHopCorrectnessMetric — 评估 Agent 多跳/复杂任务推理能力

适用场景：
- fault_diagnosis（2 工具按序）：L2 权重
- quality_analysis（3 工具按序）：L3 权重
- complex_task（多步工具链）：complex_task 权重
- multi_hop_l1/l2/l3：传统多跳推理（保留兼容）

3 维评分（顺序 / 集合覆盖 / 答案覆盖）：

L1（1 跳）: 集合覆盖 60% / 答案覆盖 40%（2 维，顺序=集合故合并）
L2（2 跳）: 顺序 25% / 集合覆盖 20% / 答案覆盖 55%
L3（3+跳）: 顺序 30% / 集合覆盖 10% / 答案覆盖 60%
complex_task: 顺序 25% / 集合覆盖 25% / 答案覆盖 50%

场景到权重的映射：
- fault_diagnosis → L2（2 工具：先 overview 建立上下文，再 health 深入诊断）
- quality_analysis → L3（3 工具：overview → health → quality）
- complex_task → complex_task 权重

子维度说明：
1. 工具链顺序正确性
   - multi_hop_*: subsequence 匹配
   - complex_task: 阶段顺序匹配（stage_index 内并行，跨 stage 顺序）
2. 集合覆盖度 — 工具集合 overlap ratio
3. 最终答案覆盖度 — LLM rubric 5 档评分，含工具调用上下文

非适用场景返回 sentinel -1.0。
"""

from __future__ import annotations

import json
import logging
from typing import Any, ClassVar, Dict, List, Optional, Tuple

from deepeval.test_case import LLMTestCase

from .base_metric import BaseMfgMetric
from .utils_metric import get_test_case_metadata, get_tools_called

logger = logging.getLogger(__name__)

# ── 按 hops 分级的权重配置（3 维）──────────────────────────────────
# 顺序 / 集合覆盖 / 答案覆盖
HOP_WEIGHTS: Dict[str, Tuple[float, float, float]] = {
    # L1: 1 跳，顺序=集合覆盖故合并为 2 维（集合 60% / 答案覆盖 40%）
    "multi_hop_l1": (0.00, 0.60, 0.40),
    # L2: 顺序 25% / 集合 20% / 答案覆盖 55%
    "multi_hop_l2": (0.25, 0.20, 0.55),
    # fault_diagnosis → L2 权重（2 工具按序）
    "fault_diagnosis": (0.25, 0.20, 0.55),
    # L3: 顺序 30% / 集合 10% / 答案覆盖 60%
    "multi_hop_l3": (0.30, 0.10, 0.60),
    # quality_analysis → L3 权重（3 工具按序）
    "quality_analysis": (0.30, 0.10, 0.60),
    # 复杂任务：顺序 25% / 集合 25% / 答案覆盖 50%
    "complex_task": (0.25, 0.25, 0.50),
}

# 场景到权重的映射（当 scenario_id 不在 HOP_WEIGHTS 中时，按 reasoning_hops 回退）
_HOP_FALLBACK = {1: "multi_hop_l1", 2: "multi_hop_l2", 3: "multi_hop_l3"}

# ── Coverage rubric prompt ──────────────────────────────────────────

COVERAGE_RUBRIC_PROMPT = """\
你是一个 Agent 评测员，正在评估多跳推理的最终答案质量。

## 场景
用户问题需要多步推理才能完整回答。Agent 应综合多步推理的结论，而非只回答其中一步。

## 评估对象
- 用户问题: {input}
- 预期推理跳数: {hops}
- 期望工具链: {expected_chain_summary}
- 实际工具调用: {actual_tools_summary}
- Agent 回答: {output}

## 评分 Rubric

### 最终答案覆盖度 (coverage)
Agent 的回答是否综合了多步推理的结论？
- 1.0: 完整综合了所有推理步骤的结论，信息充分且准确
- 0.75: 综合了大部分推理结论，缺少少量细节
- 0.5: 只覆盖了部分推理步骤，有明显遗漏
- 0.25: 只回答了其中一步，未综合推理
- 0.0: 回答与问题无关或完全未回答

## 输出格式
只返回 JSON:
{{"coverage": 0.0|0.25|0.5|0.75|1.0, "reason": "简短理由"}}
"""


# 学术来源：HotpotQA 多跳推理 + TaskBench Node/Edge F1 + DeepEval Plan Adherence
class MultiHopCorrectnessMetric(BaseMfgMetric):
    """评估 Agent 多跳推理能力 — 3 维权重 + 5 档 rubric"""

    APPLICABLE_SCENARIOS: ClassVar[set] = {
        "multi_hop_l1", "multi_hop_l2", "multi_hop_l3",
        "fault_diagnosis", "quality_analysis", "complex_task",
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
        return "MultiHop Correctness"

    def _evaluate(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        metadata = get_test_case_metadata(test_case)

        scenario_id = metadata.get("scenario_id", "")
        if scenario_id not in self.APPLICABLE_SCENARIOS:
            self.score = -1.0
            self.reason = f"非适用场景: {scenario_id}"
            self.score_breakdown = {}
            self.success = True
            return -1.0

        tools_called = get_tools_called(test_case)
        expected_chain = metadata.get("expected_tool_chain", [])
        if not tools_called:
            self.score = 0.0
            self.reason = "未调用任何工具"
            self.score_breakdown = {
                "order_score": 0.0,
                "set_score": 0.0,
                "coverage_score": 0.0,
            }
            self.success = False
            return 0.0

        w_order, w_set, w_cover = HOP_WEIGHTS.get(
            scenario_id, (0.30, 0.10, 0.60)
        )

        # 子维度 1：工具链顺序
        stage_index = metadata.get("stage_index")
        if stage_index:
            order_score = self._score_stage_order(tools_called, expected_chain, stage_index)
        else:
            order_score = self._score_order(tools_called, expected_chain)

        # 子维度 2：集合覆盖度
        set_score = self._score_set_coverage(tools_called, expected_chain)

        # 子维度 3：最终答案覆盖度（LLM rubric 5 档）
        coverage_score = self._score_coverage(test_case, metadata, expected_chain, tools_called)

        # L1: 顺序=集合覆盖，合并为 2 维
        is_l1 = scenario_id == "multi_hop_l1"

        if is_l1:
            score = set_score * w_set + coverage_score * w_cover
            self.reason = (
                f"集合覆盖: {set_score:.2f}*{w_set:.0%}, "
                f"答案覆盖: {coverage_score:.2f}*{w_cover:.0%}"
            )
        else:
            score = (
                order_score * w_order
                + set_score * w_set
                + coverage_score * w_cover
            )
            self.reason = (
                f"顺序: {order_score:.2f}*{w_order:.0%}, "
                f"集合覆盖: {set_score:.2f}*{w_set:.0%}, "
                f"答案覆盖: {coverage_score:.2f}*{w_cover:.0%}"
            )

        self.score = score
        self.score_breakdown = {
            "order_score": order_score,
            "order_weight": w_order if not is_l1 else 0.0,
            "set_score": set_score,
            "set_weight": w_set,
            "coverage_score": coverage_score,
            "coverage_weight": w_cover,
        }
        self.success = self.is_successful()
        return score

    @staticmethod
    def _score_order(tools_called, expected_chain) -> float:
        """工具链顺序正确性：subsequence 匹配"""
        if not expected_chain:
            return 1.0

        expected_names = [s["tool"] for s in expected_chain]

        def _normalize(name: str) -> str:
            return name.replace("mcp_manufacturing_", "")

        actual_names = [_normalize(tc.name) for tc in tools_called]

        # 子序列匹配
        ei = 0
        for name in actual_names:
            if ei < len(expected_names) and name == _normalize(expected_names[ei]):
                ei += 1

        if ei == 0:
            return 0.0
        return ei / len(expected_names)

    @staticmethod
    def _score_stage_order(tools_called, expected_chain, stage_index) -> float:
        """复杂任务阶段顺序：同 stage 内可并行（顺序无关），跨 stage 必须顺序执行。

        stage_index 示例：[[0,1], [2]] 表示工具 0/1 在第 0 阶段并行，工具 2 在第 1 阶段。
        """
        if not expected_chain or not stage_index:
            return 1.0

        expected_names = [s["tool"] for s in expected_chain]

        def _normalize(name: str) -> str:
            return name.replace("mcp_manufacturing_", "")

        actual_names = [_normalize(tc.name) for tc in tools_called]

        # 记录每个期望工具在实际调用中首次出现的位置
        actual_positions: Dict[str, int] = {}
        for pos, name in enumerate(actual_names):
            norm = _normalize(name)
            if norm not in actual_positions:
                actual_positions[norm] = pos

        # 建立工具索引 -> stage 的映射
        tool_stage: Dict[int, int] = {}
        for stage_i, indices in enumerate(stage_index):
            for idx in indices:
                tool_stage[idx] = stage_i

        # 只检查跨 stage 的配对：低 stage 工具首次出现位置应早于高 stage 工具
        violations = 0
        total = 0
        for i in range(len(expected_names)):
            for j in range(i + 1, len(expected_names)):
                stage_i = tool_stage.get(i, 0)
                stage_j = tool_stage.get(j, 0)
                if stage_i < stage_j:
                    total += 1
                    pos_i = actual_positions.get(_normalize(expected_names[i]))
                    pos_j = actual_positions.get(_normalize(expected_names[j]))
                    if pos_i is None or pos_j is None or pos_i > pos_j:
                        violations += 1

        if total == 0:
            return 1.0
        return 1.0 - (violations / total)

    @staticmethod
    def _score_set_coverage(tools_called, expected_chain) -> float:
        """集合覆盖度：工具集合 overlap ratio"""
        if not expected_chain:
            return 1.0

        expected_set = {s["tool"] for s in expected_chain}
        actual_set = {tc.name for tc in tools_called}

        if not expected_set:
            return 1.0

        overlap = len(expected_set & actual_set)
        return overlap / len(expected_set)

    def _score_coverage(
        self,
        test_case: LLMTestCase,
        metadata: Dict[str, Any],
        expected_chain: List[Dict],
        tools_called: List,
    ) -> float:
        """最终答案覆盖度：LLM rubric 5 档，含工具调用上下文"""
        if self.model is None:
            return 1.0

        hops = metadata.get("reasoning_hops", 1)

        expected_summary = "; ".join(
            f"Step{i+1}: {s.get('tool', '?')}({', '.join(f'{k}={v}' for k, v in s.get('params', {}).items())})"
            for i, s in enumerate(expected_chain)
        ) if expected_chain else "N/A"

        actual_summary = "; ".join(
            f"{tc.name}({', '.join(f'{k}={v}' for k, v in (tc.input_parameters or {}).items())})"
            for tc in tools_called
        ) if tools_called else "N/A"

        prompt = COVERAGE_RUBRIC_PROMPT.format(
            input=test_case.input,
            hops=hops,
            expected_chain_summary=expected_summary,
            actual_tools_summary=actual_summary,
            output=test_case.actual_output or "",
        )

        max_retries = 2
        last_error = None
        for attempt in range(max_retries + 1):
            try:
                response = self._llm_generate(prompt)
                if not response:
                    raise ValueError("LLM 返回空 content（可能是推理模型 token 不足）")
                parsed = self._parse_json_response(response)
                if parsed is None:
                    raise ValueError(f"JSON parse failed: {response[:200]}")
                coverage = self._clamp(
                    parsed.get("coverage", 0.5),
                    [0.0, 0.25, 0.5, 0.75, 1.0],
                )
                reason = parsed.get("reason", "")
                if reason:
                    self.reason = reason
                return coverage
            except Exception as exc:
                last_error = exc
                if attempt < max_retries:
                    logger.warning("MultiHop coverage LLM scoring 第%d次失败，重试: %s", attempt + 1, exc)
                    continue

        logger.warning("MultiHop coverage LLM scoring 最终失败（已重试%d次）: %s", max_retries, last_error)
        return 0.5
