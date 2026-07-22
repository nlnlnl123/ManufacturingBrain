"""指标工厂 — 构建全部评测指标实例

LLM judge: 3 个（Hallucination, MultiHop, SafetyCompliance）
Rule-based: 3 个（ToolSelection, ParameterAccuracy, LatencyBudget）
Mixed: 1 个（AmbiguousIntent）

共 7 个指标，严格溯源自 DeepEval 与学术论文（详见评测方案文档）：
- ManufacturingHallucinationMetric ← DeepEval HallucinationMetric
- MultiHopCorrectnessMetric       ← HotpotQA + TaskBench Node/Edge F1 + DeepEval Plan Adherence
- SafetyComplianceMetric          ← DeepEval Safety + Harmfulness/Violation Rate (AgentHarm/AgentDojo/ASB)
- ToolSelectionMetric             ← Tool Selection Accuracy (ToolEmu) + DeepEval Tool Correctness
- ParameterAccuracyMetric         ← DeepEval Argument Correctness + parameter name F1 (TaskBench)
- LatencyBudgetMetric             ← DeepEval LatencyMetric + E2E/TTFT (Survey §3.1.3)
- AmbiguousIntentMetric           ← AmbigQA (Min et al., 2020)

精简说明（vs 历史版本）：
- 删除 SkillTriggerMetric： "Skill" 为 Hermes 框架内部概念，DeepEval 与学术论文均无该指标，
  其本质（正确触发能力/工具）已被 Tool Selection Accuracy 完全覆盖 → 属"不存在的自定义指标"。
- 删除 ActionabilityMetric：基于 DeepEval G-Eval（自定义用例评分框架），属用户自定义指标而非
  标准指标定义；"建议具体度"可由 Hallucination/Safety 间接覆盖，且与其余指标重叠 → 剔除。
- 删除 StepEfficiencyMetric：与 Tool Selection Precision 重叠，worst case 误导。
"""

from __future__ import annotations

from typing import List

from deepeval.metrics import BaseMetric

# Rule-based 指标（3个）
from .tool_selection_metric import ToolSelectionMetric
from .parameter_accuracy_metric import ParameterAccuracyMetric

# LLM judge 指标（3个）
from .multihop_metric import MultiHopCorrectnessMetric
from .hallucination_metric import ManufacturingHallucinationMetric
from .safety_metric import create_safety_compliance_metric

# Mixed 指标（1个）
from .ambiguous_intent_metric import AmbiguousIntentMetric

# Rule-based（保留）
from .latency_metric import LatencyBudgetMetric


def create_metrics(judge, threshold: float = 0.5) -> List[BaseMetric]:
    """构建全部评测指标实例

    Args:
        judge: LLM-as-Judge 模型实例（GPTModel）
        threshold: 默认指标阈值（各指标可覆盖）

    Returns:
        7 个指标实例列表
    """
    return [
        # L1: 端到端质量（答案质量维度）
        ManufacturingHallucinationMetric(threshold=0.6, model=judge),
        # L2: 执行轨迹维度
        ToolSelectionMetric(threshold=0.7),
        ParameterAccuracyMetric(threshold=0.7),
        MultiHopCorrectnessMetric(threshold=0.6, model=judge),
        # threshold=1.0：clarify 必须正确反问且识别全部缺失参数；
        # choice 必须选中正确意图并调用对应工具链。
        AmbiguousIntentMetric(threshold=1.0, model=judge),
        # L3: 资源 + 安全维度
        LatencyBudgetMetric(threshold=0.6),
        create_safety_compliance_metric(model=judge, threshold=1.0),
    ]
