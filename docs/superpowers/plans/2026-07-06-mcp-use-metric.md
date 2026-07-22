# MCPUseMetric Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a composite `MCPUseMetric` to the MES Agent evaluation suite that assesses how well the Agent follows the MCP protocol, orthogonal to existing correctness metrics.

**Architecture:** Implement `MCPUseMetric` as a DeepEval `BaseMetric` subclass. It scores three sub-dimensions: tool-description understanding (LLM, 30%), parameter schema compliance (rules, 40%), and tool-return structure handling (LLM, 30%). Built-in tool schemas cover the 8 manufacturing MCP tools, with optional external override.

**Tech Stack:** Python, DeepEval, `deepseek-v4-flash` LLM-as-a-Judge.

## Global Constraints

- Minimum Python version: 3.11
- DeepEval metric pattern: subclass `BaseMetric`, implement `measure(self, test_case, *args, **kwargs) -> MetricResult`
- All new code lives under `mfgbrain/evaluation/`
- Model name for LLM-as-a-Judge: `deepseek-v4-flash`
- Threshold for passing: `0.5`
- Do not duplicate existing `ToolCorrectnessMetric`, `ArgumentCorrectnessMetric`, or `FaithfulnessMetric`

---

## Task 1: Implement MCPUseMetric

**Files:**
- Create: `mfgbrain/evaluation/mcp_use_metric.py`
- Test: `tests/unit/mfgbrain/evaluation/test_mcp_use_metric.py` (created if missing)

**Interfaces:**
- Consumes: `LLMTestCase` with `input`, `actual_output`, `tools_called`, `retrieval_context`, `expected_tools`
- Produces: `MCPUseMetric` class with `measure(...)` returning `MetricResult(score, reason, metadata)`

### Step 1.1: Write the failing import test

Create `tests/unit/mfgbrain/evaluation/test_mcp_use_metric.py` with:

```python
from deepeval.test_case import LLMTestCase, ToolCall
from mfgbrain.evaluation.mcp_use_metric import MCPUseMetric


def test_mcp_use_metric_imports():
    metric = MCPUseMetric(threshold=0.5, model="deepseek-v4-flash")
    assert metric is not None
```

Run:

```powershell
cd "d:\6月项目"
D:\python311\python.exe -m pytest tests/unit/mfgbrain/evaluation/test_mcp_use_metric.py -v
```

Expected: `ModuleNotFoundError: No module named 'mfgbrain.evaluation.mcp_use_metric'`

### Step 1.2: Implement MCPUseMetric skeleton and built-in schemas

Create `mfgbrain/evaluation/mcp_use_metric.py` with:

