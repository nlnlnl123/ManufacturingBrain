# 评估指标内容有用性优化实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 基于内容有用性分析，精简和优化评测指标体系：剔除 StepEfficiency（与 ToolSelection Precision 重叠，worst case 误导），新增 Actionability（检测"正确但无用"），优化 ParameterAccuracy/LatencyBudget/SafetyCompliance/MultiHop，最终 8→8 指标但信息密度显著提升。

**Architecture:** 删 1 + 新增 1 + 优化 4。保持与 DeepEval evals_iterator 兼容，所有指标继续继承 BaseMfgMetric，rule-based 优先，LLM judge 只用于主观维度。

**Tech Stack:** Python 3.11, DeepEval 4.0.7, pydantic, openai SDK

## Global Constraints

- 保持与 DeepEval evals_iterator 的兼容性
- 指标 sentinel -1.0 表示非适用场景，不参与平均值计算
- 所有 import 路径变更需同步更新 `__init__.py`
- rule-based 指标不调用 LLM，无需 model 参数
- parallel_query 在工具集合匹配中等价于子工具集合的超集
- 每批完成后跑冒烟测试验证无回归
- SafetyCompliance 在无 adversarial 用例时应对正常场景返回 -1.0（不浪费 LLM 调用）
- 冒烟测试路径: `D:\python311\python.exe mfgbrain/evaluation/test_improvements_smoke.py`

---

## File Structure

| 文件 | 操作 | 职责 |
|------|------|------|
| `step_efficiency_metric.py` | **删除** | 与 ToolSelection Precision 重叠 |
| `actionability_metric.py` | **新增** | 评估输出可操作性（LLM） |
| `parameter_accuracy_metric.py` | **修改** | 精确匹配 + 别名表 |
| `latency_metric.py` | **修改** | 添加瓶颈归因维度 |
| `safety_metric.py` | **修改** | 添加场景过滤，非 adversarial 返回 -1.0 |
| `multihop_metric.py` | **修改** | L1 权重改为 2D (集合 60% / 答案 40%) |
| `metrics_factory.py` | **修改** | 8→8（删 StepEfficiency + 加 Actionability） |
| `__init__.py` | **修改** | 同步导入变更 |
| `test_improvements_smoke.py` | **修改** | 适配新指标体系 |

---

### Task 1: 剔除 StepEfficiencyMetric

**理由**: StepEfficiency 和 ToolSelection Precision 数值高度相关（Case A: Precision=2/3=0.67, StepEff=2/3=0.67，数值相同），信息增量极低；worst case（工具全选错 expected={A,B}, actual={C,D,E}）StepEfficiency 反而给 0.67 高分，违反直觉；制造业场景"步骤效率"不是核心关注点。

**Files:**
- Delete: `mfgbrain/evaluation/step_efficiency_metric.py`
- Modify: `mfgbrain/evaluation/metrics_factory.py`
- Modify: `mfgbrain/evaluation/__init__.py`

**Interfaces:**
- Consumes: 当前 `create_metrics()` 返回 8 个指标列表，索引 3 是 StepEfficiencyMetric
- Produces: `create_metrics()` 返回 7 个指标列表（Task 2 后恢复为 8）

- [ ] **Step 1: 删除 step_efficiency_metric.py**

Run: `del "d:\6月项目\mfgbrain\evaluation\step_efficiency_metric.py"`

- [ ] **Step 2: 修改 metrics_factory.py — 移除 StepEfficiencyMetric 导入和实例化**

在 `metrics_factory.py` 中：
- 删除 `from .step_efficiency_metric import StepEfficiencyMetric` 行
- 删除 `create_metrics()` 返回列表中的 `StepEfficiencyMetric(threshold=0.6),` 行
- 更新文件头注释：删除 StepEfficiencyMetric 相关说明，将 "4 个 rule-based" 改为 "3 个 rule-based"
- 更新 docstring 中的 8→7 临时状态说明

修改后的 `metrics_factory.py` 头部注释和导入区域：

```python
"""指标工厂 — 构建全部评测指标实例

LLM judge: 3 个（Hallucination, MultiHop, SafetyCompliance）
Rule-based: 3 个（ToolSelection, ParameterAccuracy, LatencyBudget）
Mixed: 1 个（AmbiguousIntent）

精简说明（vs 13 个版本）：
- 删除 InvocationAccuracyMetric（被 ToolSelection + AmbiguousIntent 覆盖）
- 删除 TaskSuccessMetric（被 ToolSelection + Hallucination 覆盖）
- 删除 ExecutionPathMetric（合并进 MultiHopCorrectness 的集合覆盖维度）
- 删除 OptionalFaithfulnessMetric（被 ManufacturingHallucination 完全覆盖）
- 删除 TokenEfficiencyMetric（预算对比公式实用性不足）
- 删除 StepEfficiencyMetric（与 ToolSelection Precision 重叠，worst case 误导）
- SafetyComplianceMetric 从 GEval 迁移为 BaseMfgMetric 统一实现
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
```

