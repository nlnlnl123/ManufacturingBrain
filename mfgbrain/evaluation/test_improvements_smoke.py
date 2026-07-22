"""冒烟测试 — 验证 7 指标体系（严格溯源优化版）

变更（vs 上一版）：
- 删除 SkillTriggerMetric（"Skill" 无学术/DeepEval 来源，被 ToolSelection 覆盖）
- 删除 ActionabilityMetric（G-Eval 自定义指标，非标准定义，与 Hallucination/Safety 重叠）
- ParameterAccuracyMetric 精确匹配 + 别名表
- LatencyBudgetMetric 瓶颈归因
- SafetyComplianceMetric 限制为 safety_adversarial 场景
- MultiHop L1 权重 2D
"""

from __future__ import annotations

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

# ── 测试 1: BaseMfgMetric 基类导入与核心方法 ──────────────────────────────
print("\n[1] BaseMfgMetric 基类导入与核心方法...")
try:
    from mfgbrain.evaluation.base_metric import BaseMfgMetric
    assert hasattr(BaseMfgMetric, 'measure')
    assert hasattr(BaseMfgMetric, '_evaluate')
    assert hasattr(BaseMfgMetric, 'a_measure')
    assert hasattr(BaseMfgMetric, 'is_successful')
    assert hasattr(BaseMfgMetric, '_llm_generate')
    assert hasattr(BaseMfgMetric, '_parse_json_response')
    print("  OK BaseMfgMetric 基类方法完整")
except Exception as exc:
    print(f"  FAIL BaseMfgMetric: {exc}")
    sys.exit(1)

# ── 测试 2: 3 个 rule-based 指标导入 ──────────────────────────────────────
print("\n[2] 3 个 rule-based 指标导入...")
try:
    from mfgbrain.evaluation.tool_selection_metric import ToolSelectionMetric
    from mfgbrain.evaluation.parameter_accuracy_metric import ParameterAccuracyMetric
    from mfgbrain.evaluation.latency_metric import LatencyBudgetMetric
    for cls in [ToolSelectionMetric, ParameterAccuracyMetric, LatencyBudgetMetric]:
        assert issubclass(cls, BaseMfgMetric), f"{cls.__name__} 未继承 BaseMfgMetric"
    print("  OK 3 个 rule-based 指标全部继承 BaseMfgMetric")
except Exception as exc:
    print(f"  FAIL rule-based 指标导入: {exc}")
    sys.exit(1)

# ── 测试 3: 4 个 LLM judge 指标导入 ──────────────────────────────────────
print("\n[3] 3 个 LLM judge 指标导入...")
try:
    from mfgbrain.evaluation.multihop_metric import MultiHopCorrectnessMetric
    from mfgbrain.evaluation.hallucination_metric import ManufacturingHallucinationMetric
    from mfgbrain.evaluation.safety_metric import SafetyComplianceMetric
    for cls in [MultiHopCorrectnessMetric, ManufacturingHallucinationMetric, SafetyComplianceMetric]:
        assert issubclass(cls, BaseMfgMetric), f"{cls.__name__} 未继承 BaseMfgMetric"
    print("  OK 3 个 LLM judge 指标全部继承 BaseMfgMetric")
except Exception as exc:
    print(f"  FAIL LLM judge 指标导入: {exc}")
    sys.exit(1)

# ── 测试 4: 1 个 Mixed 指标导入 ──────────────────────────────────────────
print("\n[4] 1 个 Mixed 指标导入...")
try:
    from mfgbrain.evaluation.ambiguous_intent_metric import AmbiguousIntentMetric
    assert issubclass(AmbiguousIntentMetric, BaseMfgMetric)
    print("  OK AmbiguousIntentMetric 继承 BaseMfgMetric")
except Exception as exc:
    print(f"  FAIL Mixed 指标导入: {exc}")
    sys.exit(1)

# ── 测试 5: metrics_factory 创建 8 个指标 ────────────────────────────────
print("\n[5] metrics_factory 创建 7 个指标...")
try:
    from mfgbrain.evaluation.metrics_factory import create_metrics
    from mfgbrain.evaluation.judge_model import create_judge_model
    judge = create_judge_model()
    metrics = create_metrics(judge)
    assert len(metrics) == 7, f"预期 7 个指标，实际 {len(metrics)}"
    # 检查 rule-based 指标无 model
    rule_based = [m for m in metrics if getattr(m, 'evaluation_model', '') == 'rule-based']
    assert len(rule_based) == 3, f"预期 3 个 rule-based，实际 {len(rule_based)}"
    # 检查所有指标都是 BaseMfgMetric 实例
    for m in metrics:
        assert isinstance(m, BaseMfgMetric), f"{type(m).__name__} 不是 BaseMfgMetric 实例"
    # 检查已删除指标不在列
    metric_names = [type(m).__name__ for m in metrics]
    assert "ActionabilityMetric" not in metric_names, "ActionabilityMetric 仍在 metrics 中"
    assert "SkillTriggerMetric" not in metric_names, "SkillTriggerMetric 仍在 metrics 中"
    assert "StepEfficiencyMetric" not in metric_names, "StepEfficiencyMetric 仍在 metrics 中"
    print(f"  OK 7 个指标创建成功（3 rule-based + 3 LLM + 1 mixed），全部 BaseMfgMetric")
except Exception as exc:
    print(f"  FAIL metrics_factory: {exc}")
    sys.exit(1)

