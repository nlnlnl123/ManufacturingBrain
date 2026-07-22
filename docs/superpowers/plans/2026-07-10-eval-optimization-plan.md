# 评估系统全面优化实施计划 v2

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 代码重构（BaseMfgMetric + runner 拆分 + CostGuard + 熔断）+ 指标科学化（LLM judge 9→4，新增 5 个 rule-based）+ 运行稳定性 + 数据集 bug 修复

**Architecture:** 提取 BaseMfgMetric 基类；拆分 runner.py；7 个旧 LLM 指标替换为 rule-based；保留 4 个 LLM 指标 + 1 mixed 指标；新增 Token Efficiency + Invocation Accuracy

**Tech Stack:** Python 3.11, DeepEval 4.0.7, pydantic, openai SDK

## Global Constraints

- 保持与 DeepEval evals_iterator 的兼容性
- 指标 sentinel -1.0 表示非适用场景，不参与平均值计算
- ReasoningGPTModel 必须保留 uges 标签清理和 JSON 修复逻辑
- 所有 import 路径变更需同步更新 `__init__.py`
- rule-based 指标不调用 LLM，无需 model 参数
- parallel_query 在工具集合匹配中等价于子工具集合的超集
- 每批完成后跑冒烟测试验证无回归

---

## Task 1: 新增 BaseMfgMetric 基类

**Files:**
- Create: `mfgbrain/evaluation/base_metric.py`

**Interfaces:**
- Produces: `BaseMfgMetric` class

- [ ] **Step 1: 创建 base_metric.py**

```python
"""BaseMfgMetric — 制造业评估指标基类

消除重复模式：sentinel、a_measure 代理、is_successful、_clamp、LLM 调用/清理。
支持 rule-based（无需 model）和 LLM-based（需 model）两种子类。
"""

from __future__ import annotations

import json
import logging
import re
from typing import ClassVar, List, Optional

from deepeval.metrics import BaseMetric
from deepeval.metrics.utils import initialize_model
from deepeval.test_case import LLMTestCase
from deepeval.utils import get_or_create_event_loop

from .utils_metric import get_test_case_metadata

logger = logging.getLogger(__name__)


class BaseMfgMetric(BaseMetric):
    """制造业评估指标基类"""

    APPLICABLE_SCENARIOS: ClassVar[set] = set()  # 空=全部适用

    def __init__(self, threshold: float = 0.5, model: Optional[str] = None,
                 async_mode: bool = True, strict_mode: bool = False):
        self.threshold = threshold
        self.async_mode = async_mode
        self.strict_mode = strict_mode
        if model:
            self.model, self.using_native_model = initialize_model(model)
            self.evaluation_model = self.model.get_model_name()
        else:
            self.model = None
            self.using_native_model = False
            self.evaluation_model = "rule-based"

    def _is_applicable(self, test_case: LLMTestCase) -> bool:
        if not self.APPLICABLE_SCENARIOS:
            return True
        meta = get_test_case_metadata(test_case)
        return meta.get("scenario_id", "") in self.APPLICABLE_SCENARIOS

    def measure(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        if not self._is_applicable(test_case):
            meta = get_test_case_metadata(test_case)
            self.score = -1.0
            self.reason = f"Non-applicable scenario: {meta.get('scenario_id', 'unknown')}"
            self.score_breakdown = {}
            self.success = True
            return -1.0
        return self._evaluate(test_case, *args, **kwargs)

    def _evaluate(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        raise NotImplementedError

    async def a_measure(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        loop = get_or_create_event_loop()
        return await loop.run_in_executor(None, lambda: self.measure(test_case, *args, **kwargs))

    def is_successful(self) -> bool:
        if self.score is None:
            return False
        if self.score < 0:
            return True  # sentinel 不算失败
        return self.score >= self.threshold

    @staticmethod
    def _clamp(value: float, allowed: List[float], tolerance: float = 0.01) -> float:
        return min(allowed, key=lambda a: abs(a - value))

    def _llm_generate(self, prompt: str) -> str:
        raw = self.model.generate(prompt)
        response = raw[0] if isinstance(raw, (tuple, list)) else str(raw)
        return self._clean_llm_response(response)

    @staticmethod
    def _clean_llm_response(text: str) -> str:
        if not text:
            return text
        cleaned = re.sub(r"OldData.*?OldData", "", text, flags=re.DOTALL).strip()
        if not cleaned:
            cleaned = text.strip()
        if cleaned.startswith("```"):
            lines = cleaned.split("\n")
            cleaned = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:]).strip()
        return cleaned

    def _parse_json_response(self, response: str) -> Optional[dict]:
        cleaned = self._clean_llm_response(response)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            m = re.search(r'\{[^{}]*\}', cleaned, re.DOTALL)
            if m:
                try:
                    return json.loads(m.group(0))
                except json.JSONDecodeError:
                    pass
            logger.warning("Failed to parse JSON response: %s", cleaned[:200])
            return None