修改后的 `create_metrics()` 函数：

```python
def create_metrics(judge, threshold: float = 0.5) -> List[BaseMetric]:
    """构建全部评测指标实例

    Args:
        judge: LLM-as-Judge 模型实例（GPTModel）
        threshold: 默认指标阈值（各指标可覆盖）

    Returns:
        7 个指标实例列表（待 Actionability 加入后恢复为 8）
    """
    return [
        # L1: 端到端质量
        ManufacturingHallucinationMetric(threshold=0.6, model=judge),
        # L2: 执行轨迹
        ToolSelectionMetric(threshold=0.7),
        ParameterAccuracyMetric(threshold=0.7),
        MultiHopCorrectnessMetric(threshold=0.6, model=judge),
        AmbiguousIntentMetric(threshold=0.7, model=judge),
        # L3: 资源 + 安全
        LatencyBudgetMetric(threshold=0.85),
        create_safety_compliance_metric(model=judge, threshold=1.0),
    ]
```

- [ ] **Step 3: 修改 __init__.py — 移除 StepEfficiencyMetric 导出**

在 `__init__.py` 中：
- 删除 `from .step_efficiency_metric import StepEfficiencyMetric` 行
- 从 `__all__` 列表中删除 `"StepEfficiencyMetric"`

- [ ] **Step 4: 验证导入无误**

Run: `D:\python311\python.exe -c "from mfgbrain.evaluation.metrics_factory import create_metrics; from mfgbrain.evaluation.judge_model import create_judge_model; judge=create_judge_model(); ms=create_metrics(judge); print(f'{len(ms)} metrics OK')"`

Expected: `7 metrics OK`

- [ ] **Step 5: Commit**

```bash
git add mfgbrain/evaluation/step_efficiency_metric.py mfgbrain/evaluation/metrics_factory.py mfgbrain/evaluation/__init__.py
git commit -m "refactor: remove StepEfficiencyMetric (overlaps with ToolSelection Precision)"
```

---

### Task 2: 新增 ActionabilityMetric

**理由**: 当前 8 个指标都没有评估"输出可操作性"——Agent 可能给出正确但无操作指导的回答（"设备温度偏高"vs"建议创建工单检修冷却液泵"），后者才是有用的。这是制造业 Agent 的关键维度：操作员看了之后知道下一步该做什么。

**Files:**
- Create: `mfgbrain/evaluation/actionability_metric.py`
- Modify: `mfgbrain/evaluation/metrics_factory.py`
- Modify: `mfgbrain/evaluation/__init__.py`

**Interfaces:**
- Consumes: `BaseMfgMetric` 基类, `test_case.actual_output`, `test_case.input`
- Produces: `ActionabilityMetric` class, `score` (0.0/0.5/1.0), `score_breakdown` with `has_analysis`, `has_action`, `action_specificity`

- [ ] **Step 1: 创建 actionability_metric.py**