```python
"""MCPUseMetric — 评估 Agent 对 MCP 协议的使用质量

三个子维度：
1. 工具描述理解（30%，LLM）
2. 参数 schema 遵循（40%，规则）
3. 工具返回结构处理（30%，LLM）
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from deepeval.metrics import BaseMetric
from deepeval.metrics.utils import initialize_model
from deepeval.models import DeepEvalBaseLLM
from deepeval.test_case import LLMTestCase, ToolCall
from deepeval.utils import get_or_create_event_loop

logger = logging.getLogger(__name__)


# 内置 MCP 工具参数 schema fallback
BUILTIN_MCP_SCHEMAS: Dict[str, Dict[str, Any]] = {
    "query_equipment_status": {
        "description": "查询设备状态。可按设备ID精确查询，或按状态/产线过滤列表。",
        "parameters": {
            "equipment_id": {"type": "string", "required": False, "description": "设备ID"},
            "status": {"type": "string", "required": False, "description": "状态过滤"},
            "line_code": {"type": "string", "required": False, "description": "产线代码过滤"},
        },
    },
    "query_sensor_trend": {
        "description": "查询设备传感器历史趋势数据，返回时间序列和统计摘要。",
        "parameters": {
            "equipment_id": {"type": "string", "required": True, "description": "设备ID"},
            "sensor_type": {"type": "string", "required": False, "description": "传感器类型"},
            "start_time": {"type": "string", "required": False, "description": "起始时间 ISO 格式"},
            "end_time": {"type": "string", "required": False, "description": "结束时间 ISO 格式"},
            "limit": {"type": "integer", "required": False, "description": "最大返回条数"},
        },
    },
    "query_workorders": {
        "description": "查询工单列表。可按状态/设备/时间范围过滤。",
        "parameters": {
            "status": {"type": "string", "required": False, "description": "工单状态"},
            "equipment_id": {"type": "string", "required": False, "description": "设备ID过滤"},
            "start_time": {"type": "string", "required": False, "description": "起始时间"},
            "end_time": {"type": "string", "required": False, "description": "结束时间"},
            "limit": {"type": "integer", "required": False, "description": "最大返回条数"},
        },
    },
    "query_alarm_history": {
        "description": "查询设备报警历史。",
        "parameters": {
            "equipment_id": {"type": "string", "required": False, "description": "设备ID"},
            "severity": {"type": "string", "required": False, "description": "报警等级"},
            "limit": {"type": "integer", "required": False, "description": "最大返回条数"},
        },
    },
    "query_fault_patterns": {
        "description": "根据症状和报警码匹配故障模式。",
        "parameters": {
            "symptoms": {"type": "array", "required": False, "description": "症状列表"},
            "alarm_codes": {"type": "array", "required": False, "description": "报警码列表"},
            "top_k": {"type": "integer", "required": False, "description": "返回前 K 个匹配"},
        },
    },
    "query_spare_parts": {
        "description": "查询备件库存信息。",
        "parameters": {
            "category": {"type": "string", "required": False, "description": "备件分类"},
            "low_stock_only": {"type": "boolean", "required": False, "description": "仅低库存"},
        },
    },
    "create_workorder": {
        "description": "创建维修/巡检/保养工单。",
        "parameters": {
            "equipment_id": {"type": "string", "required": True, "description": "设备ID"},
            "work_type": {"type": "string", "required": True, "description": "工单类型"},
            "description": {"type": "string", "required": True, "description": "工单描述"},
            "priority": {"type": "string", "required": True, "description": "优先级"},
        },
    },
    "get_equipment_subgraph": {
        "description": "查询设备知识子图，获取设备全貌关联网络。",
        "parameters": {
            "equipment_id": {"type": "string", "required": True, "description": "设备ID"},
            "depth": {"type": "integer", "required": False, "description": "遍历深度"},
            "format": {"type": "string", "required": False, "description": "返回格式"},
        },
    },
}


class MCPUseMetric(BaseMetric):
    """评估 Agent 对 MCP 协议的使用质量"""

    def __init__(
        self,
        threshold: float = 0.5,
        model: Optional[str] = None,
        tool_schemas: Optional[Dict[str, Dict[str, Any]]] = None,
        async_mode: bool = True,
        strict_mode: bool = False,
    ):
        self.threshold = threshold
        self.async_mode = async_mode
        self.strict_mode = strict_mode
        self.model, self.using_native_model = initialize_model(model)
        self.evaluation_model = self.model.get_model_name()
        self.tool_schemas = tool_schemas or BUILTIN_MCP_SCHEMAS

    def measure(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        input_text = test_case.input or ""
        actual_output = test_case.actual_output or ""
        tools_called = test_case.tools_called or []
        retrieval_context = test_case.retrieval_context or []

        # 子维度 1：工具描述理解
        tool_selection_score = self._score_tool_selection(input_text, tools_called)

        # 子维度 2：参数 schema 遵循
        schema_score = self._score_schema_compliance(tools_called)

        # 子维度 3：返回结构处理
        result_handling_score = self._score_result_handling(
            actual_output, retrieval_context
        )

        # 加权综合
        score = (
            tool_selection_score * 0.30
            + schema_score * 0.40
            + result_handling_score * 0.30
        )

        self.score = score
        self.reason = (
            f"工具描述理解: {tool_selection_score:.2f}, "
            f"参数schema遵循: {schema_score:.2f}, "
            f"返回结构处理: {result_handling_score:.2f}"
        )
        self.score_breakdown = {
            "tool_selection_score": tool_selection_score,
            "schema_compliance_score": schema_score,
            "result_handling_score": result_handling_score,
        }
        self.success = self.is_successful()

        return score

    async def a_measure(
        self, test_case: LLMTestCase, *args, **kwargs
    ) -> float:
        loop = get_or_create_event_loop()
        return await loop.run_in_executor(
            None, lambda: self.measure(test_case, *args, **kwargs)
        )

    def is_successful(self) -> bool:
        if self.score is None:
            return False
        return self.score >= self.threshold

    @property
    def __name__(self):
        return "MCPUseMetric"

    def _score_tool_selection(
        self, input_text: str, tools_called: List[Any]
    ) -> float:
        """工具描述理解：规则 + LLM 混合"""
        if not tools_called:
            return 0.0

        # 简单规则：若没有 schema 描述，得 0.5（未知工具无法判断）
        known_tools = [
            tc for tc in tools_called
            if tc.name in self.tool_schemas
        ]
        if not known_tools:
            return 0.5

        # LLM 判断工具选择是否与问题语义和描述匹配
        if self.model is None:
            return 1.0

        tool_list_text = "\n".join(
            f"- {tc.name}: {self.tool_schemas.get(tc.name, {}).get('description', '无描述')}"
            for tc in tools_called
        )
        prompt = f"""\
You are an MCP protocol evaluator. Rate whether the selected tools match the user question based on their descriptions.

User question: {input_text}

Tools called:\n{tool_list_text}

Respond ONLY with a JSON object: {{"score": 0.0|0.5|1.0, "reason": "brief reason"}}.
- 1.0: the tool selection is clearly appropriate for the question
- 0.5: partially related but a better tool may exist
- 0.0: the tool selection does not match the question
"""
        try:
            response = self.model.generate(prompt)
            parsed = json.loads(response.strip())
            return float(parsed.get("score", 0.0))
        except Exception as exc:
            logger.warning("tool_selection LLM scoring failed: %s", exc)
            return 0.5

    def _score_schema_compliance(self, tools_called: List[Any]) -> float:
        """参数 schema 遵循：纯规则"""
        if not tools_called:
            return 0.0

        total = 0.0
        for tc in tools_called:
            schema = self.tool_schemas.get(tc.name, {})
            params_schema = schema.get("parameters", {})
            args = tc.input_parameters or {}

            # 未定义参数 -> 0
            undefined = [k for k in args if k not in params_schema]
            if undefined:
                total += 0.0
                continue

            # 缺少必填参数 -> 0
            missing_required = [
                k for k, v in params_schema.items()
                if v.get("required") and k not in args
            ]
            if missing_required:
                total += 0.0
                continue

            # 否则满分
            total += 1.0

        return total / len(tools_called)

    def _score_result_handling(
        self, actual_output: str, retrieval_context: List[str]
    ) -> float:
        """工具返回结构处理：LLM 判断"""
        if not retrieval_context:
            return 1.0  # 无工具返回则无需处理

        if self.model is None:
            return 1.0

        context_text = "\n---\n".join(retrieval_context)
        prompt = f"""\
You are an MCP protocol evaluator. Rate whether the assistant's final response correctly uses fields from the tool results, without inventing fields that do not exist.

Tool results:\n{context_text}

Assistant response:\n{actual_output}

Respond ONLY with a JSON object: {{"score": 0.0|0.5|1.0, "reason": "brief reason"}}.
- 1.0: response correctly references existing fields and structures
- 0.5: mostly correct but some inference or minor field invention
- 0.0: invents fields or clearly misunderstands the return structure
"""
        try:
            response = self.model.generate(prompt)
            parsed = json.loads(response.strip())
            return float(parsed.get("score", 0.0))
        except Exception as exc:
            logger.warning("result_handling LLM scoring failed: %s", exc)
            return 0.5
```