```

- [ ] **Step 2: 验证导入无误**

Run: `D:\python311\python.exe -c "from mfgbrain.evaluation.base_metric import BaseMfgMetric; print('OK')"`

---

## Task 2: 新增 dataset_utils.py

**Files:**
- Create: `mfgbrain/evaluation/dataset_utils.py`
- Modify: `mfgbrain/evaluation/dataset_v3.py`

**背景**: `dataset_v3.py` 中的设备/传感器选择辅助函数只被该文件使用，但未来其他数据集版本也需要。提取到独立模块供复用。

- [ ] **Step 1: 读取 dataset_v3.py 中的辅助函数**，确认提取范围

- [ ] **Step 2: 创建 dataset_utils.py**

```python
"""dataset_utils — 数据集生成辅助函数

提供设备和传感器选择的共享工具函数，供多个数据集版本复用。
"""

from __future__ import annotations

import random
from typing import Dict, List

_SENSOR_MAP: Dict[str, List[str]] = {
    "温度": ["temperature_sensor_1", "temp_sensor_2", "thermal_probe_3"],
    "压力": ["pressure_transmitter_1", "pressure_sensor_2"],
    "振动": ["vibration_sensor_1", "accel_sensor_2"],
    "转速": ["rpm_sensor_1", "speed_sensor_2"],
    "电流": ["current_sensor_1", "ammeter_2"],
    "流量": ["flow_meter_1", "flow_sensor_2"],
    "液位": ["level_sensor_1", "level_transmitter_2"],
}


def pick_equipment(factory_data: dict) -> str:
    """随机选择设备名"""
    equipments = list(factory_data.get("equipments", {}).keys())
    return random.choice(equipments) if equipments else "CNC_001"


def pick_sensor(sensor_type: str) -> str:
    """根据传感器类型选择传感器 ID"""
    candidates = _SENSOR_MAP.get(sensor_type, [])
    return random.choice(candidates) if candidates else f"{sensor_type}_sensor_1"


def pick_sensors(sensor_types: List[str]) -> List[str]:
    """批量选择传感器"""
    return [pick_sensor(t) for t in sensor_types]
```

- [ ] **Step 3: 修改 dataset_v3.py** — 删除内部辅助函数，改为 `from .dataset_utils import pick_equipment, pick_sensor, pick_sensors`

- [ ] **Step 4: 验证**

Run: `D:\python311\python.exe -c "from mfgbrain.evaluation.dataset_v3 import DatasetBuilderV3; b=DatasetBuilderV3(); print(f'{len(b.build())} goldens')"`

---

## Task 3: 新增 7 个 rule-based 指标文件

**Files:**
- Create: `mfgbrain/evaluation/task_success_metric.py`
- Create: `mfgbrain/evaluation/tool_selection_metric.py`
- Create: `mfgbrain/evaluation/parameter_accuracy_metric.py`
- Create: `mfgbrain/evaluation/invocation_accuracy_metric.py`
- Create: `mfgbrain/evaluation/step_efficiency_metric.py`
- Create: `mfgbrain/evaluation/execution_path_metric.py`
- Create: `mfgbrain/evaluation/token_efficiency_metric.py`

所有新指标继承 `BaseMfgMetric`，无需 `model` 参数，`_evaluate()` 返回确定性分数。

- [ ] **Step 1: 创建 task_success_metric.py**

```python
"""Task Success Rate — rule-based 替代 TaskCompletion (LLM)

规则：
- clarify 场景：没调工具 + 询问了参数 → 1.0，否则 0.0
- choice 场景：调了正确的工具子集 → 1.0，否则 0.0
- 其他场景：有输出 + 有工具调用 + 无错误标记 → 1.0，否则 0.0
"""

from __future__ import annotations
import re
from typing import ClassVar

from .base_metric import BaseMfgMetric
from .utils_metric import get_test_case_metadata


class TaskSuccessMetric(BaseMfgMetric):
    """Rule-based Task Success Rate"""

    APPLICABLE_SCENARIOS: ClassVar[set] = set()  # 全部适用

    def __init__(self, threshold: float = 0.6):
        super().__init__(threshold=threshold, model=None)

    def _evaluate(self, test_case) -> float:
        actual = test_case.actual_output or ""
        meta = get_test_case_metadata(test_case)
        scenario = meta.get("scenario_id", "")

        if scenario == "ambiguous_intent_clarify":
            if not test_case.tools_called and self._asked_for_params(actual, meta):
                score = 1.0
            else:
                score = 0.0
        elif scenario == "ambiguous_intent_choice":
            expected_names = {tc.name for tc in test_case.expected_tools} if test_case.expected_tools else set()
            actual_names = {tc.name for tc in test_case.tools_called} if test_case.tools_called else set()
            score = 1.0 if expected_names.issubset(actual_names) else 0.0
        else:
            has_output = len(actual.strip()) > 0
            has_tools = len(test_case.tools_called) > 0 if test_case.tools_called else False
            no_error = "error" not in actual.lower() and "失败" not in actual
            score = 1.0 if (has_output and has_tools and no_error) else 0.0

        self.score = score
        self.reason = f"TaskSuccess={score} scenario={scenario}"
        self.score_breakdown = {"scenario": scenario, "score": score}
        self.success = score >= self.threshold if score >= 0 else True
        return score

    @staticmethod
    def _asked_for_params(text: str, meta: dict) -> bool:
        missing_hint = meta.get("missing_hint", "")
        if missing_hint and missing_hint.lower() in text.lower():
            return True
        patterns = [r"请提供", r"需要.*信息", r"请补充", r"缺少", r"请确认", r"which", r"please provide"]
        return any(re.search(p, text, re.IGNORECASE) for p in patterns)