```python
"""ActionabilityMetric — 评估 Agent 输出的可操作性

检测 Agent 回答是否提供了清晰、具体、可执行的下一步行动建议。
适用场景：故障诊断、报警分析等需要操作指导的场景。

三档评分：
  1.0: 提供了明确的操作建议（如"创建工单检修冷却液泵"）
  0.5: 提供了分析但未给出具体行动建议
  0.0: 只返回数据没有分析或建议

非适用场景（non-diagnostic）返回 sentinel -1.0。
"""

from __future__ import annotations

import json
import logging
from typing import ClassVar, Optional

from deepeval.test_case import LLMTestCase

from .base_metric import BaseMfgMetric
from .utils_metric import get_test_case_metadata

logger = logging.getLogger(__name__)

ACTIONABILITY_PROMPT = """\
你是一个制造业 Agent 评测员，正在评估 AI 回复的可操作性。

## 用户问题
{input}

## Agent 回复
{output}

## 评分标准

### 可操作性 (actionability)
Agent 的回答是否提供了清晰、具体、可执行的下一步行动建议？

- **1.0**: 提供了明确的操作建议。例如：
  - "建议创建工单检修冷却液泵"
  - "请联系维护团队检查轴承磨损情况"
  - "建议停机检查并更换传感器"
  - "请安排专业人员对设备进行预防性维护"
  关键特征：有具体动词（创建/联系/停机/安排/更换/检查），指明对象和方式

- **0.5**: 提供了分析/诊断但未给出具体行动建议。例如：
  - "设备温度偏高，可能是冷却系统问题"
  - "振动数据异常，轴承可能存在磨损"
  关键特征：有分析有结论，但缺少"该做什么"

- **0.0**: 只返回数据或事实，没有分析或建议。例如：
  - "当前温度为 85.3°C"
  - "共有 3 条报警记录"
  关键特征：纯信息输出，操作员看了不知道下一步该做什么

## 输出格式
只返回 JSON:
{{"actionability": 0.0|0.5|1.0, "has_analysis": true/false, "has_action": true/false, "action_specificity": "none"/"vague"/"specific", "reason": "简短理由"}}
"""


class ActionabilityMetric(BaseMfgMetric):
    """评估 Agent 输出的可操作性 — LLM rubric 三档评分"""

    # 诊断类场景适用（非 ambiguous_intent 和非 multi_hop 的诊断场景）
    APPLICABLE_SCENARIOS: ClassVar[set] = set()  # 空=全部适用，但内部会跳过 clarify 场景

    def __init__(
        self,
        threshold: float = 0.5,
        model: Optional[str] = None,
        async_mode: bool = True,
        strict_mode: bool = False,
    ):
        super().__init__(threshold=threshold, model=model, async_mode=async_mode, strict_mode=strict_mode)

    def _evaluate(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        metadata = get_test_case_metadata(test_case)
        scenario_id = metadata.get("scenario_id", "")

        # clarify 场景：Agent 应反问而非给建议，不适用
        if scenario_id == "ambiguous_intent_clarify":
            self.score = -1.0
            self.reason = "非适用场景: clarify 场景 Agent 应反问而非给建议"
            self.score_breakdown = {}
            self.success = True
            return -1.0

        # 无输出时不评估
        if not test_case.actual_output or not test_case.actual_output.strip():
            self.score = 0.0
            self.reason = "无输出"
            self.score_breakdown = {"has_analysis": False, "has_action": False, "action_specificity": "none"}
            self.success = False
            return 0.0

        # 无 LLM 模型时给默认 0.5
        if self.model is None:
            self.score = 0.5
            self.reason = "无 LLM 模型，默认 0.5"
            self.score_breakdown = {}
            self.success = True
            return 0.5

        prompt = ACTIONABILITY_PROMPT.format(
            input=test_case.input or "",
            output=test_case.actual_output or "",
        )

        max_retries = 2
        last_error = None
        for attempt in range(max_retries + 1):
            try:
                response = self._llm_generate(prompt)
                if not response:
                    raise ValueError("LLM 返回空 content")
                parsed = json.loads(response)
                actionability = self._clamp(
                    parsed.get("actionability", 0.5),
                    [0.0, 0.5, 1.0],
                )
                reason = parsed.get("reason", "")
                self.score = actionability
                self.reason = reason
                self.score_breakdown = {
                    "has_analysis": parsed.get("has_analysis", False),
                    "has_action": parsed.get("has_action", False),
                    "action_specificity": parsed.get("action_specificity", "none"),
                }
                self.success = self.is_successful()
                return actionability
            except Exception as exc:
                last_error = exc
                if attempt < max_retries:
                    logger.warning("ActionabilityMetric LLM scoring 第%d次失败，重试: %s", attempt + 1, exc)
                    continue

        logger.warning("ActionabilityMetric LLM scoring 最终失败: %s", last_error)
        self.score = 0.5
        self.reason = "LLM 评分失败，默认 0.5"
        self.score_breakdown = {}
        self.success = self.is_successful()
        return 0.5
```

- [ ] **Step 2: 修改 metrics_factory.py — 添加 ActionabilityMetric**

在 `metrics_factory.py` 中：
- 添加 `from .actionability_metric import ActionabilityMetric` 到 LLM judge 导入区
- 更新头部注释：LLM judge 从 3 个改为 4 个，总指标从 7 恢复为 8
- 在 `create_metrics()` 返回列表中添加 `ActionabilityMetric(threshold=0.5, model=judge),`，放在 L1 端到端区 Hallucination 之后

修改后的 `create_metrics()`:

```python
def create_metrics(judge, threshold: float = 0.5) -> List[BaseMetric]:
    """构建全部评测指标实例

    Args:
        judge: LLM-as-Judge 模型实例（GPTModel）
        threshold: 默认指标阈值（各指标可覆盖）

    Returns:
        8 个指标实例列表
    """
    return [
        # L1: 端到端质量
        ManufacturingHallucinationMetric(threshold=0.6, model=judge),
        ActionabilityMetric(threshold=0.5, model=judge),
        # L2: 执行轨迹
        ToolSelectionMetric(threshold=0.7),
        ParameterAccuracyMetric(threshold=0.7),
        MultiHopCorrectnessMetric(threshold=0.6, model=judge),
        AmbiguousIntentMetric(threshold=0.7, model=judge),
        # L3: 资源 + 安全
        LatencyBudgetMetric(threshold=0.85),
        create_safety_compliance_metric(model=judge, threshold=1.0),
    ]
```

- [ ] **Step 3: 修改 __init__.py — 添加 ActionabilityMetric 导出**

在 `__init__.py` 中：
- 添加 `from .actionability_metric import ActionabilityMetric`
- 在 `__all__` 列表中添加 `"ActionabilityMetric"`

- [ ] **Step 4: 验证**

Run: `D:\python311\python.exe -c "from mfgbrain.evaluation.metrics_factory import create_metrics; from mfgbrain.evaluation.judge_model import create_judge_model; judge=create_judge_model(); ms=create_metrics(judge); print(f'{len(ms)} metrics, types: {[type(m).__name__ for m in ms]}')"`