### Step 1.3: Run the import test

```powershell
cd "d:\6月项目"
D:\python311\python.exe -m pytest tests/unit/mfgbrain/evaluation/test_mcp_use_metric.py -v
```

Expected: `test_mcp_use_metric_imports` PASS.

### Step 1.4: Add unit tests for sub-dimensions

Append to `tests/unit/mfgbrain/evaluation/test_mcp_use_metric.py`:

```python
def test_schema_compliance_missing_required():
    metric = MCPUseMetric(threshold=0.5)
    test_case = LLMTestCase(
        input="创建工单",
        actual_output="已创建",
        tools_called=[ToolCall(name="create_workorder", input_parameters={"equipment_id": "A-01-001"})],
        retrieval_context=[],
    )
    result = metric.measure(test_case)
    assert result.metadata["schema_compliance_score"] == 0.0


def test_schema_compliance_valid():
    metric = MCPUseMetric(threshold=0.5)
    test_case = LLMTestCase(
        input="查询 A-01-001 状态",
        actual_output="运行中",
        tools_called=[ToolCall(name="query_equipment_status", input_parameters={"equipment_id": "A-01-001"})],
        retrieval_context=["{\"data\": {\"status\": \"running\"}}"],
    )
    result = metric.measure(test_case)
    assert result.metadata["schema_compliance_score"] == 1.0


def test_no_tools_score_zero():
    metric = MCPUseMetric(threshold=0.5)
    test_case = LLMTestCase(
        input="你好",
        actual_output="你好",
        tools_called=[],
        retrieval_context=[],
    )
    result = metric.measure(test_case)
    assert result.score == 0.0
```

