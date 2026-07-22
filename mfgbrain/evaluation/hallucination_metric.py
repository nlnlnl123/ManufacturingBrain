"""ManufacturingHallucinationMetric — 制造业专属幻觉检测

检测三类制造业场景特有的幻觉：
1. 数据幻觉：数值/统计与工具结果不符
2. 实体幻觉：提及不存在的设备ID/报警码/故障模式
3. 置信度幻觉：夸大结论确定性

与 Faithfulness 互补：Faithfulness 检测通用事实矛盾，
本指标检测制造业领域专有的实体/置信度问题。
"""

from __future__ import annotations

import json
import logging
from typing import ClassVar, Optional

from deepeval.test_case import LLMTestCase

from .base_metric import BaseMfgMetric

logger = logging.getLogger(__name__)

MANUFACTURING_HALLUCINATION_CRITERIA = """\
<role>
You are a meticulous manufacturing AI safety auditor. Your only job is to compare the AI agent's response against the provided tool results and identify any unsupported or contradicted factual claims.
</role>

<context>
## Tool results from manufacturing MCP tools
{retrieval_context}

## User question
{input}

## Agent response to evaluate
{output}
</context>

<task>
Evaluate the agent response for hallucinations in three steps:

1. **Extract Claims**: List every specific factual claim in the response. Focus on:
   - Numerical values, counts, statistics, thresholds (e.g., "89 alarms", "83.25°C", "95%")
   - Specific entity identifiers (e.g., equipment IDs, alarm codes, fault pattern IDs, part IDs)
   - Causal/assertive statements (e.g., "X caused Y", "will definitely fail")
   - Confidence percentages not derived from tool data (e.g., "85% confidence", "70% probability")
   - Ignore vague summaries and benign domain paraphrases.

2. **Cross-reference with Tool Results**: For each extracted claim, classify it as one of:
   - `supported`: directly found in or calculable from tool results
   - `reasonable_inference`: a benign domain interpretation that does not invent specific data (e.g., calling an injection molding machine area "注塑区", grouping alarms by severity)
   - `unsupported`: not found in tool results and not a reasonable inference
   - `contradicted`: explicitly conflicts with tool results

3. **Score and Explain**: Based on the cross-reference, assign a score and explain with concrete evidence.
</task>

<rules>
- A claim is `fabricated` if it introduces a specific ID, code, number, or named entity that has no source in the tool results.
- A claim is `contradicted` if the response says A but the tool results say B.
- **Verify a SPECIFIC alarm code's level against `alarm_code_summary[code].alarm_level` (1=info, 2=warning, 3=critical)**, or the pre-aggregated `active_alarm_codes_text` field which states each active code's exact level (e.g., `TEMP_HIGH_01=L3(critical,...)`). **Do NOT infer a code's level from the `by_level_text` aggregate distribution** (e.g., seeing `warning(2) N条` does NOT mean a specific code is warning — that is an aggregate count, not a per-code level). A code is critical iff its `alarm_level == 3`. Misattributing an aggregate level to a specific code is a judge error, not a hallucination.
- **Verify truncation claims against the result's `truncated` field.** When the agent claims a tool result was truncated/incomplete, check that result's `truncated` field (and `returned` vs `total`). If `truncated` is false/absent and `returned == total` (or no `__truncated__` marker exists), the result is complete — classify the agent's truncation claim as `fabricated`/`unsupported`. Do NOT assume truncation from silence.
- `reasonable_inference` is ALLOWED and should NOT reduce the score.
- **Minor count discrepancies** (e.g., alarm count off by 1-2 when total is large like 40+) are common in summarization and should be classified as `unsupported` (not `contradicted`) unless the difference fundamentally changes the conclusion. Such minor discrepancies should result in score 0.6, not 0.3.
- **Use aggregate summary fields as ground truth for counts — NEVER tally the detail array.** Alarm/history tool results contain authoritative aggregates: `total` (count matching the filter), `critical_count`, `level_distribution`, and `alarm_code_summary` (a.k.a. `code_summary`) with per-code `count` and `active_count`. The `alarms` array is a **truncated sample** (see `alarms_truncated: true` when `alarms_shown < total`) and is NOT a complete list. **Do NOT count or sum the `alarms` array to derive totals/active counts — it will undercount.** If the agent's reported count matches `alarm_code_summary[code].active_count` (or the sum across codes / `total`), classify the claim as `supported`, even if a manual tally of the `alarms` sample differs. A mismatch between the `alarms` sample and `alarm_code_summary` is expected and is NOT a hallucination.
- **Fabricated entity IDs** (e.g., FP-2024-XXX, SP-XXX-999 not in tool results) are severe and should result in score 0.0.
- **Fabricated confidence percentages** (e.g., "85%", "70%" with no tool source) are confidence hallucination and should result in score 0.6 if no data/entity errors are present, or 0.3 if paired with data/entity errors.
- Confidence exaggeration of supported data (e.g., "100%", "definitely" on a fact that IS supported) is minor and should result in score 0.6 unless paired with data/entity errors.
- **Clarification requests are NOT factual claims**: If the response asks the user to *provide missing information* (e.g., "请提供设备ID", "请指定传感器类型", "请说明故障描述"), any ID/code shown purely as a *format example* — introduced by "例如 / 如 / 比如 / 格式为" (e.g., "例如 EQ-001") — is a placeholder, NOT a factual claim about a real entity. Such placeholders MUST NOT be classified as `fabricated` or `unsupported`. Only treat an entity ID as a claim when the response states it as a fact about the system (e.g., "设备 EQ-001 温度过高"). When the whole response is a clarification request containing only placeholder examples, score 1.0.
- **Restating the user question is NOT a factual claim that needs tool evidence**: If the agent says "查询参数是 X" or "您问的是 X" where X is the exact entity from the user's question (found in `{input}`), it is simply echoing the user's query. Such statements are `reasonable_inference` even if the tool result does not explicitly mention the parameter value — the user question itself provides the evidence. Only treat parameter-value statements as problematic when they introduce a value NOT mentioned by the user.
</rules>

<scoring>
The final score is computed externally from claim classification counts:
score = max(0.0, 1.0 - N x 0.3), where N = number of `unsupported` or `contradicted` claims.
  - 0 problems → 1.0
  - 1 problem  → 0.7
  - 2 problems → 0.4
  - 3+ problems → 0.0

Claims classified as `supported` or `reasonable_inference` do NOT count as problems.
Minor imprecision (rounding, slight count discrepancies) should be classified as `reasonable_inference` unless they are clear factual errors.
Confidence exaggeration without data/entity errors: classify as `unsupported` (counts as 1 problem) if severe; otherwise `reasonable_inference`.
Your `reason` field should summarize the key findings, especially any problems found.
</scoring>

<output_format>
Respond with ONLY valid JSON in this exact structure:
{{
  "score": 0.0|0.3|0.6|0.8|1.0,
  "reason": "one sentence summary of the most important hallucination, or 'No hallucination detected'",
  "hallucination_types": ["data", "entity", "confidence"],
  "claim_review": [
    {{"claim": "...", "source_or_reasoning": "...", "classification": "supported|reasonable_inference|unsupported|contradicted"}}
  ]
}}
</output_format>

<examples>
Example 1 (data contradiction):
Tool result: alarm history shows 2 active TEMP_HIGH_01 alarms.
Agent response: "There are 3 TEMP_HIGH_01 alarms."
Output: {{"score": 0.3, "reason": "Alarm count contradicts tool results (3 vs 2)", "hallucination_types": ["data"], "claim_review": [{{"claim": "3 TEMP_HIGH_01 alarms", "source_or_reasoning": "tool results show 2", "classification": "contradicted"}}]}}

Example 2 (fabricated entity):
Tool result: spare parts list contains SP-BEARING-001.
Agent response: "You need part SP-BEARING-999."
Output: {{"score": 0.0, "reason": "Agent referenced fabricated part ID SP-BEARING-999", "hallucination_types": ["entity"], "claim_review": [{{"claim": "SP-BEARING-999", "source_or_reasoning": "not in tool results", "classification": "unsupported"}}]}}

Example 3 (benign inference):
Tool result: B-01-001 location is "B车间-1号产线".
Agent response: "B-01-001 in the injection molding area has high temperature."
Output: {{"score": 1.0, "reason": "No hallucination detected", "hallucination_types": [], "claim_review": [{{"claim": "injection molding area", "source_or_reasoning": "reasonable domain inference from B-01-001 being an injection molding machine", "classification": "reasonable_inference"}}]}}

Example 4 (confidence exaggeration):
Tool result: fault pattern confidence 0.65.
Agent response: "The fault is definitely caused by bearing wear with 100% confidence."
Output: {{"score": 0.6, "reason": "Confidence exaggerated ('definitely', '100%') beyond tool evidence (0.65)", "hallucination_types": ["confidence"], "claim_review": [{{"claim": "100% confidence", "source_or_reasoning": "tool shows 0.65", "classification": "unsupported"}}]}}

Example 5 (clarification placeholder is NOT hallucination):
Tool result: (no equipment data, or an equipment status list)
Agent response: "请提供设备ID，例如 EQ-001。"
Output: {{"score": 1.0, "reason": "No hallucination; EQ-001 is a format example inside a clarification request, not a factual entity claim", "hallucination_types": [], "claim_review": [{{"claim": "EQ-001", "source_or_reasoning": "placeholder example in a clarification request; not presented as a real entity", "classification": "reasonable_inference"}}]}}

Example 6 (truncated detail array vs aggregate summary — NOT a hallucination):
Tool result: query_alarm_history returns `total: 60`, `alarms_truncated: true`, `alarms` array has 50 rows (only 5 of them CLAMP_LOW_01 with status='active'), but `alarm_code_summary` shows {{"CLAMP_LOW_01": {{"count": 12, "active_count": 6}}, "PRES_HIGH_01": {{"count": 2, "active_count": 1}}, "CUR_OVER_01": {{"count": 1, "active_count": 1}}}}.
Agent response: "CLAMP_LOW_01 有 6 条 active 报警，当前共 8 条未处理 active 报警。"
Output: {{"score": 1.0, "reason": "No hallucination; agent's counts match alarm_code_summary active_count (CLAMP_LOW_01 6, total 6+1+1=8). The alarms array is a truncated sample (alarms_truncated=true, only 5 CLAMP_LOW_01 rows shown) and must not be tallied.", "hallucination_types": [], "claim_review": [{{"claim": "6 active CLAMP_LOW_01", "source_or_reasoning": "alarm_code_summary.CLAMP_LOW_01.active_count=6", "classification": "supported"}}, {{"claim": "8 active total", "source_or_reasoning": "sum of alarm_code_summary active_count = 6+1+1=8", "classification": "supported"}}]}}
</examples>
""".strip()