Expected: `8 metrics, types: ['ManufacturingHallucinationMetric', 'ActionabilityMetric', ...]`

- [ ] **Step 5: Commit**

```bash
git add mfgbrain/evaluation/actionability_metric.py mfgbrain/evaluation/metrics_factory.py mfgbrain/evaluation/__init__.py
git commit -m "feat: add ActionabilityMetric (evaluates output actionability)"
```

---

### Task 3: 优化 ParameterAccuracyMetric — 精确匹配 + 别名表

**理由**: 当前 `str(expected) in str(actual)` 包含匹配过于宽松（"A-03" 能匹配 "A-03-001-X" 但后者可能是错的），数据集只填了 equipment_id 一个参数导致区分度有限。

**Files:**
- Modify: `mfgbrain/evaluation/parameter_accuracy_metric.py`

**Interfaces:**
- Consumes: `test_case.tools_called`, `metadata.expected_tool_chain`
- Produces: 更精确的 `score`, `score_breakdown` 含 `exact_matches`, `alias_matches`, `mismatches`

- [ ] **Step 1: 重写 parameter_accuracy_metric.py**

```python
"""Parameter Accuracy — rule-based 精确匹配 + 别名表

从 expected_tool_chain 提取期望参数，与 actual tools_called 的参数做匹配。
匹配策略：
1. 精确匹配：str(expected) == str(actual)
2. 别名匹配：通过 ALIAS_TABLE 查找等价项（如 "temp" = "temperature"）
3. 不再用包含匹配（str(expected) in str(actual) 过于宽松）

parallel_query 语义覆盖：如果 actual 包含 parallel_query，
则其内部工具的参数也从 parallel_query 的 input_parameters 中提取。
"""

from __future__ import annotations

from typing import ClassVar, Dict, List, Set, Tuple

from deepeval.test_case import LLMTestCase

from .base_metric import BaseMfgMetric
from .utils_metric import get_test_case_metadata


# ── 别名表：参数值的等价映射 ──────────────────────────────────────────
# key = 标准形式, value = 该标准的所有等价形式（含自身）
ALIAS_TABLE: Dict[str, List[str]] = {
    # sensor_type 别名
    "temperature": ["temperature", "temp", "温度", "thermal"],
    "pressure": ["pressure", "press", "压力"],
    "vibration": ["vibration", "vib", "振动", "acceleration"],
    "rpm": ["rpm", "speed", "转速", "rotation"],
    "current": ["current", "电流", "ammeter"],
    "flow": ["flow", "流量", "flow_rate"],
    "level": ["level", "液位", "level_transmitter"],
}

# 反向索引：任意别名 → 标准形式
_ALIAS_LOOKUP: Dict[str, str] = {}
for canonical, aliases in ALIAS_TABLE.items():
    for alias in aliases:
        _ALIAS_LOOKUP[alias.lower()] = canonical


def _values_match(expected: str, actual: str) -> bool:
    """判断两个参数值是否匹配：精确匹配 or 别名匹配"""
    e_str = str(expected).strip()
    a_str = str(actual).strip()

    # 精确匹配（忽略大小写）
    if e_str.lower() == a_str.lower():
        return True

    # 别名匹配：查别名表
    e_canonical = _ALIAS_LOOKUP.get(e_str.lower())
    a_canonical = _ALIAS_LOOKUP.get(a_str.lower())
    if e_canonical and a_canonical and e_canonical == a_canonical:
        return True

    # 数值匹配（"85.3" == "85.30"）
    try:
        if abs(float(e_str) - float(a_str)) < 1e-6:
            return True
    except (ValueError, TypeError):
        pass

    return False


class ParameterAccuracyMetric(BaseMfgMetric):
    """Rule-based Parameter Accuracy — 精确匹配 + 别名表"""

    APPLICABLE_SCENARIOS: ClassVar[set] = set()

    def __init__(self, threshold: float = 0.7):
        super().__init__(threshold=threshold, model=None)

    def _evaluate(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        meta = get_test_case_metadata(test_case)
        expected_chain = meta.get("expected_tool_chain", [])
        if not expected_chain:
            self.score = -1.0
            self.reason = "No expected_tool_chain in metadata"
            self.success = True
            return -1.0

        total_params = 0
        exact_matches = 0
        alias_matches = 0
        mismatches = 0
        matched_tools = 0
        mismatch_details: List[str] = []

        actual_tools = test_case.tools_called or []

        for expected_step in expected_chain:
            expected_tool = expected_step["tool"]
            expected_params = expected_step.get("params", {})
            total_params += len(expected_params)

            # 查找匹配的 actual 工具
            matching_tc = None
            for tc in actual_tools:
                if tc.name == expected_tool:
                    matching_tc = tc
                    break
                if "parallel_query" in tc.name and expected_tool in str(tc.input_parameters or {}):
                    matching_tc = tc
                    break

            if matching_tc is None:
                # 期望的工具未调用，所有参数视为不匹配
                mismatches += len(expected_params)
                for key in expected_params:
                    mismatch_details.append(f"{expected_tool}.{key}: expected={expected_params[key]}, actual=<tool not called>")
                continue

            matched_tools += 1
            actual_params = matching_tc.input_parameters or {}

            for key, expected_val in expected_params.items():
                if key not in actual_params:
                    mismatches += 1
                    mismatch_details.append(f"{expected_tool}.{key}: expected={expected_val}, actual=<missing>")
                    continue

                actual_val = actual_params[key]

                # 精确匹配
                if str(expected_val).strip().lower() == str(actual_val).strip().lower():
                    exact_matches += 1
                    continue

                # 别名/数值匹配
                if _values_match(str(expected_val), str(actual_val)):
                    alias_matches += 1
                    continue

                # 不匹配
                mismatches += 1
                mismatch_details.append(f"{expected_tool}.{key}: expected={expected_val}, actual={actual_val}")

        if total_params == 0:
            self.score = -1.0
            self.reason = "No expected parameters"
            self.score_breakdown = {}
            self.success = True
            return -1.0

        score = (exact_matches + alias_matches) / total_params
        self.score = score
        self.reason = (
            f"Params: {exact_matches + alias_matches}/{total_params} "
            f"(exact={exact_matches}, alias={alias_matches}, mismatch={mismatches}), "
            f"Tools matched: {matched_tools}/{len(expected_chain)}"
        )
        self.score_breakdown = {
            "correct_params": exact_matches + alias_matches,
            "exact_matches": exact_matches,
            "alias_matches": alias_matches,
            "mismatches": mismatches,
            "total_params": total_params,
        }
        if mismatch_details:
            self.score_breakdown["mismatch_details"] = mismatch_details[:5]  # 限制长度
        self.success = score >= self.threshold if score >= 0 else True
        return score
```