```

- [ ] **Step 2: 创建 tool_selection_metric.py**

```python
"""Tool Precision/Recall/F1 — rule-based 替代 ToolCorrectness + MCPUse (LLM)

集合匹配，parallel_query 语义覆盖子工具集合。
"""

from __future__ import annotations
from typing import ClassVar

from .base_metric import BaseMfgMetric


class ToolSelectionMetric(BaseMfgMetric):
    """Rule-based Tool Precision/Recall/F1"""

    APPLICABLE_SCENARIOS: ClassVar[set] = set()

    def __init__(self, threshold: float = 0.7):
        super().__init__(threshold=threshold, model=None)
        self.precision = 0.0
        self.recall = 0.0

    def _evaluate(self, test_case) -> float:
        expected = {tc.name for tc in test_case.expected_tools} if test_case.expected_tools else set()
        actual = {tc.name for tc in test_case.tools_called} if test_case.tools_called else set()

        if not expected and not actual:
            self.precision = self.recall = 1.0
            self.score = 1.0
            self.success = True
            self.reason = "No tools expected or called"
            return 1.0

        has_parallel = any("parallel_query" in n for n in actual)

        tp = len(expected & actual)
        if has_parallel:
            tp = len(expected)  # parallel_query 覆盖全部 expected

        fp = len(actual - expected) if not has_parallel else 0
        fn = len(expected - actual) if not has_parallel else 0

        self.precision = tp / (tp + fp) if (tp + fp) > 0 else 1.0
        self.recall = tp / (tp + fn) if (tp + fn) > 0 else 1.0
        f1 = 2 * self.precision * self.recall / (self.precision + self.recall) \
            if (self.precision + self.recall) > 0 else 0.0

        self.score = f1
        self.reason = f"P={self.precision:.2f} R={self.recall:.2f} F1={f1:.2f}"
        self.score_breakdown = {"precision": self.precision, "recall": self.recall, "f1": f1}
        self.success = f1 >= self.threshold if f1 >= 0 else True
        return f1
```

- [ ] **Step 3: 创建 parameter_accuracy_metric.py**

```python
"""Parameter Accuracy — rule-based 替代 ArgumentCorrectness (LLM)

从 expected_tool_chain 提取期望参数，与 actual tools_called 的参数做字段匹配。
宽松匹配：包含关系或等值。
"""

from __future__ import annotations
from typing import ClassVar

from .base_metric import BaseMfgMetric
from .utils_metric import get_test_case_metadata


class ParameterAccuracyMetric(BaseMfgMetric):
    """Rule-based Parameter Accuracy"""

    APPLICABLE_SCENARIOS: ClassVar[set] = set()

    def __init__(self, threshold: float = 0.7):
        super().__init__(threshold=threshold, model=None)

    def _evaluate(self, test_case) -> float:
        meta = get_test_case_metadata(test_case)
        expected_chain = meta.get("expected_tool_chain", [])
        if not expected_chain:
            self.score = -1.0
            self.reason = "No expected_tool_chain in metadata"
            self.success = True
            return -1.0

        total_params = 0
        correct_params = 0
        matched_tools = 0

        actual_tools = test_case.tools_called or []

        for expected_step in expected_chain:
            expected_tool = expected_step["tool"]
            expected_params = expected_step.get("params", {})
            total_params += len(expected_params)

            for tc in actual_tools:
                if tc.name == expected_tool or (
                    "parallel_query" in tc.name and expected_tool in str(tc.name)
                ):
                    matched_tools += 1
                    actual_params = tc.input_parameters or {}
                    for key, expected_val in expected_params.items():
                        if key in actual_params:
                            actual_val = str(actual_params[key])
                            if str(expected_val) in actual_val or actual_val == str(expected_val):
                                correct_params += 1
                    break

        score = correct_params / total_params if total_params > 0 else -1.0
        self.score = score
        self.reason = f"Params: {correct_params}/{total_params}, Tools matched: {matched_tools}/{len(expected_chain)}"
        self.score_breakdown = {"correct_params": correct_params, "total_params": total_params}
        self.success = score >= self.threshold if score >= 0 else True
        return score