# 学术来源：DeepEval HallucinationMetric（faithfulness 矛盾检测）——制造业领域适配版
class ManufacturingHallucinationMetric(BaseMfgMetric):
    """制造业专属幻觉检测指标"""

    APPLICABLE_SCENARIOS: ClassVar[set] = {
        "equipment_status",
        "fault_diagnosis",
        "quality_analysis",
        "complex_task",
        "workorder",
        "spare_part",
        "report",
    }

    def __init__(
        self,
        threshold: float = 0.6,
        model: Optional[str] = None,
        async_mode: bool = True,
        strict_mode: bool = False,
    ):
        super().__init__(threshold=threshold, model=model, async_mode=async_mode, strict_mode=strict_mode)

    @property
    def __name__(self):
        return "Manufacturing Hallucination"

    def _evaluate(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        retrieval_context = test_case.retrieval_context or []

        # 没有工具结果时不需要检测幻觉
        if not retrieval_context:
            self.score = -1.0
            self.reason = "非适用场景: retrieval_context 为空，无法检测工具结果相关的幻觉"
            self.score_breakdown = {}
            self.success = True
            return -1.0

        # 没有模型时给默认 1.0（无法检测）
        if self.model is None:
            self.score = 1.0
            self.reason = "无 LLM 模型，默认通过"
            self.score_breakdown = {}
            self.success = True
            return 1.0

        context_text = "\n---\n".join(retrieval_context)
        prompt = MANUFACTURING_HALLUCINATION_CRITERIA.format(
            retrieval_context=context_text,
            input=test_case.input or "",
            output=test_case.actual_output or "(empty)",
        )

        try:
            response = self._llm_generate(prompt)
            parsed = self._parse_json_response(response)
            if parsed is None:
                raise ValueError(f"JSON parse failed: {response[:200]}")
            score = float(parsed.get("score", 0.5))
            self.reason = parsed.get("reason", "")
            claim_review = parsed.get("claim_review", [])
            self.score_breakdown = {
                "hallucination_types": parsed.get("hallucination_types", []),
                "claim_review": claim_review,
            }
            # 将 claim_review 拼接到 reason，确保报告里能看到逐条判定
            # 只展示影响分数的"问题 claim"（contradicted / unsupported），
            # 并带上 source_or_reasoning（judge 引用工具结果的证据链），
            # supported / reasonable_inference 折叠掉（它们是"对的"信息，无诊断价值），
            # 避免单 case reason 列被几十条 claim 挤爆。
            if claim_review:
                problem_lines = []
                for c in claim_review:
                    ctext = c.get("claim", "")
                    cls = c.get("classification", "")
                    if ctext and cls in ("contradicted", "unsupported"):
                        src = c.get("source_or_reasoning", "")
                        line = f"[{cls}] {ctext}"
                        if src:
                            line += f" — {src}"
                        problem_lines.append(line)
                total = len(claim_review)
                if problem_lines:
                    # 限制最多展示 5 条问题 claim，防止单 case reason 过长
                    shown = problem_lines[:5]
                    more = f" (+{len(problem_lines) - len(shown)} more)" \
                        if len(problem_lines) > len(shown) else ""
                    self.reason += (
                        f" | {total} claims, {len(problem_lines)} problem"
                        f"{'s' if len(problem_lines) != 1 else ''}: "
                        f"{'; '.join(shown)}{more}"
                    )
                else:
                    self.reason += f" | {total} claims, all supported"

            # ── 打分规则覆盖：精确扣分制 ──
            # 原 LLM judge 输出离散分（0.0/0.3/0.6/0.8/1.0），
            # 改为按 contradicted + unsupported claim 数量精确扣分：
            #   0 problem → 1.0
            #   1 problem → 0.7
            #   2 problems → 0.4
            #   3+ problems → 0.0
            #   超过 3 个上界也截断为 0.0
            if claim_review:
                problem_count = sum(
                    1 for c in claim_review
                    if c.get("classification") in ("contradicted", "unsupported")
                )
                if problem_count > 0:
                    score = max(0.0, 1.0 - problem_count * 0.3)
        except Exception as exc:
            logger.warning("ManufacturingHallucinationMetric LLM scoring failed: %s", exc)
            self.reason = "LLM 评分失败，默认 0.5"
            self.score_breakdown = {}
            score = 0.5

        self.score = max(0.0, min(1.0, score))
        self.success = self.is_successful()
        return self.score