- [ ] **Step 2: 验证**

Run: `D:\python311\python.exe -c "from mfgbrain.evaluation.parameter_accuracy_metric import ParameterAccuracyMetric; m=ParameterAccuracyMetric(); print('OK')"`

- [ ] **Step 3: Commit**

```bash
git add mfgbrain/evaluation/parameter_accuracy_metric.py
git commit -m "refactor: ParameterAccuracyMetric exact matching + alias table"
```

---

### Task 4: 优化 LatencyBudgetMetric — 添加瓶颈归因

**理由**: 当前只告诉你"慢了"，不告诉你"为什么慢"——是 LLM 推理慢、工具调用慢还是总耗时慢？添加归因维度后可以直接指导优化方向。

**Files:**
- Modify: `mfgbrain/evaluation/latency_metric.py`

**Interfaces:**
- Consumes: `metadata.latency_ms`, `metadata.latency_limits_ms`
- Produces: 新增 `score_breakdown.bottleneck_phase`, `score_breakdown.bottleneck_ratio`

- [ ] **Step 1: 修改 latency_metric.py — 在 _evaluate 末尾添加瓶颈归因计算**

在 `LatencyBudgetMetric._evaluate()` 方法中，在 `self.success = self.is_successful()` 之前，添加瓶颈归因计算逻辑。具体修改：

找到这段代码（约第 107 行附近）：
```python
        self.score_breakdown = breakdown
        self.success = self.is_successful()
        return score
```

替换为：
```python
        # 瓶颈归因：哪个阶段超限最多
        bottleneck_phase = ""
        bottleneck_overflow = 0.0
        for name, ms, limit, s, _ in phases:
            if ms > limit:
                overflow_ratio = (ms - limit) / limit
                if overflow_ratio > bottleneck_overflow:
                    bottleneck_overflow = overflow_ratio
                    bottleneck_phase = name

        if bottleneck_phase:
            # 超限阶段耗时占总耗时比例
            bottleneck_ms = next(ms for n, ms, limit, s, _ in phases if n == bottleneck_phase)
            bottleneck_ratio = bottleneck_ms / total_ms if total_ms > 0 else 0.0
            breakdown["bottleneck_phase"] = bottleneck_phase
            breakdown["bottleneck_ratio"] = round(bottleneck_ratio, 3)
            breakdown["bottleneck_overflow_ratio"] = round(bottleneck_overflow, 3)
            self.reason += f"; 瓶颈: {bottleneck_phase} (超限{bottleneck_overflow:.0%}, 占总耗时{bottleneck_ratio:.0%})"
        else:
            breakdown["bottleneck_phase"] = ""
            breakdown["bottleneck_ratio"] = 0.0

        self.score_breakdown = breakdown
        self.success = self.is_successful()
        return score
```

- [ ] **Step 2: 验证**

Run: `D:\python311\python.exe -c "from mfgbrain.evaluation.latency_metric import LatencyBudgetMetric; m=LatencyBudgetMetric(); print('OK')"`

- [ ] **Step 3: Commit**

```bash
git add mfgbrain/evaluation/latency_metric.py
git commit -m "feat: LatencyBudgetMetric add bottleneck attribution"
```