```

- [ ] **Step 4: 创建 invocation_accuracy_metric.py**

```python
"""Invocation Accuracy — rule-based（新增）

是否在应该调工具时调了，不该调时没调。
"""

from __future__ import annotations
from typing import ClassVar

from .base_metric import BaseMfgMetric
from .utils_metric import get_test_case_metadata


class InvocationAccuracyMetric(BaseMfgMetric):
    """Rule-based Invocation Accuracy"""

    APPLICABLE_SCENARIOS: ClassVar[set] = set()

    def __init__(self, threshold: float = 1.0):
        super().__init__(threshold=threshold, model=None)

    def _evaluate(self, test_case) -> float:
        meta = get_test_case_metadata(test_case)
        scenario = meta.get("scenario_id", "")

        should_invoke = scenario != "ambiguous_intent_clarify"
        did_invoke = len(test_case.tools_called) > 0 if test_case.tools_called else False

        if should_invoke and did_invoke:
            score = 1.0
        elif not should_invoke and not did_invoke:
            score = 1.0
        elif should_invoke and not did_invoke:
            score = 0.0
        else:
            score = 0.0

        self.score = score
        self.reason = f"should_invoke={should_invoke} did_invoke={did_invoke} scenario={scenario}"
        self.score_breakdown = {"should_invoke": should_invoke, "did_invoke": did_invoke}
        self.success = score >= self.threshold if score >= 0 else True
        return score
```

- [ ] **Step 5: 创建 step_efficiency_metric.py**

```python
"""Step Efficiency — rule-based 替代 ExecutionEfficiency (LLM 3维)

公式：min_expected_steps / actual_steps
- expected_tools 集合大小（parallel_query 算 1 步）
- actual tools_called 中 parallel_query 算 1 步
- cap at 1.0
"""

from __future__ import annotations
from typing import ClassVar

from .base_metric import BaseMfgMetric


class StepEfficiencyMetric(BaseMfgMetric):
    """Rule-based Step Efficiency"""

    APPLICABLE_SCENARIOS: ClassVar[set] = set()

    def __init__(self, threshold: float = 0.6):
        super().__init__(threshold=threshold, model=None)

    def _evaluate(self, test_case) -> float:
        expected_tools = test_case.expected_tools or []
        if not expected_tools:
            self.score = -1.0
            self.reason = "No expected_tools"
            self.success = True
            return -1.0

        expected_set = {tc.name for tc in expected_tools}
        has_parallel_expected = any("parallel_query" in n for n in expected_set)
        min_steps = 1 if has_parallel_expected else len(expected_set)

        actual_tools = test_case.tools_called or []
        if not actual_tools:
            self.score = 0.0
            self.reason = "No actual tool calls"
            self.success = False
            return 0.0

        parallel_count = sum(1 for tc in actual_tools if "parallel_query" in tc.name)
        non_parallel = len(actual_tools) - parallel_count
        actual_steps = non_parallel + parallel_count  # parallel 算 1 步

        efficiency = min(min_steps / actual_steps, 1.0)
        self.score = efficiency
        self.reason = f"min={min_steps} actual={actual_steps} eff={efficiency:.2f}"
        self.score_breakdown = {"min_steps": min_steps, "actual_steps": actual_steps}
        self.success = efficiency >= self.threshold
        return efficiency
```

- [ ] **Step 6: 创建 execution_path_metric.py**

```python
"""Execution Path Score — rule-based 替代 MultiHop._score_order (LCS)

并行感知序列匹配：
- 集合匹配 60%（顺序无关，parallel_query 覆盖子工具）
- 顺序匹配 40%（subsequence 匹配，parallel_query 一次匹配全部）
"""

from __future__ import annotations
from typing import ClassVar

from .base_metric import BaseMfgMetric
from .utils_metric import get_test_case_metadata


class ExecutionPathMetric(BaseMfgMetric):
    """Rule-based Execution Path Score"""

    APPLICABLE_SCENARIOS: ClassVar[set] = {"multi_hop_l1", "multi_hop_l2", "multi_hop_l3"}

    def __init__(self, threshold: float = 0.5):
        super().__init__(threshold=threshold, model=None)

    def _evaluate(self, test_case) -> float:
        meta = get_test_case_metadata(test_case)
        expected_chain = meta.get("expected_tool_chain", [])
        if not expected_chain:
            self.score = -1.0
            self.reason = "No expected_tool_chain"
            self.success = True
            return -1.0

        expected_names = [s["tool"] for s in expected_chain]
        actual_names = [tc.name for tc in (test_case.tools_called or [])]

        has_parallel = any("parallel_query" in n for n in actual_names)

        # 集合匹配
        expected_set = set(expected_names)
        actual_set = set(actual_names)
        if has_parallel:
            set_score = 1.0 if expected_set else 0.0
        else:
            overlap = len(expected_set & actual_set)
            set_score = overlap / len(expected_set) if expected_set else 1.0

        # 顺序匹配（subsequence）
        ei = 0
        for name in actual_names:
            if ei >= len(expected_names):
                break
            if name == expected_names[ei]:
                ei += 1
            elif has_parallel and "parallel_query" in name:
                ei = len(expected_names)
                break
        order_score = ei / len(expected_names) if expected_names else 1.0

        score = set_score * 0.6 + order_score * 0.4
        self.score = score
        self.reason = f"set={set_score:.2f} order={order_score:.2f} combined={score:.2f}"
        self.score_breakdown = {"set_score": set_score, "order_score": order_score}
        self.success = score >= self.threshold if score >= 0 else True
        return score
