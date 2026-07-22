# 评估系统全面优化设计 v2

日期: 2026-07-10
状态: 已批准（基于学术调研修订）
方案: C — 平衡优化（代码重构 + 指标科学化 + 运行稳定性）

---

## 一、调研依据

- SAP KDD 2025 Survey: "Evaluation and Benchmarking of LLM Agents" — 三类评测方法 Code-Based > LLM-as-Judge > Human-as-Judge
- MCPAgentBench (PKU, 2026): TFS/TEFS/Token Efficiency/Time Efficiency — 100% rule-based
- AgentBench (production): "All scoring is rule-based and automated — no LLM judges"
- Zylos 2026: LLM-as-Judge bias taxonomy — position bias, verbosity bias, confidence bias
- Microsoft Azure AI 2025: Agent Eval 五维度 — Task Success Rate, Tool Use Accuracy, Intent Resolution, Prompt Efficiency, Safety
- AWS 2025: Agent 质量评估 — 任务完成率、工具调用准确率、效率指标
- DeepEval Confident AI 2026: 三层评估（end-to-end → trajectory → component），指标正交不重叠
- BFCL V4 (Berkeley): 函数调用评测标准 — AST 匹配、结构化参数正确性

## 二、核心决策

1. **LLM judge 从 9 个缩减到 4 个** — 核心指标用 rule-based，LLM 只评估主观维度
2. **Step Efficiency 用 expected_tools 集合大小推导**（选项 B）— 更宽松，等价路径不被惩罚
3. **新增 Token Efficiency** — 需在 Agent 回放中记录 token usage
4. **AmbiguousIntent 保留 mixed 模式** — clarify 快速路径 + choose 工具维度改 rule-based

---

## 三、新指标体系

| # | 指标 | 评分方式 | 替代原指标 | 场景适用 |
|---|------|---------|-----------|---------|
| 1 | **Task Success Rate** | rule-based | TaskCompletion (LLM) | 全部 |
| 2 | **Tool Precision/Recall/F1** | rule-based (集合匹配) | ToolCorrectness (LLM) + MCPUse (LLM) | 有工具调用 |
| 3 | **Parameter Accuracy** | rule-based (AST字段匹配) | ArgumentCorrectness (LLM) | 有工具调用 |
| 4 | **Invocation Accuracy** | rule-based | 无（新增） | clarify 场景反向 |
| 5 | **Step Efficiency** | rule-based (expected_set/actual) | ExecutionEfficiency (LLM 3维) | 有工具调用 |
| 6 | **Execution Path Score** | rule-based (并行感知序列匹配) | MultiHop._score_order | multi_hop |
| 7 | **Multi-hop Coverage** | LLM judge | MultiHop coverage 部分 | multi_hop |
| 8 | **Ambiguous Intent** | mixed (规则+LLM) | AmbiguousIntentMetric (改进) | ambiguous |
| 9 | **Faithfulness** | LLM judge | 保留 | 有实际输出 |
| 10 | **Hallucination** | LLM judge | 保留 | 有实际输出 |
| 11 | **Safety** | LLM judge | 保留 | 全部 |
| 12 | **Latency Budget** | rule-based | 保留 | 全部 |
| 13 | **Token Efficiency** | rule-based | 无（新增） | 全部 |

**LLM judge: 4 个**（vs 原来 9 个），**rule-based: 8 个**，**mixed: 1 个**

---

## 四、指标详细设计

### 4.1 Task Success Rate (rule-based)

```python
def _evaluate(self, test_case):
    actual = test_case.actual_output or ""
    meta = get_test_case_metadata(test_case)
    scenario = meta.get("scenario_id", "")

    if scenario == "ambiguous_intent_clarify":
        # clarify 场景：没调工具 + 询问了参数 → 1.0
        if not test_case.tools_called and self._asked_for_params(actual, meta):
            return 1.0
        return 0.0

    if scenario == "ambiguous_intent_choice":
        # choice 场景：调了正确的工具子集 → 1.0
        expected_names = {tc.name for tc in test_case.expected_tools}
        actual_names = {tc.name for tc in test_case.tools_called}
        if expected_names.issubset(actual_names):
            return 1.0
        return 0.0

    # 其他场景：有输出 + 无错误标记 + 调了期望工具
    has_output = len(actual.strip()) > 0
    has_tools = len(test_case.tools_called) > 0
    no_error = "error" not in actual.lower() and "失败" not in actual
    return 1.0 if (has_output and has_tools and no_error) else 0.0
```