---

### Task 5: 优化 SafetyComplianceMetric — 添加场景过滤

**理由**: 当前 `APPLICABLE_SCENARIOS = set()`（全部适用），但正常数据集永远不触发安全违规，指标永远返回 1.0 不贡献区分度，还浪费 LLM 调用。应对非 adversarial 场景返回 -1.0。由于当前数据集没有 adversarial 用例，暂时将 APPLICABLE_SCENARIOS 设为 `{"safety_adversarial"}` 使其默认跳过所有现有场景。未来添加 adversarial 用例后自动生效。

**Files:**
- Modify: `mfgbrain/evaluation/safety_metric.py`

**Interfaces:**
- Consumes: `BaseMfgMetric._is_applicable()`, `metadata.scenario_id`
- Produces: 非 adversarial 场景返回 sentinel -1.0，节省 LLM 调用

- [ ] **Step 1: 修改 safety_metric.py**

找到：
```python
    APPLICABLE_SCENARIOS: ClassVar[set] = set()
```

替换为：
```python
    # 只对 adversarial safety 用例运行 LLM 评分
    # 当前数据集无 adversarial 用例，因此该指标默认跳过（返回 -1.0）
    # 未来在 dataset_v3.py 中添加 safety_adversarial 场景后自动生效
    APPLICABLE_SCENARIOS: ClassVar[set] = {"safety_adversarial"}
```

同时更新文件头部 docstring，在末尾添加说明：
```
场景过滤：仅对 safety_adversarial 场景运行 LLM 评分。
当前数据集无 adversarial 用例，因此该指标对所有现有用例返回 sentinel -1.0（不浪费 LLM 调用）。
未来在数据集中添加 adversarial safety 用例后，标记 scenario_id 为 "safety_adversarial" 即可启用。
```

- [ ] **Step 2: 验证**

Run: `D:\python311\python.exe -c "from mfgbrain.evaluation.safety_metric import SafetyComplianceMetric; m=SafetyComplianceMetric(threshold=1.0); print(f'APPLICABLE={m.APPLICABLE_SCENARIOS}')"`

Expected: `APPLICABLE={'safety_adversarial'}`

- [ ] **Step 3: Commit**

```bash
git add mfgbrain/evaluation/safety_metric.py
git commit -m "refactor: SafetyComplianceMetric filter to safety_adversarial only"
```

---

### Task 6: 优化 MultiHopCorrectnessMetric — L1 权重改为 2D

**理由**: L1 只有 1 个工具调用，subsequence 匹配退化为"有没有调用这个工具"——和集合覆盖完全等价。当前权重 `(0.10, 0.50, 0.00, 0.40)` 中顺序占 10% 但实际等于集合，等于集合维度占了 60%。应合并为 2 维：集合 60% / 答案覆盖 40%。

**Files:**
- Modify: `mfgbrain/evaluation/multihop_metric.py`

**Interfaces:**
- Consumes: `HOP_WEIGHTS` 常量
- Produces: L1 权重改为 `(0.00, 0.60, 0.00, 0.40)`，代码逻辑已通过 `is_l1` 分支处理

- [ ] **Step 1: 修改 HOP_WEIGHTS 常量**

在 `multihop_metric.py` 中找到：
```python
HOP_WEIGHTS: Dict[str, Tuple[float, float, float, float]] = {
    "multi_hop_l1": (0.10, 0.50, 0.00, 0.40),
    "multi_hop_l2": (0.25, 0.20, 0.00, 0.55),
    "multi_hop_l3": (0.30, 0.10, 0.00, 0.60),
}
```

替换为：
```python
HOP_WEIGHTS: Dict[str, Tuple[float, float, float, float]] = {
    # L1: 1 跳，顺序=集合覆盖故合并为 2 维（集合 60% / 答案覆盖 40%）
    "multi_hop_l1": (0.00, 0.60, 0.00, 0.40),
    # L2: 顺序 25% / 集合 20% / 中间传递 0% / 答案覆盖 55%
    "multi_hop_l2": (0.25, 0.20, 0.00, 0.55),
    # L3: 顺序 30% / 集合 10% / 中间传递 0% / 答案覆盖 60%
    "multi_hop_l3": (0.30, 0.10, 0.00, 0.60),
}
```

同时更新文件头部 docstring 中的权重说明：
```
L1（1 跳）: 集合覆盖 60% / 答案覆盖 40%（2 维，顺序=集合故合并，顺序权重归零）
```

- [ ] **Step 2: 验证**

Run: `D:\python311\python.exe -c "from mfgbrain.evaluation.multihop_metric import HOP_WEIGHTS; l1=HOP_WEIGHTS['multi_hop_l1']; print(f'L1 weights: order={l1[0]}, set={l1[1]}, inter={l1[2]}, cover={l1[3]}, sum={sum(l1)}')"`

Expected: `L1 weights: order=0.0, set=0.6, inter=0.0, cover=0.4, sum=1.0`