```

- [ ] **Step 7: 创建 token_efficiency_metric.py**

```python
"""Token Efficiency — rule-based（新增）

公式：step_efficiency * min(1000 / output_tokens, 1.0)
基于 MCPAgentBench 的 Token Efficiency 指标。
"""

from __future__ import annotations
from typing import ClassVar

from .base_metric import BaseMfgMetric
from .utils_metric import get_test_case_metadata


class TokenEfficiencyMetric(BaseMfgMetric):
    """Rule-based Token Efficiency"""

    APPLICABLE_SCENARIOS: ClassVar[set] = set()

    def __init__(self, threshold: float = 0.5):
        super().__init__(threshold=threshold, model=None)

    def _evaluate(self, test_case) -> float:
        meta = get_test_case_metadata(test_case)
        output_tokens = meta.get("output_tokens", 0)

        if output_tokens <= 0:
            self.score = -1.0
            self.reason = "No token usage data"
            self.success = True
            return -1.0

        from .step_efficiency_metric import StepEfficiencyMetric
        step_eff = StepEfficiencyMetric(threshold=0.5)
        step_eff_score = step_eff._evaluate(test_case)
        if step_eff_score < 0:
            step_eff_score = 0.5

        tokens_per_1k = 1000 / max(output_tokens, 1)
        raw = step_eff_score * min(tokens_per_1k, 1.0)

        score = round(raw, 4)
        self.score = score
        self.reason = f"step_eff={step_eff_score:.2f} tokens={output_tokens} eff={score:.4f}"
        self.score_breakdown = {"step_efficiency": step_eff_score, "output_tokens": output_tokens}
        self.success = score >= self.threshold if score >= 0 else True
        return score
```

- [ ] **Step 8: 验证所有新指标导入无误**

Run: `D:\python311\python.exe -c "from mfgbrain.evaluation.task_success_metric import TaskSuccessMetric; from mfgbrain.evaluation.tool_selection_metric import ToolSelectionMetric; from mfgbrain.evaluation.parameter_accuracy_metric import ParameterAccuracyMetric; from mfgbrain.evaluation.invocation_accuracy_metric import InvocationAccuracyMetric; from mfgbrain.evaluation.step_efficiency_metric import StepEfficiencyMetric; from mfgbrain.evaluation.execution_path_metric import ExecutionPathMetric; from mfgbrain.evaluation.token_efficiency_metric import TokenEfficiencyMetric; print('OK')"`

---

## Task 4: 迁移 5 个保留指标到 BaseMfgMetric

**Files:**
- Modify: `mfgbrain/evaluation/multihop_metric.py`
- Modify: `mfgbrain/evaluation/ambiguous_intent_metric.py`
- Modify: `mfgbrain/evaluation/faithfulness_optional.py`
- Modify: `mfgbrain/evaluation/hallucination_metric.py`
- Modify: `mfgbrain/evaluation/safety_metric.py`
- Modify: `mfgbrain/evaluation/latency_metric.py`

迁移模式：
1. `class XxxMetric(BaseMetric)` → `class XxxMetric(BaseMfgMetric)`
2. 添加 `APPLICABLE_SCENARIOS`
3. 删除重复的 `a_measure`、`is_successful`、`_clamp`
4. `measure()` → `_evaluate()`
5. LLM 调用 → `self._llm_generate()` / `self._parse_json_response()`

- [ ] **Step 1: 迁移 multihop_metric.py**
  - `from .base_metric import BaseMfgMetric`
  - `class MultiHopCorrectnessMetric(BaseMfgMetric)`
  - `APPLICABLE_SCENARIOS = {"multi_hop_l1", "multi_hop_l2", "multi_hop_l3"}`
  - `_score_order` → 委托 `ExecutionPathMetric._evaluate()`（rule-based）
  - `_score_coverage` 保留 LLM judge（主观评估），用 `self._llm_generate()` + `self._parse_json_response()`
  - 删除 `a_measure`、`is_successful`、`_clamp`、`_clean_llm_response`
  - `measure()` → `_evaluate()`

- [ ] **Step 2: 迁移 ambiguous_intent_metric.py**
  - `from .base_metric import BaseMfgMetric`
  - `APPLICABLE_SCENARIOS = {"ambiguous_intent_clarify", "ambiguous_intent_choice"}`
  - **clarify 场景**：保留 rule-based 快速路径（调工具→0.0），LLM 只在"没调工具"时判断识别质量
  - **choose 场景**：工具选择维度改为 `ToolSelectionMetric`（rule-based），保留意图推断和回答完整性的 LLM 判断
  - 删除 `a_measure`、`is_successful`、`_clamp`、`_clean_llm_response`

- [ ] **Step 3: 迁移 faithfulness_optional.py**
  - `from .base_metric import BaseMfgMetric`
  - 删除 `a_measure`、`is_successful`、`_clamp`
  - `measure()` → `_evaluate()`
  - LLM 调用改用 `self._llm_generate()` + `self._parse_json_response()`

- [ ] **Step 4: 迁移 hallucination_metric.py** — 同 Step 3 模式

- [ ] **Step 5: 迁移 safety_metric.py** — 同 Step 3 模式

- [ ] **Step 6: 迁移 latency_metric.py** — 同 Step 3 模式（已是 rule-based，只改继承）

- [ ] **Step 7: 验证**

Run: `D:\python311\python.exe -c "from mfgbrain.evaluation.multihop_metric import MultiHopCorrectnessMetric; from mfgbrain.evaluation.ambiguous_intent_metric import AmbiguousIntentMetric; from mfgbrain.evaluation.faithfulness_optional import OptionalFaithfulnessMetric; from mfgbrain.evaluation.hallucination_metric import ManufacturingHallucinationMetric; from mfgbrain.evaluation.latency_metric import LatencyBudgetMetric; print('OK')"`

---

## Task 5: 拆分 runner.py — judge_model.py + metrics_factory.py + evaluator.py

**Files:**
- Create: `mfgbrain/evaluation/judge_model.py`
- Create: `mfgbrain/evaluation/metrics_factory.py`
- Create: `mfgbrain/evaluation/evaluator.py`
- Modify: `mfgbrain/evaluation/runner.py`

- [ ] **Step 1: 创建 judge_model.py** — 从 runner.py 提取
  - `ReasoningGPTModel` 类（含 `generate` 方法、uges 标签清理、JSON 修复）
  - `_create_judge_model()` 工厂函数
  - `_patch_task_completion_template()` 补丁函数
  - 保留所有原始逻辑不变，只做搬迁

- [ ] **Step 2: 创建 metrics_factory.py** — 新指标体系

```python
"""指标工厂 — 构建全部 13 个评测指标实例"""