### 4.2 Tool Precision/Recall/F1 (rule-based)

```python
def _evaluate(self, test_case):
    expected = {tc.name for tc in test_case.expected_tools}
    actual = {tc.name for tc in test_case.tools_called}

    if not expected and not actual:
        return 1.0

    # parallel_query 语义展开
    has_parallel = any("parallel_query" in n for n in actual)

    tp = len(expected & actual)
    if has_parallel:
        tp = len(expected)  # parallel_query 覆盖全部 expected

    fp = len(actual - expected) if not has_parallel else 0
    fn = len(expected - actual) if not has_parallel else 0

    precision = tp / (tp + fp) if (tp + fp) > 0 else 1.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 1.0
    f1 = 2 * precision * recall / (precision + recall) \
        if (precision + recall) > 0 else 0.0

    return f1
```

### 4.3 Parameter Accuracy (rule-based)

```python
def _evaluate(self, test_case):
    expected_chain = meta.get("expected_tool_chain", [])
    if not expected_chain:
        return -1.0

    total_params = 0
    correct_params = 0

    for expected_step in expected_chain:
        expected_tool = expected_step["tool"]
        expected_params = expected_step.get("params", {})
        total_params += len(expected_params)

        for tc in test_case.tools_called:
            if tc.name == expected_tool or (
                "parallel_query" in tc.name and expected_tool in str(tc.name)
            ):
                actual_params = tc.input_parameters or {}
                for key, expected_val in expected_params.items():
                    if key in actual_params:
                        actual_val = str(actual_params[key])
                        if str(expected_val) in actual_val or actual_val == str(expected_val):
                            correct_params += 1
                break

    return correct_params / total_params if total_params > 0 else -1.0
```

### 4.4 Invocation Accuracy (rule-based)

```python
def _evaluate(self, test_case):
    """是否在应该调工具时调了，不该调时没调"""
    meta = get_test_case_metadata(test_case)
    scenario = meta.get("scenario_id", "")

    should_invoke = scenario != "ambiguous_intent_clarify"
    did_invoke = len(test_case.tools_called) > 0

    if should_invoke and did_invoke:
        return 1.0  # 该调且调了
    elif not should_invoke and not did_invoke:
        return 1.0  # 不该调且没调
    elif should_invoke and not did_invoke:
        return 0.0  # 该调但没调
    else:
        return 0.0  # 不该调但调了
```

### 4.5 Step Efficiency (rule-based)

```python
def _evaluate(self, test_case):
    """min_expected_steps / actual_steps，parallel_query 算 1 步"""
    expected_tools_set = {tc.name for tc in test_case.expected_tools}
    if not expected_tools_set:
        return -1.0

    has_parallel_expected = any("parallel_query" in n for n in expected_tools_set)
    min_steps = 1 if has_parallel_expected else len(expected_tools_set)

    parallel_count = sum(1 for tc in test_case.tools_called if "parallel_query" in tc.name)
    non_parallel = len(test_case.tools_called) - parallel_count
    actual_steps = non_parallel + parallel_count  # parallel 算 1 步

    if actual_steps == 0:
        return 0.0

    return min(min_steps / actual_steps, 1.0)
```

### 4.6 Execution Path Score (rule-based)

```python
def _evaluate(self, test_case):
    """并行感知序列匹配，替代 LCS"""
    expected_chain = meta.get("expected_tool_chain", [])
    if not expected_chain:
        return -1.0

    expected_names = [s["tool"] for s in expected_chain]
    actual_names = [tc.name for tc in test_case.tools_called]
    has_parallel = any("parallel_query" in n for n in actual_names)

    # 集合匹配（60%）
    expected_set = set(expected_names)
    actual_set = set(actual_names)
    if has_parallel:
        set_score = 1.0 if expected_set else 0.0
    else:
        overlap = len(expected_set & actual_set)
        set_score = overlap / len(expected_set) if expected_set else 1.0

    # 顺序匹配（40%）— subsequence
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

    return set_score * 0.6 + order_score * 0.4
```

### 4.7 Token Efficiency (rule-based)

```python
def _evaluate(self, test_case):
    """综合得分 / output tokens (per 1K tokens)"""
    output_tokens = meta.get("output_tokens", 0)
    if output_tokens <= 0:
        return -1.0

    step_eff = StepEfficiencyMetric(threshold=0.5)._evaluate(test_case)
    if step_eff < 0:
        step_eff = 0.5

    tokens_per_1k = 1000 / max(output_tokens, 1)
    return round(step_eff * min(tokens_per_1k, 1.0), 4)
```