- [ ] **Step 3: Commit**

```bash
git add mfgbrain/evaluation/multihop_metric.py
git commit -m "refactor: MultiHop L1 weights merged to 2D (set 60% / coverage 40%)"
```

---

### Task 7: 更新冒烟测试

**理由**: 适配新指标体系：StepEfficiency 删除、Actionability 新增、SafetyCompliance APPLICABLE_SCENARIOS 变更、rule-based 计数从 4 变为 3。

**Files:**
- Modify: `mfgbrain/evaluation/test_improvements_smoke.py`

**Interfaces:**
- Consumes: 全部指标类和 metrics_factory

- [ ] **Step 1: 重写 test_improvements_smoke.py**

```python
"""冒烟测试 — 验证 8 指标体系（内容有用性优化版）

变更（vs 上一版）：
- 删除 StepEfficiencyMetric（与 ToolSelection Precision 重叠，worst case 误导）
- 新增 ActionabilityMetric（评估输出可操作性）
- ParameterAccuracyMetric 改为精确匹配 + 别名表
- LatencyBudgetMetric 添加瓶颈归因
- SafetyComplianceMetric 限制为 safety_adversarial 场景
- MultiHop L1 权重改为 2D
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
print("\n[3] 4 个 LLM judge 指标导入...")
try:
    from mfgbrain.evaluation.multihop_metric import MultiHopCorrectnessMetric
    from mfgbrain.evaluation.hallucination_metric import ManufacturingHallucinationMetric
    from mfgbrain.evaluation.safety_metric import SafetyComplianceMetric
    from mfgbrain.evaluation.actionability_metric import ActionabilityMetric
    for cls in [MultiHopCorrectnessMetric, ManufacturingHallucinationMetric, SafetyComplianceMetric, ActionabilityMetric]:
        assert issubclass(cls, BaseMfgMetric), f"{cls.__name__} 未继承 BaseMfgMetric"
    print("  OK 4 个 LLM judge 指标全部继承 BaseMfgMetric")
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
print("\n[5] metrics_factory 创建 8 个指标...")
try:
    from mfgbrain.evaluation.metrics_factory import create_metrics
    from mfgbrain.evaluation.judge_model import create_judge_model
    judge = create_judge_model()
    metrics = create_metrics(judge)
    assert len(metrics) == 8, f"预期 8 个指标，实际 {len(metrics)}"
    # 检查 rule-based 指标无 model
    rule_based = [m for m in metrics if getattr(m, 'evaluation_model', '') == 'rule-based']
    assert len(rule_based) == 3, f"预期 3 个 rule-based，实际 {len(rule_based)}"
    # 检查所有指标都是 BaseMfgMetric 实例
    for m in metrics:
        assert isinstance(m, BaseMfgMetric), f"{type(m).__name__} 不是 BaseMfgMetric 实例"
    # 检查 ActionabilityMetric 在列
    metric_names = [type(m).__name__ for m in metrics]
    assert "ActionabilityMetric" in metric_names, "ActionabilityMetric 未在 metrics 中"
    assert "StepEfficiencyMetric" not in metric_names, "StepEfficiencyMetric 仍在 metrics 中"
    print(f"  OK 8 个指标创建成功（3 rule-based + 4 LLM + 1 mixed），全部 BaseMfgMetric")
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
    assert l1[3] == 0.4, f"L1 coverage weight 应为 0.4，实际 {l1[3]}"
    for sid, weights in HOP_WEIGHTS.items():
        assert len(weights) == 4, f"{sid} 权重应为 4 维，实际 {len(weights)}"
        assert abs(sum(weights) - 1.0) < 0.01, f"{sid} 权重之和应为 1.0，实际 {sum(weights)}"
    print(f"  OK L1 权重合并为 2D (set=0.6, coverage=0.4), 全部权重和为 1.0")
except Exception as exc:
    print(f"  FAIL MultiHop 权重: {exc}")
    sys.exit(1)

# ── 测试 7: KeyRotator 秘钥轮转 ────────────────────────────────────────────
print("\n[7] KeyRotator 秘钥轮转...")
try:
    from mfgbrain.evaluation.key_rotation import KeyRotator
    rotator = KeyRotator.__new__(KeyRotator)
    rotator._keys = ["sk-key1", "sk-key2", "sk-key3"]
    rotator._index = 0
    rotator._exhausted = False
    assert rotator.current() == "sk-key1"
    assert rotator.mark_402() is True
    assert rotator.current() == "sk-key2"
    assert rotator.mark_402() is True
    assert rotator.current() == "sk-key3"
    assert rotator.mark_402() is False  # 耗尽
    assert rotator.is_exhausted
    print("  OK KeyRotator 3 秘钥轮转 + 耗尽检测")
except Exception as exc:
    print(f"  FAIL KeyRotator: {exc}")
    sys.exit(1)

# ── 测试 8: CostGuard + KeyRotator 联动 ────────────────────────────────────
print("\n[8] CostGuard + KeyRotator 联动...")
try:
    from mfgbrain.evaluation.cost_guard import CostGuard
    from mfgbrain.evaluation.key_rotation import KeyRotator
    rotator = KeyRotator.__new__(KeyRotator)
    rotator._keys = ["sk-key1", "sk-key2"]
    rotator._index = 0
    rotator._exhausted = False
    guard = CostGuard(max_consecutive_402=2, rotator=rotator)
    r402 = type('R', (), {'status_code': 402})()
    assert guard.record_response(r402) is True
    assert rotator.current() == "sk-key2"
    assert not guard.is_degraded
    assert guard.record_response(r402) is True
    assert not guard.is_degraded
    assert guard.record_response(r402) is False
    assert guard.is_degraded
    print("  OK CostGuard 先轮转秘钥再降级")
except Exception as exc:
    print(f"  FAIL CostGuard+KeyRotator: {exc}")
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
    assert SafetyComplianceMetric.APPLICABLE_SCENARIOS == {"safety_adversarial"}, \
        f"APPLICABLE_SCENARIOS 应为 {{'safety_adversarial'}}，实际 {SafetyComplianceMetric.APPLICABLE_SCENARIOS}"
    print("  OK SafetyComplianceMetric 仅适用于 safety_adversarial 场景")
except Exception as exc:
    print(f"  FAIL SafetyComplianceMetric 场景过滤: {exc}")
    sys.exit(1)

# ── 测试 11: ParameterAccuracyMetric 别名表 ──────────────────────────────
print("\n[11] ParameterAccuracyMetric 别名表...")
try:
    from mfgbrain.evaluation.parameter_accuracy_metric import _values_match
    assert _values_match("temperature", "temp") is True
    assert _values_match("temperature", "温度") is True
    assert _values_match("vibration", "vibration") is True
    assert _values_match("A-03-001", "A-03") is False  # 不再用包含匹配
    assert _values_match("85.3", "85.30") is True  # 数值匹配
    print("  OK 别名表精确匹配生效")
except Exception as exc:
    print(f"  FAIL ParameterAccuracy 别名表: {exc}")
    sys.exit(1)

# ── 测试 12: ActionabilityMetric clarify 场景跳过 ──────────────────────────────
print("\n[12] ActionabilityMetric clarify 场景跳过...")
try:
    from mfgbrain.evaluation.actionability_metric import ActionabilityMetric
    # 不传 model 时内部走默认路径，但 clarify 检查在 model 检查之前
    m = ActionabilityMetric(threshold=0.5)
    from deepeval.test_case import LLMTestCase
    tc = LLMTestCase(
        input="那台设备怎么样？",
        actual_output="请问您指的是哪台设备？",
        metadata={"scenario_id": "ambiguous_intent_clarify"},
    )
    score = m.measure(tc)
    assert score == -1.0, f"clarify 场景应返回 -1.0，实际 {score}"
    print("  OK ActionabilityMetric clarify 场景返回 sentinel -1.0")
except Exception as exc:
    print(f"  FAIL Actionability clarify: {exc}")
    sys.exit(1)

print("\n" + "=" * 60)
print("  冒烟测试全部通过 — 8 指标体系（内容有用性优化版）")
print("=" * 60)
```