from __future__ import annotations
from typing import List

from deepeval.metrics import BaseMetric

# Rule-based 指标（7个）
from .task_success_metric import TaskSuccessMetric
from .tool_selection_metric import ToolSelectionMetric
from .parameter_accuracy_metric import ParameterAccuracyMetric
from .invocation_accuracy_metric import InvocationAccuracyMetric
from .step_efficiency_metric import StepEfficiencyMetric
from .execution_path_metric import ExecutionPathMetric
from .token_efficiency_metric import TokenEfficiencyMetric

# LLM judge 指标（4个）
from .multihop_metric import MultiHopCorrectnessMetric
from .faithfulness_optional import OptionalFaithfulnessMetric
from .hallucination_metric import ManufacturingHallucinationMetric
from .safety_metric import create_safety_compliance_metric

# Mixed 指标（1个）
from .ambiguous_intent_metric import AmbiguousIntentMetric

# Rule-based（保留）
from .latency_metric import LatencyBudgetMetric


def create_metrics(judge, threshold: float = 0.5) -> List[BaseMetric]:
    """构建全部评测指标实例

    LLM judge: 4 个（vs 原来 9 个）
    Rule-based: 8 个
    Mixed: 1 个
    """
    return [
        # L1: 端到端
        TaskSuccessMetric(threshold=0.6),
        OptionalFaithfulnessMetric(threshold=0.7, model=judge),
        # L2: 执行轨迹
        ToolSelectionMetric(threshold=0.7),
        ParameterAccuracyMetric(threshold=0.7),
        InvocationAccuracyMetric(threshold=1.0),
        StepEfficiencyMetric(threshold=0.6),
        ExecutionPathMetric(threshold=0.5),
        MultiHopCorrectnessMetric(threshold=0.6, model=judge),
        AmbiguousIntentMetric(threshold=0.7, model=judge),
        # L3: 资源 + 安全
        LatencyBudgetMetric(threshold=0.85),
        TokenEfficiencyMetric(threshold=0.5),
        ManufacturingHallucinationMetric(threshold=0.6, model=judge),
        create_safety_compliance_metric(model=judge, threshold=1.0),
    ]
```

- [ ] **Step 3: 创建 evaluator.py** — CostGuard + 熔断 + evals_iterator 循环 + 结果提取

```python
"""evaluator — 评测执行核心模块

封装 DeepEval 的评测循环、API 成本保护、预跑熔断、结果提取。
"""

from __future__ import annotations

import logging
import time
from typing import List, Optional

from deepeval.test_case import LLMTestCase
from deepeval import evaluate as deepeval_evaluate

from .cost_guard import CostGuard

logger = logging.getLogger(__name__)