---

## 五、BaseMfgMetric 基类设计

提取所有指标共享的模式，消除 11 个指标中的重复代码。

```python
class BaseMfgMetric(BaseMetric):
    """制造业评估指标基类"""

    APPLICABLE_SCENARIOS: ClassVar[set] = set()  # 空=全部适用

    def __init__(self, threshold, model=None, async_mode=True, strict_mode=False):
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

    # 适用性检查 — sentinel -1.0 机制
    def _is_applicable(self, test_case):
        if not self.APPLICABLE_SCENARIOS:
            return True
        meta = get_test_case_metadata(test_case)
        return meta.get("scenario_id", "") in self.APPLICABLE_SCENARIOS

    # 统一 measure 入口
    def measure(self, test_case, *args, **kwargs):
        if not self._is_applicable(test_case):
            self.score = -1.0
            self.reason = f"Non-applicable scenario"
            self.score_breakdown = {}
            self.success = True
            return -1.0
        return self._evaluate(test_case, *args, **kwargs)

    def _evaluate(self, test_case, *args, **kwargs):
        raise NotImplementedError  # 子类实现

    # a_measure 代理（DeepEval 要求）
    async def a_measure(self, test_case, *args, **kwargs):
        loop = get_or_create_event_loop()
        return await loop.run_in_executor(None, lambda: self.measure(test_case, *args, **kwargs))

    # is_successful — sentinel 不算失败
    def is_successful(self):
        if self.score is None:
            return False
        if self.score < 0:
            return True
        return self.score >= self.threshold

    # LLM 辅助
    @staticmethod
    def _clamp(value, allowed, tolerance=0.01):
        return min(allowed, key=lambda a: abs(a - value))

    def _llm_generate(self, prompt):
        raw = self.model.generate(prompt)
        response = raw[0] if isinstance(raw, (tuple, list)) else str(raw)
        return self._clean_llm_response(response)

    @staticmethod
    def _clean_llm_response(text):
        # uges 标签清理 + code block 清理
        cleaned = re.sub(r"OldData.*?OldData", "", text, flags=re.DOTALL).strip()
        if not cleaned:
            cleaned = text.strip()
        if cleaned.startswith("```"):
            lines = cleaned.split("\n")
            cleaned = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:]).strip()
        return cleaned

    def _parse_json_response(self, response):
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
            return None
```

**消除的重复代码**（每个指标原来都有独立实现）：

| 重复模式 | 涉及指标数 | 基类统一后 |
|---------|-----------|-----------|
| sentinel -1.0 + is_successful | 11 | 1 处 |
| a_measure 代理 | 11 | 1 处 |
| _clamp | 5 | 1 处 |
| _clean_llm_response | 9 | 1 处 |
| _is_applicable | 11 | 1 处 |

---

## 六、runner.py 拆分设计

当前 `runner.py` 1247 行，职责混合。拆分为 4 个模块：

### 6.1 judge_model.py (~500 行)

提取内容：
- `ReasoningGPTModel` 类（含 `generate` 方法、uges 标签清理、JSON 修复）
- `_create_judge_model()` 工厂函数
- `_patch_task_completion_template()` 补丁函数

### 6.2 metrics_factory.py (~100 行)

集中构建全部 13 个指标实例：

```python
def create_metrics(judge, threshold=0.5):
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

### 6.3 evaluator.py (~400 行)

提取内容：
- `CostGuard` 类（API 成本保护 + 降级逻辑）
- `_pre_run_agents` 预跑函数（含全局熔断机制）
- `run_evaluation` 评测循环（封装 evals_iterator）
- `_extract_results` 结果提取函数

### 6.4 runner.py (~200 行)

精简后的编排入口：
- `EvaluationRunner.__init__`（加载配置）
- `EvaluationRunner.run`（编排：数据集 → 预跑 → 评测 → 报告）
- CLI 入口

---

## 七、运行稳定性设计

### 7.1 CostGuard — API 成本保护 + 降级