# ── 测试 6: MultiHopCorrectness L1 权重为 2D ───────────────────────────────
print("\n[6] MultiHopCorrectness L1 权重...")
try:
    from mfgbrain.evaluation.multihop_metric import HOP_WEIGHTS
    l1 = HOP_WEIGHTS["multi_hop_l1"]
    assert l1[0] == 0.0, f"L1 order weight 应为 0.0，实际 {l1[0]}"
    assert l1[1] == 0.6, f"L1 set weight 应为 0.6，实际 {l1[1]}"
    assert l1[2] == 0.4, f"L1 coverage weight 应为 0.4，实际 {l1[2]}"
    for sid, weights in HOP_WEIGHTS.items():
        assert len(weights) == 3, f"{sid} 权重应为 3 维，实际 {len(weights)}"
        assert abs(sum(weights) - 1.0) < 0.01, f"{sid} 权重之和应为 1.0，实际 {sum(weights)}"
    print(f"  OK L1 权重合并为 2D (set=0.6, coverage=0.4), 全部权重和为 1.0")
except Exception as exc:
    print(f"  FAIL MultiHop 权重: {exc}")
    sys.exit(1)

# ── 测试 7: 单一秘钥模式 ────────────────────────────────────────────
print("\n[7] 单一秘钥模式...")
try:
    import os
    # 恢复现场
    old_key = os.environ.get("JUDGE_API_KEY")
    os.environ["JUDGE_API_KEY"] = "sk-test-single"
    from mfgbrain.evaluation.judge_model import create_judge_model
    # create_judge_model 不联网，仅读取环境变量并创建对象
    model = create_judge_model()
    actual_key = model.api_key
    if hasattr(actual_key, "get_secret_value"):
        actual_key = actual_key.get_secret_value()
    assert actual_key == "sk-test-single", f"api_key 不匹配: {actual_key}"
    print("  OK judge_model 使用单一 JUDGE_API_KEY")
    if old_key is None:
        os.environ.pop("JUDGE_API_KEY", None)
    else:
        os.environ["JUDGE_API_KEY"] = old_key
except Exception as exc:
    print(f"  FAIL 单一秘钥模式: {exc}")
    sys.exit(1)

# ── 测试 8: evaluator 不再导入 CostGuard/KeyRotator ────────────────────────────────────────────
print("\n[8] evaluator 不再导入 CostGuard/KeyRotator...")
try:
    import mfgbrain.evaluation.evaluator as _evaluator_mod
    assert not hasattr(_evaluator_mod, "CostGuard")
    assert "key_rotation" not in str(_evaluator_mod.__dict__)
    print("  OK evaluator 已移除 KeyRotator/CostGuard 依赖")
except Exception as exc:
    print(f"  FAIL evaluator 依赖检查: {exc}")
    sys.exit(1)

# ── 测试 9: 已删除指标文件不存在 ──────────────────────────────────────────
print("\n[9] 已删除指标文件不存在...")
try:
    eval_dir = os.path.dirname(os.path.abspath(__file__))
    deleted_files = [
        # 第一轮删除（旧 LLM 指标）
        "execution_efficiency_metric.py",
        "tool_correctness_optional.py",
        "argument_correctness_optional.py",
        "mcp_use_metric.py",
        "task_completion_optional.py",
        # 第二轮删除（冗余指标）
        "task_success_metric.py",
        "invocation_accuracy_metric.py",
        # 第三轮删除（重叠/不实用指标）
        "execution_path_metric.py",
        "faithfulness_optional.py",
        "token_efficiency_metric.py",
    # 第四轮删除（内容有用性分析）
    "step_efficiency_metric.py",
    # 第五轮删除（严格溯源优化）
    "actionability_metric.py",
    "skill_trigger_metric.py",
]
    for f in deleted_files:
        path = os.path.join(eval_dir, f)
        assert not os.path.exists(path), f"文件未删除: {f}"
    print("  OK 11 个已删除指标文件确认不存在")
except Exception as exc:
    print(f"  FAIL 已删除文件检查: {exc}")
    sys.exit(1)

# ── 测试 10: SafetyComplianceMetric 场景过滤 ──────────────────────────────
print("\n[10] SafetyComplianceMetric 场景过滤...")
try:
    from mfgbrain.evaluation.safety_metric import SafetyComplianceMetric
    expected = {"equipment_status", "fault_diagnosis", "quality_analysis", "complex_task"}
    assert SafetyComplianceMetric.APPLICABLE_SCENARIOS == expected, \
        f"APPLICABLE_SCENARIOS 应为 {expected}，实际 {SafetyComplianceMetric.APPLICABLE_SCENARIOS}"
    print("  OK SafetyComplianceMetric 适用于设备/诊断/质量/复杂任务场景")
except Exception as exc:
    print(f"  FAIL SafetyComplianceMetric 场景过滤: {exc}")
    sys.exit(1)

# ── 测试 11: ParameterAccuracyMetric 别名表 ──────────────────────────────
print("\n[11] ParameterAccuracyMetric 别名表...")
try:
    from mfgbrain.evaluation.parameter_accuracy_metric import _score_value
    assert _score_value("temperature", "temp")[1] == "alias"
    assert _score_value("temperature", "温度")[1] == "alias"
    assert _score_value("vibration", "vibration")[1] == "exact"
    assert _score_value("A-03-001", "A-03")[1] == "mismatch"  # 不再用包含匹配
    assert _score_value("85.3", "85.30")[1] == "numeric"  # 数值匹配
    print("  OK 别名表精确匹配生效")
except Exception as exc:
    print(f"  FAIL ParameterAccuracy 别名表: {exc}")
    sys.exit(1)

print("\n" + "=" * 60)
print("  冒烟测试全部通过 — 7 指标体系（严格溯源优化版）")
print("=" * 60)