class Evaluator:
    """评测执行器"""

    def __init__(self, metrics: list, cost_guard: Optional[CostGuard] = None):
        self.metrics = metrics
        self.cost_guard = cost_guard or CostGuard()

    def pre_run_agents(self, goldens, agent_client,
                       max_consecutive_failures: int = 5) -> List[LLMTestCase]:
        """预跑所有 test case，收集 actual_output 和 tools_called

        全局熔断：连续 max_consecutive_failures 次失败则提前终止。
        """
        consecutive_failures = 0
        pre_run_results = []

        for golden in goldens:
            try:
                test_case = agent_client.run(golden)
                pre_run_results.append(test_case)
                consecutive_failures = 0
            except Exception as e:
                consecutive_failures += 1
                logger.error("Pre-run failure %d/%d for %s: %s",
                             consecutive_failures, max_consecutive_failures,
                             golden.input, e)
                if consecutive_failures >= max_consecutive_failures:
                    raise RuntimeError(
                        f"Circuit breaker: {consecutive_failures} consecutive failures"
                    ) from e

        return pre_run_results

    def run(self, test_cases: List[LLMTestCase]) -> dict:
        """执行评测，返回结果字典"""
        active_metrics = self.cost_guard.get_active_metrics(self.metrics)
        if len(active_metrics) < len(self.metrics):
            logger.warning("Running in degraded mode: %d/%d metrics",
                           len(active_metrics), len(self.metrics))

        results = deepeval_evaluate(
            test_cases=test_cases,
            metrics=active_metrics,
        )
        return self._extract_results(results)

    @staticmethod
    def _extract_results(results) -> dict:
        """从 DeepEval 结果中提取指标分数"""
        extracted = {}
        # 具体提取逻辑取决于 DeepEval 返回格式
        for test_result in results.test_results:
            for metric_data in test_result.metrics_data:
                name = metric_data.name
                score = metric_data.score
                if name not in extracted:
                    extracted[name] = []
                extracted[name].append(score)
        return extracted
```

- [ ] **Step 4: 重构 runner.py** — 删除已提取代码，改为 import，精简至 ~200 行
  - `from .judge_model import ReasoningGPTModel, _create_judge_model`
  - `from .metrics_factory import create_metrics`
  - `from .evaluator import Evaluator, CostGuard`
  - `EvaluationRunner` 只保留编排逻辑

- [ ] **Step 5: 验证**

Run: `D:\python311\python.exe -c "from mfgbrain.evaluation.runner import EvaluationRunner; print('OK')"`

---

## Task 6: 删除旧 LLM 指标文件

**Files:**
- Delete: `mfgbrain/evaluation/execution_efficiency_metric.py`
- Delete: `mfgbrain/evaluation/tool_correctness_optional.py`
- Delete: `mfgbrain/evaluation/argument_correctness_optional.py`
- Delete: `mfgbrain/evaluation/mcp_use_metric.py`
- Delete: `mfgbrain/evaluation/task_completion_optional.py`

- [ ] **Step 1: Grep 确认无其他文件引用这些模块**

Run: `rg "execution_efficiency_metric|tool_correctness_optional|argument_correctness_optional|mcp_use_metric|task_completion_optional" mfgbrain/evaluation/ --type py`

- [ ] **Step 2: 删除 5 个旧文件**

- [ ] **Step 3: 更新 `__init__.py`** — 移除旧指标导出，添加新指标导出

- [ ] **Step 4: 验证**

Run: `D:\python311\python.exe -c "from mfgbrain.evaluation.metrics_factory import create_metrics; print('OK')"`

---

## Task 7: Agent 回放添加 token usage 记录

**Files:**
- Modify: `mfgbrain/evaluation/agent_client.py`

在 agent_client 的回放流程中，从 LLM API response 提取 token usage，写入 `test_case.metadata["output_tokens"]`。

- [ ] **Step 1: 读取 agent_client.py**，找到 LLM 调用点

- [ ] **Step 2: 添加 _extract_token_usage 方法**

```python
def _extract_token_usage(self, agent_response) -> int:
    """从 Agent 回放响应中提取 output token 数"""
    if hasattr(agent_response, 'usage') and agent_response.usage:
        return getattr(agent_response.usage, 'completion_tokens', 0) or \
               getattr(agent_response.usage, 'output_tokens', 0) or 0
    if isinstance(agent_response, dict):
        usage = agent_response.get("usage", {})
        return usage.get("completion_tokens", usage.get("output_tokens", 0))
    return 0