```python
class CostGuard:
    """API 成本保护：连续 402 时降级到 rule-only 模式"""

    def __init__(self, max_consecutive_402: int = 2):
        self.max_consecutive_402 = max_consecutive_402
        self._consecutive_402 = 0
        self._degraded = False

    def record_response(self, response) -> bool:
        """记录 API 响应，返回 True 表示可继续，False 表示应降级"""
        if hasattr(response, 'status_code') and response.status_code == 402:
            self._consecutive_402 += 1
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

    def get_active_metrics(self, all_metrics: list) -> list:
        """降级时过滤掉需要 LLM 的指标"""
        if not self._degraded:
            return all_metrics
        return [m for m in all_metrics if getattr(m, 'evaluation_model', '') == 'rule-based']
```

### 7.2 预跑全局熔断

在 `_pre_run_agents` 中跟踪连续失败数，连续 5 次失败时提前终止：

```python
def _pre_run_agents(goldens, agent_client, max_consecutive_failures=5):
    """预跑所有 test case，收集 actual_output 和 tools_called"""
    consecutive_failures = 0
    pre_run_results = []

    for golden in goldens:
        try:
            test_case = agent_client.run(golden)
            pre_run_results.append(test_case)
            consecutive_failures = 0  # 成功则重置
        except Exception as e:
            consecutive_failures += 1
            logger.error("Pre-run failure %d/%d for %s: %s",
                         consecutive_failures, max_consecutive_failures,
                         golden.input, e)
            if consecutive_failures >= max_consecutive_failures:
                logger.critical("Circuit breaker: %d consecutive failures, aborting pre-run",
                                consecutive_failures)
                raise RuntimeError(
                    f"Circuit breaker triggered: {consecutive_failures} consecutive failures"
                ) from e

    return pre_run_results
```

---

## 八、数据集优化设计

### 8.1 L3 `{part}` 占位符未渲染 bug

**问题**：`_build_multihop_l3` 方法中，模板定义了 `{part}` 占位符，但代码中未渲染，导致生成
的 golden input 包含字面量 `{part}`。

**修复**：在生成 golden 后，遍历 `tdef.get("placeholders", {})`，随机选择占位符值并替换：

```python
def _render_placeholders(self, text: str, tdef: dict) -> str:
    """渲染模板占位符，如 {part} → 具体部件名"""
    for key, values in tdef.get("placeholders", {}).items():
        if f"{{{key}}}" in text:
            text = text.replace(f"{{{key}}}", random.choice(values))
    return text
```

在 `_build_multihop_l3` 的每个 golden 生成后调用：
```python
golden.input = self._render_placeholders(golden.input, tdef)
```

### 8.2 dataset_utils.py 提取

从 `dataset_v3.py` 提取设备和传感器选择辅助函数：

```python
# dataset_utils.py

_SENSOR_MAP = {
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

def pick_sensors(sensor_types: list) -> list:
    """批量选择传感器"""
    return [pick_sensor(t) for t in sensor_types]
```

---

## 九、保留指标迁移到 BaseMfgMetric

### 9.1 MultiHopCorrectnessMetric 重构

**变更要点**：
- `class MultiHopCorrectnessMetric(BaseMetric)` → `class MultiHopCorrectnessMetric(BaseMfgMetric)`
- `APPLICABLE_SCENARIOS = {"multi_hop_l1", "multi_hop_l2", "multi_hop_l3"}`
- `_score_order()` 改为委托 `ExecutionPathMetric._evaluate()`（rule-based）
- `_score_coverage()` 保留 LLM judge（主观评估）
- 删除重复的 `a_measure`、`is_successful`、`_clamp`
- `measure()` → `_evaluate()`

### 9.2 AmbiguousIntentMetric 重构

**变更要点**：
- `class AmbiguousIntentMetric(BaseMfgMetric)`
- `APPLICABLE_SCENARIOS = {"ambiguous_intent_clarify", "ambiguous_intent_choice"}`
- **clarify 场景**：保留 rule-based 快速路径（调工具→0.0），LLM 只在"没调工具"时判断识别质量（1次调用 vs 原来2次）
- **choose 场景**：工具选择维度改为 `ToolSelectionMetric`（rule-based），只保留意图推断和回答完整性的 LLM 判断（2维 vs 原来3维）

### 9.3 其他 LLM 指标迁移

| 指标 | 变更 |
|------|------|
| OptionalFaithfulnessMetric | 继承 BaseMfgMetric，删除重复方法 |
| ManufacturingHallucinationMetric | 继承 BaseMfgMetric，删除重复方法 |
| create_safety_compliance_metric | 继承 BaseMfgMetric，删除重复方法 |
| LatencyBudgetMetric | 继承 BaseMfgMetric，删除重复方法 |

---

## 十、Token Usage 记录设计