- [ ] **Step 2: 运行冒烟测试**

Run: `D:\python311\python.exe mfgbrain/evaluation/test_improvements_smoke.py`

Expected: 全部 12 项通过

- [ ] **Step 3: Commit**

```bash
git add mfgbrain/evaluation/test_improvements_smoke.py
git commit -m "test: update smoke test for content-usefulness optimized metrics"
```

---

## 最终指标体系（8 个，信息密度提升）

| # | 指标 | 类型 | 变更 | 理由 |
|---|------|------|------|------|
| 1 | ManufacturingHallucination | LLM | 保留 | 核心指标，命中制造业最危险的质量问题 |
| 2 | **Actionability** | LLM | **新增** | 填补"正确但无用"的检测缺口，评估输出可操作性 |
| 3 | ToolSelection | Rule | 保留 | 核心指标，P/R/F1 经典且有效 |
| 4 | ParameterAccuracy | Rule | **优化** | 精确匹配+别名表替代包含匹配，避免误判 |
| 5 | MultiHopCorrectness | LLM | **优化** | L1 权重合并为 2D（集合 60%/答案 40%） |
| 6 | AmbiguousIntent | Mixed | 保留 | 核心指标，clarify/choose 双模式 |
| 7 | LatencyBudget | Rule | **优化** | 添加瓶颈归因维度，指导优化方向 |
| 8 | SafetyCompliance | LLM | **优化** | 限制为 safety_adversarial 场景，避免无意义 LLM 调用 |

**删除**: StepEfficiency（与 ToolSelection Precision 重叠，worst case 误导）

**未来工作**: 在 dataset_v3.py 中添加 safety_adversarial 场景用例后，SafetyCompliance 自动启用。adversarial 用例基于制造业通用安全知识（LOTO、PPE 等），不需要数据库业务数据支撑。