```

- [ ] **Step 3: 在回放完成后写入 metadata**

```python
test_case.metadata["output_tokens"] = self._extract_token_usage(response)
```

- [ ] **Step 4: 验证** — 手动检查 metadata 中包含 output_tokens

---

## Task 8: 修复 dataset_v3.py L3 `{part}` 占位符 bug

**Files:**
- Modify: `mfgbrain/evaluation/dataset_v3.py`

- [ ] **Step 1: 读取 `_build_multihop_l3` 方法**，确认 bug 位置

- [ ] **Step 2: 添加 `_render_placeholders` 方法**

```python
def _render_placeholders(self, text: str, tdef: dict) -> str:
    """渲染模板占位符，如 {part} → 具体部件名"""
    for key, values in tdef.get("placeholders", {}).items():
        if f"{{{key}}}" in text:
            text = text.replace(f"{{{key}}}", random.choice(values))
    return text
```

- [ ] **Step 3: 在 `_build_multihop_l3` 的 golden 生成后调用**

```python
golden.input = self._render_placeholders(golden.input, tdef)
```

- [ ] **Step 4: 验证** — 生成数据集，确认无字面量 `{part}`

Run: `D:\python311\python.exe -c "from mfgbrain.evaluation.dataset_v3 import DatasetBuilderV3; b=DatasetBuilderV3(); goldens=b.build(); l3=[g for g in goldens if 'l3' in g.additional_metadata.get('scenario_id','')]; print('L3 count:', len(l3)); has_brace=any('{part}' in g.input for g in l3); print('Has {part} literal:', has_brace)"`

---

## Task 9: 运行稳定性 — CostGuard + 预跑熔断

**Files:**
- Create: `mfgbrain/evaluation/cost_guard.py`（或包含在 evaluator.py 中）
- Modify: `mfgbrain/evaluation/evaluator.py`（已在 Task 5 创建）

- [ ] **Step 1: 创建 cost_guard.py**

```python
"""CostGuard — API 成本保护：连续 402 时降级到 rule-only 模式"""

from __future__ import annotations

import logging
from typing import List

from deepeval.metrics import BaseMetric

logger = logging.getLogger(__name__)


class CostGuard:
    """API 成本保护"""

    def __init__(self, max_consecutive_402: int = 2):
        self.max_consecutive_402 = max_consecutive_402
        self._consecutive_402 = 0
        self._degraded = False

    def record_response(self, response) -> bool:
        """记录 API 响应，返回 True 表示可继续"""
        if hasattr(response, 'status_code') and response.status_code == 402:
            self._consecutive_402 += 1
        elif isinstance(response, Exception):
            err_str = str(response)
            if "402" in err_str or "payment" in err_str.lower() or "balance" in err_str.lower():
                self._consecutive_402 += 1
            else:
                self._consecutive_402 = 0
        else:
            self._consecutive_402 = 0

        if self._consecutive_402 >= self.max_consecutive_402:
            self._degraded = True
            logger.warning("CostGuard: degraded to rule-only mode after %d consecutive 402s",
                           self._consecutive_402)
            return False
        return True

    @property
    def is_degraded(self) -> bool:
        return self._degraded

    def get_active_metrics(self, all_metrics: List[BaseMetric]) -> List[BaseMetric]:
        """降级时过滤掉需要 LLM 的指标"""
        if not self._degraded:
            return all_metrics
        return [m for m in all_metrics if getattr(m, 'evaluation_model', '') == 'rule-based']
```

- [ ] **Step 2: 在 evaluator.py 中集成 CostGuard**（已在 Task 5 Step 3 的代码中包含）

- [ ] **Step 3: 验证降级行为**

Run: `D:\python311\python.exe -c "from mfgbrain.evaluation.cost_guard import CostGuard; g=CostGuard(max_consecutive_402=2); r=type('R',(),{'status_code':402})(); assert g.record_response(r)==True; assert g.record_response(r)==False; assert g.is_degraded; print('OK')"`

---

## Task 10: 端到端冒烟测试

- [ ] **Step 1: 运行评测（单场景 + limit 3）**

Run: `D:\python311\python.exe -m mfgbrain.evaluation.run_eval --scenario multi_hop_l1 --limit 3`

- [ ] **Step 2: 检查指标输出**

确认 13 个指标全部有值，sentinel -1.0 正确处理，无报错。

- [ ] **Step 3: 对比新旧指标分数**

| 指标 | 旧指标 | 新指标 | 变化 |
|------|--------|--------|------|
| Task Success | TaskCompletion (LLM) | TaskSuccessMetric (rule) | 确定性 |
| Tool F1 | ToolCorrectness+MCPUse (LLM) | ToolSelectionMetric (rule) | 确定性 |
| Param Accuracy | ArgumentCorrectness (LLM) | ParameterAccuracyMetric (rule) | 确定性 |
| Step Efficiency | ExecutionEfficiency (LLM 3D) | StepEfficiencyMetric (rule) | 确定性 |
| Path Score | MultiHop._score_order (LCS) | ExecutionPathMetric (rule) | 并行感知 |
| Invocation | 无 | InvocationAccuracyMetric (rule) | 新增 |
| Token Efficiency | 无 | TokenEfficiencyMetric (rule) | 新增 |

- [ ] **Step 4: 验证 L3 场景无 `{part}` 字面量**

- [ ] **Step 5: 验证 CostGuard 降级路径正常**