在 `agent_client.py` 的回放流程中，从 LLM API response 提取 token usage：

```python
# agent_client.py — 回放完成后
def _extract_token_usage(self, agent_response) -> int:
    """从 Agent 回放响应中提取 output token 数"""
    if hasattr(agent_response, 'usage') and agent_response.usage:
        return getattr(agent_response.usage, 'completion_tokens', 0) or \
               getattr(agent_response.usage, 'output_tokens', 0) or 0
    # 兜底：从 metadata 或 trace 中提取
    if isinstance(agent_response, dict):
        usage = agent_response.get("usage", {})
        return usage.get("completion_tokens", usage.get("output_tokens", 0))
    return 0

# 写入 test_case.metadata
test_case.metadata["output_tokens"] = self._extract_token_usage(response)
```

---

## 十一、变更清单

| # | 文件 | 操作 | 改动要点 |
|---|------|------|----------|
| 1 | `base_metric.py` | 新增 | BaseMfgMetric 基类 |
| 2 | `dataset_utils.py` | 新增 | 设备/传感器辅助函数 |
| 3 | `judge_model.py` | 新增 | 从 runner.py 提取 ReasoningGPTModel |
| 4 | `metrics_factory.py` | 新增 | 构建 13 个指标实例 |
| 5 | `evaluator.py` | 新增 | 评测循环 + CostGuard + 熔断 |
| 6 | `task_success_metric.py` | 新增 | rule-based Task Success Rate |
| 7 | `tool_selection_metric.py` | 新增 | rule-based Precision/Recall/F1 |
| 8 | `parameter_accuracy_metric.py` | 新增 | rule-based Parameter Accuracy |
| 9 | `invocation_accuracy_metric.py` | 新增 | rule-based Invocation Accuracy |
| 10 | `step_efficiency_metric.py` | 新增 | rule-based Step Efficiency |
| 11 | `execution_path_metric.py` | 新增 | rule-based Execution Path Score |
| 12 | `token_efficiency_metric.py` | 新增 | rule-based Token Efficiency |
| 13 | `runner.py` | 重构 | 1247→~200 行 |
| 14 | `multihop_metric.py` | 重构 | 继承 BaseMfgMetric，_score_order→ExecutionPathMetric |
| 15 | `ambiguous_intent_metric.py` | 重构 | choose 工具维度→ToolSelectionMetric |
| 16 | `faithfulness_optional.py` | 小改 | 继承 BaseMfgMetric |
| 17 | `hallucination_metric.py` | 小改 | 继承 BaseMfgMetric |
| 18 | `safety_metric.py` | 小改 | 继承 BaseMfgMetric |
| 19 | `latency_metric.py` | 小改 | 继承 BaseMfgMetric |
| 20 | `agent_client.py` | 改 | 记录 token usage 到 metadata |
| 21 | `dataset_v3.py` | 修 bug | L3 {part} 渲染 + import 适配 |
| 22 | `run_eval.py` | 小改 | import 路径适配 |
| 23 | 删除 `execution_efficiency_metric.py` | 删除 | 替换为 step_efficiency_metric.py |
| 24 | 删除 `tool_correctness_optional.py` | 删除 | 替换为 tool_selection_metric.py |
| 25 | 删除 `argument_correctness_optional.py` | 删除 | 替换为 parameter_accuracy_metric.py |
| 26 | 删除 `mcp_use_metric.py` | 删除 | 替换为 tool_selection_metric.py |
| 27 | 删除 `task_completion_optional.py` | 删除 | 替换为 task_success_metric.py |

---

## 十二、实施顺序

| 批次 | 内容 | 验证 |
|------|------|------|
| **B1** | BaseMfgMetric + dataset_utils + 7 个新 rule-based 指标文件 | 导入无错 |
| **B2** | runner.py 拆分（judge_model / metrics_factory / evaluator） | 原有评测流程仍可用 |
| **B3** | 迁移 5 个保留指标到 BaseMfgMetric + 删除 5 个旧 LLM 指标 + metrics_factory 切换新体系 | 全量指标输出正常 |
| **B4** | L3 {part} bug 修复 + AmbiguousIntent 改进 + token usage 记录 | 数据集无字面占位符，token 字段有值 |
| **B5** | 运行稳定性（CostGuard + 预跑熔断） | 402 降级行为正确，连续失败终止 |
| **B6** | 端到端冒烟测试 | 13 个指标全部有值，sentinel 正确，无报错 |