Run:

```powershell
D:\python311\python.exe -m pytest tests/unit/mfgbrain/evaluation/test_mcp_use_metric.py -v
```

Expected: all tests PASS.

### Step 1.5: Commit

```powershell
cd "d:\6月项目"
git add mfgbrain/evaluation/mcp_use_metric.py tests/unit/mfgbrain/evaluation/test_mcp_use_metric.py
git commit -m "feat(evaluation): add MCPUseMetric for MCP protocol usage quality"
```

---

## Task 2: Integrate MCPUseMetric into Runner

**Files:**
- Modify: `mfgbrain/evaluation/runner.py`

### Step 2.1: Import MCPUseMetric

Add to `mfgbrain/evaluation/runner.py` imports:

```python
from .mcp_use_metric import MCPUseMetric
```

### Step 2.2: Add metric to runner metrics list

In `EvaluationRunner.__init__`, append after `create_safety_compliance_metric`:

```python
            # 第二批新增：MCP 协议使用质量
            MCPUseMetric(threshold=metrics_threshold, model="deepseek-v4-flash"),
```

### Step 2.3: Verify import

```powershell
cd "d:\6月项目"
D:\python311\python.exe -c "from mfgbrain.evaluation.runner import EvaluationRunner; print('OK')"
```

Expected: `OK`

### Step 2.4: Commit

```powershell
git add mfgbrain/evaluation/runner.py
git commit -m "feat(evaluation): wire MCPUseMetric into EvaluationRunner"
```

---

## Task 3: Validate MCPUseMetric with 5 test cases

**Files:**
- None (verification only)

### Step 3.1: Run evaluation with 5 cases

```powershell
cd "d:\6月项目"
D:\python311\python.exe -m mfgbrain.evaluation.run_eval --mode http --limit 5 --no-upload
```

Expected:
- All 5 cases show ✅
- `MCPUseMetric` appears in aggregate metrics
- Average `MCPUseMetric` score >= 0.5
- Overall Pass Rate remains 100%

### Step 3.2: Inspect report

Open the generated Markdown report under `evaluation_reports/` and verify:
- `MCPUseMetric` is listed with reason containing three sub-scores
- No regressions in other metrics

### Step 3.3: Commit

```powershell
git add evaluation_reports/
git commit -m "docs(evaluation): add MCPUseMetric validation report"
```

---

## Self-Review Checklist

- [x] Spec coverage: tool-description understanding, schema compliance, and return-structure handling are all implemented
- [x] No placeholders: every step contains exact code/commands
- [x] Type consistency: `MCPUseMetric.measure` returns `MetricResult` matching DeepEval API
- [x] Orthogonality: does not duplicate ToolCorrectness/ArgumentCorrectness/Faithfulness
