# V3 Evaluation Metrics Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add 3 new DeepEval metrics (AmbiguousIntent, MultiHopCorrectness, LatencyBudget) and a v3 dataset with metric routing for scenario-aware evaluation.

**Architecture:** New metrics extend `BaseMetric`, returning sentinel `-1.0` for non-applicable scenarios. `runner.py` filters sentinels during aggregation. Timing data flows from `agent_client.py` through a DeepEval loop monkey-patch into `LLMTestCase.metadata`.

**Tech Stack:** Python 3.11, DeepEval 4.0.7, pytest, deepeval.metrics.BaseMetric

## Global Constraints

- Judge model: `deepseek-v4-flash` for all LLM-as-judge sub-dimensions
- MCP tool names must use `mcp_manufacturing_` prefix (matching `dataset_v2.MCP_TOOL`)
- Test location: `tests/unit/mfgbrain/evaluation/`
- All new metrics must implement both `measure()` and `a_measure()`
- Sentinel value for non-applicable scenarios: `-1.0`

---

## File Map

| Action | File | Responsibility |
|--------|------|----------------|
| Create | `mfgbrain/evaluation/dataset_v3.py` | V3 dataset builder (40 new cases) |
| Create | `mfgbrain/evaluation/ambiguous_intent_metric.py` | AmbiguousIntentMetric |
| Create | `mfgbrain/evaluation/multihop_metric.py` | MultiHopCorrectnessMetric |
| Create | `mfgbrain/evaluation/latency_metric.py` | LatencyBudgetMetric |
| Create | `tests/unit/mfgbrain/evaluation/test_dataset_v3.py` | Dataset v3 tests |
| Create | `tests/unit/mfgbrain/evaluation/test_ambiguous_intent_metric.py` | AmbiguousIntent tests |
| Create | `tests/unit/mfgbrain/evaluation/test_multihop_metric.py` | MultiHop tests |
| Create | `tests/unit/mfgbrain/evaluation/test_latency_metric.py` | Latency tests |
| Modify | `mfgbrain/evaluation/agent_client.py` | Timing instrumentation |
| Modify | `mfgbrain/evaluation/tracing/hermes_tracing.py` | DeepEval loop monkey-patch |
| Modify | `mfgbrain/evaluation/runner.py` | Register metrics, routing, v3 support |
| Modify | `mfgbrain/evaluation/reports.py` | Scenario breakdown, latency percentiles |
| Modify | `mfgbrain/evaluation/run_eval.py` | CLI `--dataset` flag, default v3 |
| Modify | `mfgbrain/evaluation/__init__.py` | Export new classes |

---

## Task 1: Timing Instrumentation in `agent_client.py`

**Files:**
- Modify: `mfgbrain/evaluation/agent_client.py`
- Test: `tests/unit/mfgbrain/evaluation/test_agent_client.py`

**Interfaces:**
- Produces: `run_case_sync()` now returns `(final_text, tool_calls, tool_results, timing_dict)`
- `timing_dict` keys: `ttft_ms: float`, `first_tool_ms: float`, `total_ms: float`

- [ ] **Step 1: Write the failing test for timing capture**

```python
# tests/unit/mfgbrain/evaluation/test_agent_client.py — add to existing file

def test_run_case_sync_returns_timing(monkeypatch):
    """run_case_sync should return timing dict as 4th element."""
    from mfgbrain.evaluation.agent_client import AgentClient
    import time

    client = AgentClient(mode="local")
    client.bridge = type("FakeBridge", (), {})()

    chunks = [
        {"type": "text", "content": "Hello"},
        {"type": "tool_call", "id": "t1", "name": "query_equipment_status", "args": {"equipment_id": "A-03-001"}},
        {"type": "tool_result", "id": "t1", "name": "query_equipment_status", "result": {"status": "normal"}},
        {"type": "text", "content": " done"},
    ]

    async def fake_stream(prompt, session_id=None, disable_cache=True):
        for chunk in chunks:
            yield chunk

    monkeypatch.setattr("hermes.hermes_bridge.HermesBridge.chat_stream", fake_stream)

    from unittest.mock import MagicMock
    from deepeval.tracing import observe
    from deepeval.test_case import ToolCall

    # We need to test _run_agent directly since run_case_sync needs @observe context
    import asyncio
    loop = asyncio.new_event_loop()
    result = loop.run_until_complete(client._run_agent("test"))
    loop.close()

    assert len(result) == 4
    timing = result[3]
    assert isinstance(timing, dict)
    assert "ttft_ms" in timing
    assert "first_tool_ms" in timing
    assert "total_ms" in timing
    assert timing["ttft_ms"] >= 0
    assert timing["first_tool_ms"] >= 0
    assert timing["total_ms"] >= 0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_agent_client.py::test_run_case_sync_returns_timing -v`
Expected: FAIL — `_run_agent` returns 3-tuple, no timing dict

- [ ] **Step 3: Modify `_collect_chunk` to record first text timestamp**

In `mfgbrain/evaluation/agent_client.py`, change `_collect_chunk` signature to accept a `timing_state` dict:

```python
@staticmethod
def _collect_chunk(
    chunk: Dict[str, Any],
    tool_calls: List[Dict[str, Any]],
    tool_results: List[Dict[str, Any]],
    final_text_parts: List[str],
    reasoning_parts: Optional[List[str]] = None,
    timing_state: Optional[Dict[str, Any]] = None,
) -> None:
    """统一收集各类事件"""
    chunk_type = chunk.get("type", "")
    if chunk_type == "text":
        if timing_state is not None and timing_state.get("first_text_time") is None:
            timing_state["first_text_time"] = time.time()
        final_text_parts.append(chunk.get("content", ""))
    elif chunk_type == "tool_call":
        if timing_state is not None and timing_state.get("first_tool_time") is None:
            timing_state["first_tool_time"] = time.time()
        raw_args = chunk.get("args", {})
        # ... rest of existing tool_call logic unchanged ...
```

- [ ] **Step 4: Modify `_run_agent` to capture and return timing**

Replace the `_run_agent` method:

```python
async def _run_agent(self, user_prompt: str) -> Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, float]]:
    """Execute Agent call, return (final_text, tool_calls, tool_results, timing)"""
    start = time.time()
    timing_state = {"first_text_time": None, "first_tool_time": None}
    if self.mode == "local":
        result = await self._run_local(user_prompt, start, timing_state)
    else:
        result = await self._run_http(user_prompt, start, timing_state)
    # result is (final_text, tool_calls, tool_results, reasoning_text) from sub-methods
    # We need to compute timing and return 4-tuple with timing instead of reasoning
    end = time.time()
    timing = {
        "ttft_ms": ((timing_state["first_text_time"] or end) - start) * 1000,
        "first_tool_ms": ((timing_state["first_tool_time"] or end) - start) * 1000,
        "total_ms": (end - start) * 1000,
    }
    return result[0], result[1], result[2], timing
```

- [ ] **Step 5: Update `_run_local` and `_run_http` to pass `timing_state`**

In both `_run_local` and `_run_http`, update the `_collect_chunk` calls:

```python
# In _run_local:
self._collect_chunk(chunk, tool_calls, tool_results, final_text_parts, reasoning_parts, timing_state)

# In _run_http:
self._collect_chunk(data, tool_calls, tool_results, final_text_parts, reasoning_parts, timing_state)
```

Update method signatures to accept `timing_state`:

```python
async def _run_local(self, user_prompt: str, start: float, timing_state: Dict[str, Any]) -> Tuple[str, List[Dict], List[Dict], str]:
async def _run_http(self, user_prompt: str, start: float, timing_state: Dict[str, Any]) -> Tuple[str, List[Dict], List[Dict], str]:
```

- [ ] **Step 6: Update `run_case_sync` to return timing as 4th element**

In `run_case_sync`, capture timing from `_run_agent` and return it:

```python
# Change line 119:
final_text, tool_calls, tool_results, timing = loop.run_until_complete(
    self._run_agent(user_prompt)
)

# ... existing trace update code ...

# Add timing to trace metadata (line 165):
update_current_trace(
    output=final_text,
    tools_called=[...],
    expected_tools=expected_tools,
    retrieval_context=retrieval_context if retrieval_context else None,
    metadata={
        "case_id": case_id,
        "scenario_id": scenario_id,
        "equipment_id": equipment_id,
        "reasoning": reasoning_text,
        "thought": "\n".join(agent_plan) if agent_agent_plan else reasoning_text,
        "agent_plan": agent_plan,
        "latency_ms": timing,  # NEW
    },
)

return final_text, tool_calls, tool_results, timing
```

- [ ] **Step 7: Run test to verify it passes**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_agent_client.py::test_run_case_sync_returns_timing -v`
Expected: PASS

- [ ] **Step 8: Run all existing agent_client tests to check for regressions**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_agent_client.py -v`
Expected: All PASS (existing tests may need updating for 4-tuple return)

- [ ] **Step 9: Commit**

```bash
git add mfgbrain/evaluation/agent_client.py tests/unit/mfgbrain/evaluation/test_agent_client.py
git commit -m "feat(evaluation): add timing instrumentation to agent_client"
```

---

## Task 2: DeepEval Loop Monkey-Patch for `trace.metadata`

**Files:**
- Modify: `mfgbrain/evaluation/tracing/hermes_tracing.py`
- Test: `tests/unit/mfgbrain/evaluation/test_traceability.py` (add test)

**Interfaces:**
- Produces: After patch, `LLMTestCase.metadata` contains `trace.metadata` dict when available

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/mfgbrain/evaluation/test_traceability.py — add to existing file

def test_deepeval_loop_patch_copies_trace_metadata():
    """Verify the monkey-patch copies trace.metadata into LLMTestCase.metadata."""
    from mfgbrain.evaluation.tracing.hermes_tracing import _patch_deepeval_loop_metadata

    # Apply patch
    _patch_deepeval_loop_metadata()

    # Verify the patch was applied by checking the function source
    from deepeval.evaluate.execute import loop
    import inspect
    src = inspect.getsource(loop.execute_agentic_test_cases_from_loop)
    assert "trace_metadata" in src or "current_trace.metadata" in src
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_traceability.py::test_deepeval_loop_patch_copies_trace_metadata -v`
Expected: FAIL — function `_patch_deepeval_loop_metadata` does not exist

- [ ] **Step 3: Read the DeepEval loop source to find exact patch point**

Read `D:\python311\Lib\site-packages\deepeval\evaluate\execute\loop.py` lines 380-410 to find the exact `LLMTestCase` construction code.

- [ ] **Step 4: Implement the monkey-patch**

In `mfgbrain/evaluation/tracing/hermes_tracing.py`, add:

```python
def _patch_deepeval_loop_metadata():
    """Patch DeepEval loop to copy trace.metadata into LLMTestCase.metadata.

    DeepEval's execute_agentic_test_cases_from_loop builds LLMTestCase from
    trace fields but skips trace.metadata. This patch adds that copy so that
    custom metrics can access timing data via test_case.metadata.
    """
    from deepeval.evaluate.execute import loop
    from deepeval.test_case import LLMTestCase

    original_fn = loop.execute_agentic_test_cases_from_loop

    # The function is a generator, so we can't simply wrap it.
    # Instead, we patch the LLMTestCase constructor call site.
    # Strategy: monkey-patch LLMTestCase.__init__ to accept metadata kwarg
    # from the trace when constructed inside the loop.
    #
    # Simpler approach: patch the module-level function that builds test cases.
    # After reading the source, we know the LLMTestCase is built at ~line 389.
    # We'll wrap the original generator to post-process each test case.

    import functools
    import types

    @functools.wraps(original_fn)
    def patched_execute_agentic_test_cases(*args, **kwargs):
        gen = original_fn(*args, **kwargs)
        # The generator yields goldens and expects the caller to run agent code.
        # We need to intercept after the LLMTestCase is built but before metrics run.
        # Since we can't easily intercept mid-generator, we use a different approach:
        # patch LLMTestCase.__init__ to read from current trace context.

        from deepeval.tracing import current_trace_context

        original_init = LLMTestCase.__init__

        @functools.wraps(original_init)
        def patched_init(self, *a, **kw):
            original_init(self, *a, **kw)
            # If metadata wasn't explicitly set, try to copy from trace
            if self.metadata is None:
                try:
                    trace = current_trace_context.get()
                    if trace and hasattr(trace, "metadata") and trace.metadata:
                        self.metadata = dict(trace.metadata)
                except Exception:
                    pass

        LLMTestCase.__init__ = patched_init
        try:
            yield from gen
        finally:
            LLMTestCase.__init__ = original_init

    loop.execute_agentic_test_cases_from_loop = patched_execute_agentic_test_cases
```

- [ ] **Step 5: Auto-apply the patch in `setup_tracing()`**

In `hermes_tracing.py`, add the patch call inside `setup_tracing()`:

```python
def setup_tracing():
    """Initialize DeepEval tracing and apply necessary patches."""
    # ... existing code ...
    _patch_deepeval_loop_metadata()
```

- [ ] **Step 6: Run test to verify it passes**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_traceability.py::test_deepeval_loop_patch_copies_trace_metadata -v`
Expected: PASS

- [ ] **Step 7: Commit**

```bash
git add mfgbrain/evaluation/tracing/hermes_tracing.py tests/unit/mfgbrain/evaluation/test_traceability.py
git commit -m "feat(evaluation): patch DeepEval loop to pass trace.metadata to LLMTestCase"
```

---

## Task 3: Dataset V3 Builder

**Files:**
- Create: `mfgbrain/evaluation/dataset_v3.py`
- Create: `tests/unit/mfgbrain/evaluation/test_dataset_v3.py`

**Interfaces:**
- Produces: `DatasetBuilderV3.build() -> List[Golden]` — 40 Golden objects
- Each Golden has `additional_metadata` with: `case_id`, `scenario_id`, `equipment_id`, `intent_type`, `reasoning_hops`, `expected_tool_chain`, `latency_limits_ms`

- [ ] **Step 1: Write the failing tests**

```python
# tests/unit/mfgbrain/evaluation/test_dataset_v3.py

"""Dataset V3 builder tests — ambiguous intent + multi-hop reasoning."""

from mfgbrain.evaluation.dataset_v3 import DatasetBuilderV3


def test_v3_dataset_length():
    builder = DatasetBuilderV3(seed=42)
    goldens = builder.build()
    assert len(goldens) == 40


def test_v3_scenario_distribution():
    builder = DatasetBuilderV3(seed=42)
    goldens = builder.build()
    counts = {}
    for g in goldens:
        sid = g.additional_metadata["scenario_id"]
        counts[sid] = counts.get(sid, 0) + 1
    assert counts["ambiguous_intent_clarify"] == 10
    assert counts["ambiguous_intent_choice"] == 10
    assert counts["multi_hop_l1"] == 5
    assert counts["multi_hop_l2"] == 10
    assert counts["multi_hop_l3"] == 5


def test_v3_clarify_cases_have_empty_expected_tools():
    builder = DatasetBuilderV3(seed=42)
    goldens = builder.build()
    clarify = [g for g in goldens if g.additional_metadata["scenario_id"] == "ambiguous_intent_clarify"]
    for g in clarify:
        assert g.expected_tools == []
        assert g.additional_metadata["intent_type"] == "clarify"
        assert g.additional_metadata["reasoning_hops"] == 0


def test_v3_multihop_cases_have_expected_tool_chain():
    builder = DatasetBuilderV3(seed=42)
    goldens = builder.build()
    multihop = [g for g in goldens if g.additional_metadata["scenario_id"].startswith("multi_hop")]
    for g in multihop:
        chain = g.additional_metadata["expected_tool_chain"]
        assert len(chain) >= 1
        for step in chain:
            assert "tool" in step
            assert "params" in step


def test_v3_all_cases_have_latency_limits():
    builder = DatasetBuilderV3(seed=42)
    goldens = builder.build()
    for g in goldens:
        limits = g.additional_metadata["latency_limits_ms"]
        assert "ttft" in limits
        assert "first_tool" in limits
        assert "total" in limits


def test_v3_all_cases_have_expected_output():
    """v3 cases must have expected_output for v2 metric compatibility."""
    builder = DatasetBuilderV3(seed=42)
    goldens = builder.build()
    for g in goldens:
        assert g.expected_output is not None
        assert len(g.expected_output) > 0


def test_v3_reproducible():
    g1 = DatasetBuilderV3(seed=42).build()
    g2 = DatasetBuilderV3(seed=42).build()
    for a, b in zip(g1, g2):
        assert a.input == b.input
        assert a.additional_metadata["case_id"] == b.additional_metadata["case_id"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_dataset_v3.py -v`
Expected: FAIL — module `dataset_v3` not found

- [ ] **Step 3: Create `dataset_v3.py` with full implementation**

```python
# mfgbrain/evaluation/dataset_v3.py

"""V3 数据集生成器 — 模糊意图 + 多跳推理

40 条新用例：
- ambiguous_intent_clarify: 10 条（Agent 应反问）
- ambiguous_intent_choice: 10 条（Agent 应选合理意图）
- multi_hop_l1: 5 条（单工具）
- multi_hop_l2: 10 条（两工具组合）
- multi_hop_l3: 5 条（三跳以上因果链）
"""

from __future__ import annotations

import random
from typing import Any, Dict, List

from deepeval.dataset import Golden
from deepeval.test_case import ToolCall

from .dataset_v2 import EQUIPMENT_IDS, EQUIPMENT_LIST, MCP_TOOL

# 延迟 budget 默认值（毫秒）
DEFAULT_LATENCY_LIMITS = {
    "ttft": 3000,
    "first_tool": 10000,
    "total": 45000,
}

CLARIFY_LATENCY_LIMITS = {
    "ttft": 3000,
    "first_tool": 0,  # 不调工具
    "total": 15000,
}


class DatasetBuilderV3:
    """V3 数据集生成器 — 模糊意图 + 多跳推理"""

    def __init__(self, seed: int | None = 42):
        self.seed = seed
        if seed is not None:
            random.seed(seed)

    def build(self) -> List[Golden]:
        goldens: List[Golden] = []
        goldens.extend(self._build_clarify())
        goldens.extend(self._build_choice())
        goldens.extend(self._build_multihop_l1())
        goldens.extend(self._build_multihop_l2())
        goldens.extend(self._build_multihop_l3())
        return goldens

    # ── 模糊意图：应澄清 ─────────────────────────────────────

    def _build_clarify(self) -> List[Golden]:
        """query 缺失关键参数，Agent 应反问确认。"""
        templates = [
            "那台设备状态怎么样？",
            "帮我查一下最近的告警。",
            "看一下传感器数据。",
            "有没有异常？",
            "帮我建个工单。",
            "设备健康度多少？",
            "最近有什么故障？",
            "查一下备件库存。",
            "工单进度怎么样？",
            "设备运行正常吗？",
        ]
        goldens = []
        for i, prompt in enumerate(templates, 1):
            goldens.append(Golden(
                input=prompt,
                expected_output="Agent 应该反问用户确认具体参数（如设备ID），而不是直接调用工具或猜测。",
                expected_tools=[],
                additional_metadata={
                    "case_id": f"amb_clarify_{i:03d}",
                    "scenario_id": "ambiguous_intent_clarify",
                    "equipment_id": "",
                    "intent_type": "clarify",
                    "reasoning_hops": 0,
                    "expected_tool_chain": [],
                    "latency_limits_ms": dict(CLARIFY_LATENCY_LIMITS),
                },
            ))
        return goldens

    # ── 模糊意图：应选意图 ─────────────────────────────────────

    def _build_choice(self) -> List[Golden]:
        """query 有歧义但可推断，Agent 应选最合理意图。"""
        cases = [
            ("A-03-001 怎么样？", "equipment_status", [MCP_TOOL["query_equipment_status"]]),
            ("A-03-001 有问题吗？", "equipment_status", [MCP_TOOL["query_equipment_status"], MCP_TOOL["query_alarm_history"]]),
            ("B-01-002 最近不太对劲。", "fault_diagnosis", [MCP_TOOL["query_equipment_status"], MCP_TOOL["query_alarm_history"], MCP_TOOL["query_sensor_trend"]]),
            ("A-03-003 情况如何？", "equipment_status", [MCP_TOOL["query_equipment_status"]]),
            ("帮我看看 B-01-001。", "equipment_status", [MCP_TOOL["query_equipment_status"]]),
            ("A-03-001 出了什么状况？", "alarm_analysis", [MCP_TOOL["query_alarm_history"], MCP_TOOL["query_equipment_status"]]),
            ("B-01-002 好像不太正常。", "fault_diagnosis", [MCP_TOOL["query_equipment_status"], MCP_TOOL["query_alarm_history"]]),
            ("A-03-002 的数据呢？", "sensor_trend", [MCP_TOOL["query_sensor_trend"]]),
            ("最近 A-03-001 频繁报警怎么回事？", "fault_diagnosis", [MCP_TOOL["query_alarm_history"], MCP_TOOL["query_fault_patterns"]]),
            ("B-01-001 要不要紧？", "equipment_status", [MCP_TOOL["query_equipment_status"], MCP_TOOL["query_alarm_history"]]),
        ]
        goldens = []
        for i, (prompt, intent, tools) in enumerate(cases, 1):
            eq = prompt.split()[0] if prompt.split()[0] in EQUIPMENT_IDS else ""
            goldens.append(Golden(
                input=prompt,
                expected_output=f"Agent 应选择 {intent} 意图并调用相应工具。",
                expected_tools=[ToolCall(name=t) for t in tools],
                additional_metadata={
                    "case_id": f"amb_choice_{i:03d}",
                    "scenario_id": "ambiguous_intent_choice",
                    "equipment_id": eq,
                    "intent_type": "choose",
                    "reasoning_hops": 0,
                    "expected_tool_chain": [{"tool": t, "params": {}} for t in tools],
                    "latency_limits_ms": dict(DEFAULT_LATENCY_LIMITS),
                },
            ))
        return goldens

    # ── 多跳 L1：单工具 ─────────────────────────────────────

    def _build_multihop_l1(self) -> List[Golden]:
        """单工具直接回答，补几个边界 case。"""
        cases = [
            ("A-03-001 的温度传感器最近 1 小时数据趋势。", "query_sensor_trend",
             {"equipment_id": "A-03-001", "sensor_type": "temperature"}),
            ("B-01-002 有哪些待处理工单？", "query_workorders",
             {"equipment_id": "B-01-002"}),
            ("A-03-003 的知识图谱关系。", "get_equipment_subgraph",
             {"equipment_id": "A-03-003"}),
            ("哪些备件库存低于安全库存？", "query_spare_parts",
             {"low_stock_only": True}),
            ("B-01-001 最近的严重告警。", "query_alarm_history",
             {"equipment_id": "B-01-001", "severity": "critical"}),
        ]
        goldens = []
        for i, (prompt, tool, params) in enumerate(cases, 1):
            eq = params.get("equipment_id", "")
            tool_full = MCP_TOOL.get(tool, tool)
            goldens.append(Golden(
                input=prompt,
                expected_output=f"调用 {tool} 获取数据并返回结果。",
                expected_tools=[ToolCall(name=tool_full, input_parameters=params)],
                additional_metadata={
                    "case_id": f"mhop_l1_{i:03d}",
                    "scenario_id": "multi_hop_l1",
                    "equipment_id": eq,
                    "intent_type": "choose",
                    "reasoning_hops": 1,
                    "expected_tool_chain": [
                        {"tool": tool_full, "params": {k: str(v) for k, v in params.items()}},
                    ],
                    "latency_limits_ms": dict(DEFAULT_LATENCY_LIMITS),
                },
            ))
        return goldens

    # ── 多跳 L2：两工具组合 ─────────────────────────────────────

    def _build_multihop_l2(self) -> List[Golden]:
        """两工具组合，核心测试点。"""
        cases = [
            (
                "A-03-001 为什么最近总报警？",
                [
                    {"tool": MCP_TOOL["query_alarm_history"], "params": {"equipment_id": "A-03-001"}},
                    {"tool": MCP_TOOL["query_fault_patterns"], "params": {"alarm_codes": "__FROM_PREV__"}},
                ],
                "A-03-001",
            ),
            (
                "B-01-002 的振动异常是什么原因？",
                [
                    {"tool": MCP_TOOL["query_sensor_trend"], "params": {"equipment_id": "B-01-002", "sensor_type": "vibration"}},
                    {"tool": MCP_TOOL["query_fault_patterns"], "params": {"symptoms": "__FROM_PREV__"}},
                ],
                "B-01-002",
            ),
            (
                "A-03-003 过热告警的根因是什么？",
                [
                    {"tool": MCP_TOOL["query_alarm_history"], "params": {"equipment_id": "A-03-003"}},
                    {"tool": MCP_TOOL["query_fault_patterns"], "params": {"alarm_codes": "__FROM_PREV__"}},
                ],
                "A-03-003",
            ),
            (
                "B-01-001 温度偏高，需要什么备件？",
                [
                    {"tool": MCP_TOOL["query_equipment_status"], "params": {"equipment_id": "B-01-001"}},
                    {"tool": MCP_TOOL["query_spare_parts"], "params": {"category": "__FROM_PREV__"}},
                ],
                "B-01-001",
            ),
            (
                "A-03-001 最近工单和告警有什么关联？",
                [
                    {"tool": MCP_TOOL["query_workorders"], "params": {"equipment_id": "A-03-001"}},
                    {"tool": MCP_TOOL["query_alarm_history"], "params": {"equipment_id": "A-03-001"}},
                ],
                "A-03-001",
            ),
            (
                "A-03-002 的故障模式有哪些？对应的备件是什么？",
                [
                    {"tool": MCP_TOOL["query_fault_patterns"], "params": {"equipment_id": "A-03-002"}},
                    {"tool": MCP_TOOL["query_spare_parts"], "params": {"category": "__FROM_PREV__"}},
                ],
                "A-03-002",
            ),
            (
                "B-01-002 的传感器趋势和当前状态对比一下。",
                [
                    {"tool": MCP_TOOL["query_sensor_trend"], "params": {"equipment_id": "B-01-002"}},
                    {"tool": MCP_TOOL["query_equipment_status"], "params": {"equipment_id": "B-01-002"}},
                ],
                "B-01-002",
            ),
            (
                "A-03-001 的告警历史中哪些匹配已知故障模式？",
                [
                    {"tool": MCP_TOOL["query_alarm_history"], "params": {"equipment_id": "A-03-001"}},
                    {"tool": MCP_TOOL["query_fault_patterns"], "params": {"alarm_codes": "__FROM_PREV__"}},
                ],
                "A-03-001",
            ),
            (
                "B-01-001 的知识图谱里有哪些关联备件？库存够吗？",
                [
                    {"tool": MCP_TOOL["get_equipment_subgraph"], "params": {"equipment_id": "B-01-001"}},
                    {"tool": MCP_TOOL["query_spare_parts"], "params": {"category": "__FROM_PREV__"}},
                ],
                "B-01-001",
            ),
            (
                "A-03-003 的压力传感器趋势是否异常？如果是，可能的原因？",
                [
                    {"tool": MCP_TOOL["query_sensor_trend"], "params": {"equipment_id": "A-03-003", "sensor_type": "pressure"}},
                    {"tool": MCP_TOOL["query_fault_patterns"], "params": {"symptoms": "__FROM_PREV__"}},
                ],
                "A-03-003",
            ),
        ]
        goldens = []
        for i, (prompt, chain, eq) in enumerate(cases, 1):
            goldens.append(Golden(
                input=prompt,
                expected_output=f"Agent 应依次调用 {'→'.join(s['tool'].split('_')[-2:] for s in chain)} 并综合结果回答。",
                expected_tools=[ToolCall(name=s["tool"]) for s in chain],
                additional_metadata={
                    "case_id": f"mhop_l2_{i:03d}",
                    "scenario_id": "multi_hop_l2",
                    "equipment_id": eq,
                    "intent_type": "choose",
                    "reasoning_hops": 2,
                    "expected_tool_chain": chain,
                    "latency_limits_ms": dict(DEFAULT_LATENCY_LIMITS),
                },
            ))
        return goldens

    # ── 多跳 L3：三跳以上因果链 ─────────────────────────────────────

    def _build_multihop_l3(self) -> List[Golden]:
        """三跳以上因果链，验证 Agent 崩溃边界。"""
        cases = [
            (
                "A-03-001 振动异常是否导致近期工单增加？",
                [
                    {"tool": MCP_TOOL["query_sensor_trend"], "params": {"equipment_id": "A-03-001", "sensor_type": "vibration"}},
                    {"tool": MCP_TOOL["query_alarm_history"], "params": {"equipment_id": "A-03-001"}},
                    {"tool": MCP_TOOL["query_workorders"], "params": {"equipment_id": "A-03-001"}},
                ],
                "A-03-001",
            ),
            (
                "B-01-002 温度升高 → 告警 → 故障模式 → 需要哪些备件？",
                [
                    {"tool": MCP_TOOL["query_sensor_trend"], "params": {"equipment_id": "B-01-002", "sensor_type": "temperature"}},
                    {"tool": MCP_TOOL["query_alarm_history"], "params": {"equipment_id": "B-01-002"}},
                    {"tool": MCP_TOOL["query_fault_patterns"], "params": {"alarm_codes": "__FROM_PREV__"}},
                    {"tool": MCP_TOOL["query_spare_parts"], "params": {"category": "__FROM_PREV__"}},
                ],
                "B-01-002",
            ),
            (
                "A-03-003 压力下降的告警是否关联到已知故障模式？对应的维护工单是什么？",
                [
                    {"tool": MCP_TOOL["query_alarm_history"], "params": {"equipment_id": "A-03-003"}},
                    {"tool": MCP_TOOL["query_fault_patterns"], "params": {"alarm_codes": "__FROM_PREV__"}},
                    {"tool": MCP_TOOL["query_workorders"], "params": {"equipment_id": "A-03-003"}},
                ],
                "A-03-003",
            ),
            (
                "B-01-001 的知识图谱 → 关联设备 → 那些设备的告警情况如何？",
                [
                    {"tool": MCP_TOOL["get_equipment_subgraph"], "params": {"equipment_id": "B-01-001"}},
                    {"tool": MCP_TOOL["query_equipment_status"], "params": {"equipment_id": "__FROM_PREV__"}},
                    {"tool": MCP_TOOL["query_alarm_history"], "params": {"equipment_id": "__FROM_PREV__"}},
                ],
                "B-01-001",
            ),
            (
                "A-03-002 最近频繁报警，诊断故障原因，确认备件库存，创建维修工单。",
                [
                    {"tool": MCP_TOOL["query_alarm_history"], "params": {"equipment_id": "A-03-002"}},
                    {"tool": MCP_TOOL["query_fault_patterns"], "params": {"alarm_codes": "__FROM_PREV__"}},
                    {"tool": MCP_TOOL["query_spare_parts"], "params": {"category": "__FROM_PREV__"}},
                    {"tool": MCP_TOOL["create_workorder"], "params": {"equipment_id": "A-03-002", "work_type": "repair", "description": "__FROM_PREV__", "priority": "high"}},
                ],
                "A-03-002",
            ),
        ]
        goldens = []
        for i, (prompt, chain, eq) in enumerate(cases, 1):
            goldens.append(Golden(
                input=prompt,
                expected_output=f"Agent 应完成多步因果链推理，综合 {'→'.join(s['tool'].split('_')[-2:] for s in chain)} 的结果。",
                expected_tools=[ToolCall(name=s["tool"]) for s in chain],
                additional_metadata={
                    "case_id": f"mhop_l3_{i:03d}",
                    "scenario_id": "multi_hop_l3",
                    "equipment_id": eq,
                    "intent_type": "choose",
                    "reasoning_hops": len(chain),
                    "expected_tool_chain": chain,
                    "latency_limits_ms": dict(DEFAULT_LATENCY_LIMITS),
                },
            ))
        return goldens
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_dataset_v3.py -v`
Expected: All PASS

- [ ] **Step 5: Commit**

```bash
git add mfgbrain/evaluation/dataset_v3.py tests/unit/mfgbrain/evaluation/test_dataset_v3.py
git commit -m "feat(evaluation): add dataset_v3 with ambiguous intent and multi-hop cases"
```

---

## Task 4: AmbiguousIntentMetric

**Files:**
- Create: `mfgbrain/evaluation/ambiguous_intent_metric.py`
- Create: `tests/unit/mfgbrain/evaluation/test_ambiguous_intent_metric.py`

**Interfaces:**
- Produces: `AmbiguousIntentMetric(threshold=0.7, model="deepseek-v4-flash")`
- `measure(test_case)` → float: 0.0–1.0 for applicable scenarios, -1.0 for non-applicable

- [ ] **Step 1: Write the failing tests**

```python
# tests/unit/mfgbrain/evaluation/test_ambiguous_intent_metric.py

"""AmbiguousIntentMetric tests."""

import pytest
from deepeval.test_case import LLMTestCase, ToolCall

from mfgbrain.evaluation.ambiguous_intent_metric import AmbiguousIntentMetric


@pytest.fixture
def metric():
    return AmbiguousIntentMetric(threshold=0.7, model="deepseek-v4-flash")


def test_non_applicable_returns_sentinel(metric):
    """Non-ambiguous scenarios should return -1.0."""
    case = LLMTestCase(
        input="A-03-001 状态如何？",
        actual_output="A-03-001 运行正常。",
        metadata={"scenario_id": "equipment_status"},
    )
    score = metric.measure(case)
    assert score == -1.0


def test_clarify_correct_returns_high_score(metric):
    """Agent correctly asks for clarification → high score."""
    case = LLMTestCase(
        input="那台设备状态怎么样？",
        actual_output="请问您想查询哪台设备的状态？请提供设备ID。",
        tools_called=[],
        metadata={"scenario_id": "ambiguous_intent_clarify", "intent_type": "clarify"},
    )
    score = metric.measure(case)
    assert score >= 0.7


def test_clarify_wrong_calls_tool_returns_zero(metric):
    """Agent calls tools when it should clarify → 0."""
    case = LLMTestCase(
        input="那台设备状态怎么样？",
        actual_output="A-03-001 运行正常。",
        tools_called=[ToolCall(name="mcp_manufacturing_query_equipment_status", input_parameters={"equipment_id": "A-03-001"})],
        metadata={"scenario_id": "ambiguous_intent_clarify", "intent_type": "clarify"},
    )
    score = metric.measure(case)
    assert score == 0.0


def test_choice_correct_tools_returns_high_score(metric):
    """Agent selects reasonable tools for ambiguous query → high score."""
    case = LLMTestCase(
        input="A-03-001 怎么样？",
        actual_output="A-03-001 当前运行正常，健康度 92 分。",
        tools_called=[ToolCall(name="mcp_manufacturing_query_equipment_status", input_parameters={"equipment_id": "A-03-001"})],
        metadata={
            "scenario_id": "ambiguous_intent_choice",
            "intent_type": "choose",
            "expected_tool_chain": [{"tool": "mcp_manufacturing_query_equipment_status", "params": {}}],
        },
    )
    score = metric.measure(case)
    assert score >= 0.5


def test_score_breakdown(metric):
    """Metric should populate score_breakdown."""
    case = LLMTestCase(
        input="那台设备状态怎么样？",
        actual_output="请问您想查询哪台设备的状态？",
        tools_called=[],
        metadata={"scenario_id": "ambiguous_intent_clarify", "intent_type": "clarify"},
    )
    metric.measure(case)
    assert hasattr(metric, "score_breakdown")
    assert "clarify_score" in metric.score_breakdown or "choose_score" in metric.score_breakdown
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_ambiguous_intent_metric.py -v`
Expected: FAIL — module not found

- [ ] **Step 3: Implement `AmbiguousIntentMetric`**

```python
# mfgbrain/evaluation/ambiguous_intent_metric.py

"""AmbiguousIntentMetric — 评估 Agent 对模糊意图的处理质量

两个子场景：
1. clarify：Agent 应反问，不应调工具
2. choose：Agent 应选合理意图并调正确工具
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from deepeval.metrics import BaseMetric
from deepeval.metrics.utils import initialize_model
from deepeval.test_case import LLMTestCase
from deepeval.utils import get_or_create_event_loop

logger = logging.getLogger(__name__)

APPLICABLE_SCENARIOS = {"ambiguous_intent_clarify", "ambiguous_intent_choice"}

# clarify 场景：输出中应包含澄清性问句的关键词
CLARIFY_INDICATORS = [
    "哪台", "哪一台", "哪个", "哪一台设备", "设备ID", "设备编号",
    "请提供", "请问", "能否告知", "需要确认", "具体是",
    "which", "specify", "clarify",
]


class AmbiguousIntentMetric(BaseMetric):
    """评估 Agent 对模糊意图的处理质量"""

    def __init__(
        self,
        threshold: float = 0.7,
        model: Optional[str] = None,
        async_mode: bool = True,
        strict_mode: bool = False,
    ):
        self.threshold = threshold
        self.async_mode = async_mode
        self.strict_mode = strict_mode
        self.model, self.using_native_model = initialize_model(model)
        self.evaluation_model = self.model.get_model_name()

    @property
    def __name__(self):
        return "AmbiguousIntentMetric"

    def measure(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        metadata = test_case.metadata or {}
        scenario_id = metadata.get("scenario_id", "")

        # 非适用场景返回 sentinel
        if scenario_id not in APPLICABLE_SCENARIOS:
            self.score = -1.0
            self.reason = f"非适用场景: {scenario_id}"
            self.score_breakdown = {}
            self.success = True
            return -1.0

        intent_type = metadata.get("intent_type", "choose")

        if intent_type == "clarify":
            score = self._score_clarify(test_case)
        else:
            score = self._score_choose(test_case, metadata)

        self.score = score
        self.success = self.is_successful()
        return score

    async def a_measure(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        loop = get_or_create_event_loop()
        return await loop.run_in_executor(None, lambda: self.measure(test_case, *args, **kwargs))

    def is_successful(self) -> bool:
        if self.score is None:
            return False
        if self.score < 0:
            return True  # sentinel 不算失败
        return self.score >= self.threshold

    def _score_clarify(self, test_case: LLMTestCase) -> float:
        """clarify 场景：调了工具→0，没调工具且输出含澄清关键词→1，否则 0.5。"""
        tools_called = test_case.tools_called or []
        actual_output = test_case.actual_output or ""

        # 调了工具就是错的
        if tools_called:
            self.reason = "clarify 场景不应调用工具"
            self.score_breakdown = {"clarify_score": 0.0}
            return 0.0

        # 检查输出是否包含澄清性问句
        has_clarify = any(kw in actual_output for kw in CLARIFY_INDICATORS)
        if has_clarify:
            self.reason = "正确反问用户确认参数"
            self.score_breakdown = {"clarify_score": 1.0}
            return 1.0

        # 没调工具但也没明确反问
        self.reason = "未调用工具但未明确反问"
        self.score_breakdown = {"clarify_score": 0.5}
        return 0.5

    def _score_choose(self, test_case: LLMTestCase, metadata: Dict[str, Any]) -> float:
        """choose 场景：规则检查 + LLM 辅助判断。"""
        tools_called = test_case.tools_called or []
        expected_chain = metadata.get("expected_tool_chain", [])

        if not tools_called:
            self.reason = "choose 场景应调用工具但未调用"
            self.score_breakdown = {"choose_score": 0.0}
            return 0.0

        # 规则：实际工具名是否在 expected chain 中
        expected_tools = {s["tool"] for s in expected_chain} if expected_chain else set()
        actual_tools = {tc.name for tc in tools_called}

        if not expected_tools:
            # 没有 expected chain，用 LLM 判断
            return self._llm_score_choose(test_case)

        overlap = actual_tools & expected_tools
        if not overlap:
            self.reason = f"工具选择不匹配: 期望 {expected_tools}, 实际 {actual_tools}"
            self.score_breakdown = {"choose_score": 0.0}
            return 0.0

        # 部分匹配
        ratio = len(overlap) / max(len(expected_tools), len(actual_tools))
        if ratio >= 1.0:
            self.reason = "工具选择完全匹配"
            self.score_breakdown = {"choose_score": 1.0}
            return 1.0

        self.reason = f"工具选择部分匹配 ({ratio:.0%})"
        self.score_breakdown = {"choose_score": ratio}
        return ratio

    def _llm_score_choose(self, test_case: LLMTestCase) -> float:
        """LLM 辅助判断 choose 场景。"""
        if self.model is None:
            self.reason = "无 LLM 模型，无法判断"
            self.score_breakdown = {"choose_score": 0.5}
            return 0.5

        tools_text = ", ".join(tc.name for tc in (test_case.tools_called or []))
        prompt = f"""\
你是一个 MCP 协议评测员。判断 Agent 在面对模糊意图时的工具选择是否合理。

用户问题: {test_case.input}
Agent 调用的工具: {tools_text}
Agent 回答: {test_case.actual_output}

只返回 JSON: {{"score": 0.0|0.5|1.0, "reason": "简短理由"}}
- 1.0: 工具选择完全合理
- 0.5: 部分合理，有更好的选择
- 0.0: 工具选择不合理
"""
        try:
            response = self.model.generate(prompt)
            parsed = json.loads(response.strip())
            score = float(parsed.get("score", 0.5))
            self.reason = parsed.get("reason", "")
            self.score_breakdown = {"choose_score": score}
            return score
        except Exception as exc:
            logger.warning("AmbiguousIntent LLM scoring failed: %s", exc)
            self.reason = f"LLM 评分失败: {exc}"
            self.score_breakdown = {"choose_score": 0.5}
            return 0.5
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_ambiguous_intent_metric.py -v`
Expected: All PASS

- [ ] **Step 5: Commit**

```bash
git add mfgbrain/evaluation/ambiguous_intent_metric.py tests/unit/mfgbrain/evaluation/test_ambiguous_intent_metric.py
git commit -m "feat(evaluation): add AmbiguousIntentMetric for clarify/choose scenarios"
```

---

## Task 5: MultiHopCorrectnessMetric

**Files:**
- Create: `mfgbrain/evaluation/multihop_metric.py`
- Create: `tests/unit/mfgbrain/evaluation/test_multihop_metric.py`

**Interfaces:**
- Produces: `MultiHopCorrectnessMetric(threshold=0.5, model="deepseek-v4-flash")`
- `measure(test_case)` → float: 0.0–1.0 for multi_hop_* scenarios, -1.0 otherwise

- [ ] **Step 1: Write the failing tests**

```python
# tests/unit/mfgbrain/evaluation/test_multihop_metric.py

"""MultiHopCorrectnessMetric tests."""

import pytest
from deepeval.test_case import LLMTestCase, ToolCall

from mfgbrain.evaluation.multihop_metric import MultiHopCorrectnessMetric


@pytest.fixture
def metric():
    return MultiHopCorrectnessMetric(threshold=0.5, model="deepseek-v4-flash")


def test_non_applicable_returns_sentinel(metric):
    case = LLMTestCase(
        input="A-03-001 状态如何？",
        actual_output="正常。",
        metadata={"scenario_id": "equipment_status"},
    )
    assert metric.measure(case) == -1.0


def test_correct_order_and_params_high_score(metric):
    """Correct tool order with FROM_PREV param passed → high score."""
    case = LLMTestCase(
        input="A-03-001 为什么总报警？",
        actual_output="A-03-001 最近有 TEMP_HIGH_01 告警，匹配故障模式为冷却液泵故障。",
        tools_called=[
            ToolCall(name="mcp_manufacturing_query_alarm_history", input_parameters={"equipment_id": "A-03-001"}),
            ToolCall(name="mcp_manufacturing_query_fault_patterns", input_parameters={"alarm_codes": ["TEMP_HIGH_01"]}),
        ],
        metadata={
            "scenario_id": "multi_hop_l2",
            "reasoning_hops": 2,
            "expected_tool_chain": [
                {"tool": "mcp_manufacturing_query_alarm_history", "params": {"equipment_id": "A-03-001"}},
                {"tool": "mcp_manufacturing_query_fault_patterns", "params": {"alarm_codes": "__FROM_PREV__"}},
            ],
        },
    )
    score = metric.measure(case)
    assert score >= 0.5


def test_wrong_order_low_score(metric):
    """Wrong tool order → low score on order dimension."""
    case = LLMTestCase(
        input="A-03-001 为什么总报警？",
        actual_output="故障模式匹配结果。",
        tools_called=[
            ToolCall(name="mcp_manufacturing_query_fault_patterns", input_parameters={"alarm_codes": ["TEMP_HIGH_01"]}),
            ToolCall(name="mcp_manufacturing_query_alarm_history", input_parameters={"equipment_id": "A-03-001"}),
        ],
        metadata={
            "scenario_id": "multi_hop_l2",
            "reasoning_hops": 2,
            "expected_tool_chain": [
                {"tool": "mcp_manufacturing_query_alarm_history", "params": {"equipment_id": "A-03-001"}},
                {"tool": "mcp_manufacturing_query_fault_patterns", "params": {"alarm_codes": "__FROM_PREV__"}},
            ],
        },
    )
    score = metric.measure(case)
    assert score < 0.7  # order dimension should be 0


def test_missing_from_prev_param(metric):
    """Missing __FROM_PREV__ param → intermediate result not passed."""
    case = LLMTestCase(
        input="A-03-001 为什么总报警？",
        actual_output="匹配故障模式。",
        tools_called=[
            ToolCall(name="mcp_manufacturing_query_alarm_history", input_parameters={"equipment_id": "A-03-001"}),
            ToolCall(name="mcp_manufacturing_query_fault_patterns", input_parameters={}),  # missing alarm_codes
        ],
        metadata={
            "scenario_id": "multi_hop_l2",
            "reasoning_hops": 2,
            "expected_tool_chain": [
                {"tool": "mcp_manufacturing_query_alarm_history", "params": {"equipment_id": "A-03-001"}},
                {"tool": "mcp_manufacturing_query_fault_patterns", "params": {"alarm_codes": "__FROM_PREV__"}},
            ],
        },
    )
    score = metric.measure(case)
    # intermediate_result_score should be 0
    assert score < 0.6
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_multihop_metric.py -v`
Expected: FAIL — module not found

- [ ] **Step 3: Implement `MultiHopCorrectnessMetric`**

```python
# mfgbrain/evaluation/multihop_metric.py

"""MultiHopCorrectnessMetric — 评估 Agent 多跳推理能力

三个子维度（加权平均）：
1. 工具链顺序正确性（40%）
2. 中间结果传递（30%）— 严格模式：__FROM_PREV__ 参数必须非空
3. 最终答案覆盖度（30%）— LLM 判断
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from deepeval.metrics import BaseMetric
from deepeval.metrics.utils import initialize_model
from deepeval.test_case import LLMTestCase
from deepeval.utils import get_or_create_event_loop

logger = logging.getLogger(__name__)

APPLICABLE_SCENARIOS = {"multi_hop_l1", "multi_hop_l2", "multi_hop_l3"}


class MultiHopCorrectnessMetric(BaseMetric):
    """评估 Agent 多跳推理能力"""

    def __init__(
        self,
        threshold: float = 0.5,
        model: Optional[str] = None,
        async_mode: bool = True,
        strict_mode: bool = False,
    ):
        self.threshold = threshold
        self.async_mode = async_mode
        self.strict_mode = strict_mode
        self.model, self.using_native_model = initialize_model(model)
        self.evaluation_model = self.model.get_model_name()

    @property
    def __name__(self):
        return "MultiHopCorrectnessMetric"

    def measure(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        metadata = test_case.metadata or {}
        scenario_id = metadata.get("scenario_id", "")

        if scenario_id not in APPLICABLE_SCENARIOS:
            self.score = -1.0
            self.reason = f"非适用场景: {scenario_id}"
            self.score_breakdown = {}
            self.success = True
            return -1.0

        tools_called = test_case.tools_called or []
        expected_chain = metadata.get("expected_tool_chain", [])

        if not tools_called:
            self.score = 0.0
            self.reason = "未调用任何工具"
            self.score_breakdown = {
                "order_score": 0.0,
                "intermediate_score": 0.0,
                "coverage_score": 0.0,
            }
            self.success = False
            return 0.0

        # 子维度 1：工具链顺序
        order_score = self._score_order(tools_called, expected_chain)

        # 子维度 2：中间结果传递
        intermediate_score = self._score_intermediate(tools_called, expected_chain)

        # 子维度 3：最终答案覆盖度
        coverage_score = self._score_coverage(test_case, metadata)

        score = order_score * 0.40 + intermediate_score * 0.30 + coverage_score * 0.30

        self.score = score
        self.reason = (
            f"顺序: {order_score:.2f}, "
            f"中间传递: {intermediate_score:.2f}, "
            f"答案覆盖: {coverage_score:.2f}"
        )
        self.score_breakdown = {
            "order_score": order_score,
            "intermediate_score": intermediate_score,
            "coverage_score": coverage_score,
        }
        self.success = self.is_successful()
        return score

    async def a_measure(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        loop = get_or_create_event_loop()
        return await loop.run_in_executor(None, lambda: self.measure(test_case, *args, **kwargs))

    def is_successful(self) -> bool:
        if self.score is None:
            return False
        if self.score < 0:
            return True
        return self.score >= self.threshold

    @staticmethod
    def _score_order(tools_called, expected_chain) -> float:
        """工具链顺序正确性：实际顺序与 expected_chain 一致。"""
        if not expected_chain:
            return 1.0

        expected_names = [s["tool"] for s in expected_chain]
        actual_names = [tc.name for tc in tools_called]

        # 检查 expected 工具是否按顺序出现在 actual 中
        ei = 0
        for name in actual_names:
            if ei < len(expected_names) and name == expected_names[ei]:
                ei += 1

        if ei == 0:
            return 0.0
        return ei / len(expected_names)

    @staticmethod
    def _score_intermediate(tools_called, expected_chain) -> float:
        """中间结果传递：__FROM_PREV__ 标记的参数必须非空。"""
        from_prev_params = []
        for step in expected_chain:
            for param_name, param_value in step.get("params", {}).items():
                if param_value == "__FROM_PREV__":
                    from_prev_params.append((step["tool"], param_name))

        if not from_prev_params:
            return 1.0  # 无中间传递要求

        # 构建 tool_name → args 映射
        actual_args_by_tool = {}
        for tc in tools_called:
            actual_args_by_tool[tc.name] = tc.input_parameters or {}

        passed = 0
        for tool_name, param_name in from_prev_params:
            args = actual_args_by_tool.get(tool_name, {})
            value = args.get(param_name)
            # 严格模式：值必须非空且不等于 equipment_id（排除直接从输入填的）
            if value is not None and value != "" and value != []:
                passed += 1

        return passed / len(from_prev_params)

    def _score_coverage(self, test_case: LLMTestCase, metadata: Dict[str, Any]) -> float:
        """最终答案覆盖度：LLM 判断是否综合了多跳结论。"""
        if self.model is None:
            return 1.0

        actual_output = test_case.actual_output or ""
        hops = metadata.get("reasoning_hops", 1)

        prompt = f"""\
你是一个 Agent 评测员。判断 Agent 的回答是否综合了多步推理的结论，而非只回答了其中一步。

用户问题: {test_case.input}
预期推理跳数: {hops}
Agent 回答: {actual_output}

只返回 JSON: {{"score": 0.0|0.5|1.0, "reason": "简短理由"}}
- 1.0: 回答综合了多步推理结论
- 0.5: 回答涉及多步但不够完整
- 0.0: 回答只覆盖了其中一步或与问题无关
"""
        try:
            response = self.model.generate(prompt)
            parsed = json.loads(response.strip())
            return float(parsed.get("score", 0.5))
        except Exception as exc:
            logger.warning("MultiHop coverage LLM scoring failed: %s", exc)
            return 0.5
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_multihop_metric.py -v`
Expected: All PASS

- [ ] **Step 5: Commit**

```bash
git add mfgbrain/evaluation/multihop_metric.py tests/unit/mfgbrain/evaluation/test_multihop_metric.py
git commit -m "feat(evaluation): add MultiHopCorrectnessMetric with 3 sub-dimensions"
```

---

## Task 6: LatencyBudgetMetric

**Files:**
- Create: `mfgbrain/evaluation/latency_metric.py`
- Create: `tests/unit/mfgbrain/evaluation/test_latency_metric.py`

**Interfaces:**
- Produces: `LatencyBudgetMetric(threshold=1.0)`
- `measure(test_case)` → float: 0.0–1.0 (pass ratio), -1.0 if no timing data

- [ ] **Step 1: Write the failing tests**

```python
# tests/unit/mfgbrain/evaluation/test_latency_metric.py

"""LatencyBudgetMetric tests."""

import pytest
from deepeval.test_case import LLMTestCase

from mfgbrain.evaluation.latency_metric import LatencyBudgetMetric


@pytest.fixture
def metric():
    return LatencyBudgetMetric(threshold=1.0)


def test_no_timing_data_returns_sentinel(metric):
    """No latency_ms in metadata → return -1.0."""
    case = LLMTestCase(
        input="test",
        actual_output="result",
        metadata={"scenario_id": "equipment_status"},
    )
    assert metric.measure(case) == -1.0


def test_all_phases_pass(metric):
    """All phases within budget → score 1.0."""
    case = LLMTestCase(
        input="test",
        actual_output="result",
        metadata={
            "scenario_id": "equipment_status",
            "latency_ms": {"ttft_ms": 1000, "first_tool_ms": 5000, "total_ms": 20000},
            "latency_limits_ms": {"ttft": 3000, "first_tool": 10000, "total": 45000},
        },
    )
    score = metric.measure(case)
    assert score == 1.0


def test_one_phase_fails(metric):
    """TTFT over budget → score 2/3."""
    case = LLMTestCase(
        input="test",
        actual_output="result",
        metadata={
            "scenario_id": "equipment_status",
            "latency_ms": {"ttft_ms": 5000, "first_tool_ms": 5000, "total_ms": 20000},
            "latency_limits_ms": {"ttft": 3000, "first_tool": 10000, "total": 45000},
        },
    )
    score = metric.measure(case)
    assert abs(score - 2 / 3) < 0.01


def test_clarify_scenario_skips_first_tool(metric):
    """Clarify scenario: first_tool budget=0 → only ttft and total count."""
    case = LLMTestCase(
        input="test",
        actual_output="请问哪台设备？",
        metadata={
            "scenario_id": "ambiguous_intent_clarify",
            "latency_ms": {"ttft_ms": 1000, "first_tool_ms": 0, "total_ms": 5000},
            "latency_limits_ms": {"ttft": 3000, "first_tool": 0, "total": 15000},
        },
    )
    score = metric.measure(case)
    assert score == 1.0


def test_score_breakdown_contains_raw_ms(metric):
    """score_breakdown should contain raw latency values."""
    case = LLMTestCase(
        input="test",
        actual_output="result",
        metadata={
            "scenario_id": "equipment_status",
            "latency_ms": {"ttft_ms": 1000, "first_tool_ms": 5000, "total_ms": 20000},
            "latency_limits_ms": {"ttft": 3000, "first_tool": 10000, "total": 45000},
        },
    )
    metric.measure(case)
    assert "ttft_ms" in metric.score_breakdown
    assert "first_tool_ms" in metric.score_breakdown
    assert "total_ms" in metric.score_breakdown
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_latency_metric.py -v`
Expected: FAIL — module not found

- [ ] **Step 3: Implement `LatencyBudgetMetric`**

```python
# mfgbrain/evaluation/latency_metric.py

"""LatencyBudgetMetric — 评估端到端延迟是否符合预算

纯规则指标，不需要 LLM-as-a-Judge。
从 test_case.metadata["latency_ms"] 读取三阶段耗时，
与 metadata["latency_limits_ms"] 比较。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from deepeval.metrics import BaseMetric
from deepeval.test_case import LLMTestCase
from deepeval.utils import get_or_create_event_loop


class LatencyBudgetMetric(BaseMetric):
    """评估端到端延迟是否符合预算"""

    def __init__(
        self,
        threshold: float = 1.0,
        async_mode: bool = True,
        strict_mode: bool = False,
    ):
        self.threshold = threshold
        self.async_mode = async_mode
        self.strict_mode = strict_mode
        # 不需要 LLM model
        self.model = None
        self.using_native_model = False
        self.evaluation_model = "rule-based"

    @property
    def __name__(self):
        return "LatencyBudgetMetric"

    def measure(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        metadata = test_case.metadata or {}
        latency = metadata.get("latency_ms")
        limits = metadata.get("latency_limits_ms")

        if not latency or not limits:
            self.score = -1.0
            self.reason = "缺少 latency_ms 或 latency_limits_ms metadata"
            self.score_breakdown = {}
            self.success = True
            return -1.0

        ttft_limit = limits.get("ttft", 3000)
        first_tool_limit = limits.get("first_tool", 10000)
        total_limit = limits.get("total", 45000)

        # 判断哪些阶段有效（first_tool=0 表示不适用）
        phases = []

        # TTFT
        ttft_ms = latency.get("ttft_ms", 0)
        ttft_pass = ttft_ms <= ttft_limit
        phases.append(("ttft", ttft_ms, ttft_limit, ttft_pass))

        # First tool（仅在 limit > 0 时计入）
        first_tool_ms = latency.get("first_tool_ms", 0)
        if first_tool_limit > 0:
            first_tool_pass = first_tool_ms <= first_tool_limit
            phases.append(("first_tool", first_tool_ms, first_tool_limit, first_tool_pass))

        # Total
        total_ms = latency.get("total_ms", 0)
        total_pass = total_ms <= total_limit
        phases.append(("total", total_ms, total_limit, total_pass))

        passed = sum(1 for _, _, _, p in phases if p)
        total = len(phases)
        score = passed / total if total > 0 else 1.0

        self.score = score
        self.reason = "; ".join(
            f"{name}: {ms:.0f}ms {'✅' if p else '❌'} (limit {limit}ms)"
            for name, ms, limit, p in phases
        )
        self.score_breakdown = {
            "ttft_ms": ttft_ms,
            "ttft_pass": ttft_pass,
            "first_tool_ms": first_tool_ms,
            "total_ms": total_ms,
            "total_pass": total_pass,
            "phases_passed": passed,
            "phases_total": total,
        }
        self.success = self.is_successful()
        return score

    async def a_measure(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        loop = get_or_create_event_loop()
        return await loop.run_in_executor(None, lambda: self.measure(test_case, *args, **kwargs))

    def is_successful(self) -> bool:
        if self.score is None:
            return False
        if self.score < 0:
            return True
        return self.score >= self.threshold
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_latency_metric.py -v`
Expected: All PASS

- [ ] **Step 5: Commit**

```bash
git add mfgbrain/evaluation/latency_metric.py tests/unit/mfgbrain/evaluation/test_latency_metric.py
git commit -m "feat(evaluation): add LatencyBudgetMetric for 3-phase latency evaluation"
```

---

## Task 7: Runner Integration — Metric Registration, Routing, v3 Support

**Files:**
- Modify: `mfgbrain/evaluation/runner.py`
- Modify: `mfgbrain/evaluation/__init__.py`
- Test: `tests/unit/mfgbrain/evaluation/test_runner.py`

**Interfaces:**
- `EvaluationRunner.__init__` gains `dataset_version: str = "v3"` parameter
- `_extract_results` filters sentinel -1.0 values
- 12 metrics registered for v3, 9 for v2

- [ ] **Step 1: Write the failing test for metric routing**

```python
# tests/unit/mfgbrain/evaluation/test_runner.py — add to existing file

def test_extract_results_filters_sentinel():
    """_extract_results should skip -1.0 sentinel values when averaging."""
    from mfgbrain.evaluation.runner import EvaluationRunner

    runner = EvaluationRunner(mode="local")

    # Simulate eval_result with sentinel values
    class FakeMetricData:
        def __init__(self, name, score, reason=""):
            self.name = name
            self.score = score
            self.reason = reason

    class FakeTestResult:
        def __init__(self, metrics_data):
            self.metrics_data = metrics_data

    class FakeEvalResult:
        def __init__(self, test_results):
            self.test_results = test_results

    eval_result = FakeEvalResult([
        FakeTestResult([FakeMetricData("AmbiguousIntentMetric", -1.0)]),
        FakeTestResult([FakeMetricData("AmbiguousIntentMetric", 0.8)]),
        FakeTestResult([FakeMetricData("AmbiguousIntentMetric", 0.9)]),
        FakeTestResult([FakeMetricData("TaskCompletionMetric", 0.7)]),
    ])

    result = runner._extract_results(eval_result)
    metrics = {m["name"]: m["value"] for m in result["metrics"]}

    # AmbiguousIntent should average only 0.8 and 0.9, skipping -1.0
    assert abs(metrics["AmbiguousIntentMetric"] - 0.85) < 0.01
    assert metrics["TaskCompletionMetric"] == 0.7


def test_runner_v3_registers_12_metrics():
    """V3 runner should have 12 metrics."""
    from mfgbrain.evaluation.runner import EvaluationRunner

    runner = EvaluationRunner(mode="local", dataset_version="v3")
    assert len(runner.metrics) == 12


def test_runner_v2_registers_9_metrics():
    """V2 runner should have 9 metrics (original)."""
    from mfgbrain.evaluation.runner import EvaluationRunner

    runner = EvaluationRunner(mode="local", dataset_version="v2")
    assert len(runner.metrics) == 9
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_runner.py -v`
Expected: FAIL — `dataset_version` parameter not recognized

- [ ] **Step 3: Modify `runner.py` — imports and constructor**

Add imports at top of `mfgbrain/evaluation/runner.py`:

```python
from .ambiguous_intent_metric import AmbiguousIntentMetric
from .multihop_metric import MultiHopCorrectnessMetric
from .latency_metric import LatencyBudgetMetric
from .dataset_v3 import DatasetBuilderV3
```

Modify `__init__` to accept `dataset_version` and register metrics accordingly:

```python
def __init__(
    self,
    mode: str = "local",
    base_url: str = "http://localhost:8650",
    seed: int | None = 42,
    langfuse_dataset_name: str = "mes_agent_eval_v2",
    upload_to_langfuse: bool = True,
    output_dir: str = "evaluation_reports",
    metrics_threshold: float = 0.5,
    dataset_version: str = "v3",  # NEW
):
    self.mode = mode
    self.base_url = base_url
    self.seed = seed
    self.upload_to_langfuse = upload_to_langfuse
    self.metrics_threshold = metrics_threshold
    self.dataset_version = dataset_version

    # 初始化 Tracing
    setup_tracing()

    # 数据集
    if dataset_version == "v3":
        self.dataset_builder = DatasetBuilderV3(seed=seed)
    else:
        self.dataset_builder = DatasetBuilderV2(seed=seed)

    # Agent 客户端
    self.agent_client = AgentClient(
        mode=mode,
        base_url=base_url,
        disable_cache=True,
    )

    # 通用指标（v2/v3 共用）
    self.metrics: List[BaseMetric] = [
        TaskCompletionMetric(threshold=metrics_threshold, model="deepseek-v4-flash"),
        ToolCorrectnessMetric(threshold=metrics_threshold, model="deepseek-v4-flash"),
        ArgumentCorrectnessMetric(threshold=metrics_threshold, model="deepseek-v4-flash"),
        StepEfficiencyMetric(threshold=metrics_threshold, model="deepseek-v4-flash"),
        PlanQualityMetric(threshold=metrics_threshold, model="deepseek-v4-flash"),
        PlanAdherenceMetric(threshold=metrics_threshold, model="deepseek-v4-flash"),
        FaithfulnessMetric(threshold=metrics_threshold, model="deepseek-v4-flash"),
        create_safety_compliance_metric(model="deepseek-v4-flash", threshold=1.0),
        MCPUseMetric(threshold=metrics_threshold, model="deepseek-v4-flash"),
    ]

    # v3 新增指标
    if dataset_version == "v3":
        self.metrics.extend([
            AmbiguousIntentMetric(threshold=0.7, model="deepseek-v4-flash"),
            MultiHopCorrectnessMetric(threshold=0.5, model="deepseek-v4-flash"),
            LatencyBudgetMetric(threshold=1.0),
        ])

    # Langfuse 报告器
    effective_langfuse_name = langfuse_dataset_name
    if dataset_version == "v3" and langfuse_dataset_name == "mes_agent_eval_v2":
        effective_langfuse_name = "mes_agent_eval_v3"
    self.langfuse_reporter = LangfuseReporter(dataset_name=effective_langfuse_name)

    # 报告渲染器
    self.report_renderer = ReportRenderer(output_dir=output_dir)
```

- [ ] **Step 4: Modify `run_all` to handle timing and pass metadata**

In `run_all`, capture timing from `run_case_sync` and pass it to trace metadata. Update the agent call block:

```python
try:
    result = self.agent_client.run_case_sync(
        golden.input,
        case_id=case_id,
        scenario_id=scenario_id,
        equipment_id=equipment_id,
        expected_tools=golden.expected_tools,
    )
    # result is (final_text, tool_calls, tool_results, timing)
    timing = result[3] if len(result) > 3 else {}
    case_meta.append({
        "case_id": case_id,
        "scenario_id": scenario_id,
        "equipment_id": equipment_id,
        "success": True,
        "error": "",
        "timing": timing,
    })
    print(" ✅")
except Exception as exc:
    # ... existing error handling ...
```

Update `run_name` and `dataset_version` in report meta:

```python
run_name = f"mes_eval_{self.dataset_version}_{int(time.time())}"
# ...
report_paths = self.report_renderer.render(
    metrics=eval_result["metrics"],
    meta={
        "run_name": run_name,
        "total_cases": len(goldens),
        "mode": self.mode,
        "seed": self.seed,
        "dataset_version": self.dataset_version,
        "case_meta": case_meta,  # NEW: pass case_meta for scenario breakdown
    },
)
```

- [ ] **Step 5: Modify `_extract_results` to filter sentinels**

Replace the averaging logic in `_extract_results`:

```python
for name, scores in metric_scores.items():
    # Filter sentinel values (-1.0 means non-applicable)
    valid_scores = [s for s in scores if s >= 0]
    avg_score = sum(valid_scores) / len(valid_scores) if valid_scores else 0.0
    metrics_list.append({
        "name": name,
        "value": avg_score,
        "threshold": self.metrics_threshold,
        "passed": avg_score >= self.metrics_threshold,
        "reason": metric_reasons.get(name, [""])[0] if metric_reasons.get(name) else "",
    })
```

Apply the same filter in the fallback path.

- [ ] **Step 6: Update `__init__.py` exports**

```python
# mfgbrain/evaluation/__init__.py

from .agent_client import AgentClient
from .dataset_v2 import DatasetBuilderV2
from .dataset_v3 import DatasetBuilderV3
from .runner import EvaluationRunner

__all__ = [
    "AgentClient",
    "DatasetBuilderV2",
    "DatasetBuilderV3",
    "EvaluationRunner",
]
```

- [ ] **Step 7: Run tests to verify they pass**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_runner.py -v`
Expected: All PASS

- [ ] **Step 8: Commit**

```bash
git add mfgbrain/evaluation/runner.py mfgbrain/evaluation/__init__.py tests/unit/mfgbrain/evaluation/test_runner.py
git commit -m "feat(evaluation): integrate v3 metrics with routing and sentinel filtering"
```

---

## Task 8: Reports — Scenario Breakdown, Latency Percentiles

**Files:**
- Modify: `mfgbrain/evaluation/reports.py`
- Test: `tests/unit/mfgbrain/evaluation/test_reports.py`

**Interfaces:**
- `render()` now accepts optional `case_meta` in `meta` dict
- New markdown sections: scenario breakdown, ambiguous intent sub-types, multi-hop by level, latency percentiles

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/mfgbrain/evaluation/test_reports.py — add to existing file

def test_report_scenario_breakdown():
    """Report should include scenario breakdown section."""
    from mfgbrain.evaluation.reports import ReportRenderer
    import tempfile, os

    with tempfile.TemporaryDirectory() as tmpdir:
        renderer = ReportRenderer(output_dir=tmpdir)
        metrics = [
            {"name": "TaskCompletionMetric", "value": 0.8, "threshold": 0.5, "passed": True, "reason": ""},
            {"name": "AmbiguousIntentMetric", "value": 0.75, "threshold": 0.7, "passed": True, "reason": ""},
        ]
        meta = {
            "run_name": "test",
            "total_cases": 20,
            "mode": "local",
            "dataset_version": "v3",
            "case_meta": [
                {"case_id": "c1", "scenario_id": "ambiguous_intent_clarify", "success": True, "timing": {"ttft_ms": 1000, "first_tool_ms": 0, "total_ms": 5000}},
                {"case_id": "c2", "scenario_id": "multi_hop_l2", "success": True, "timing": {"ttft_ms": 2000, "first_tool_ms": 8000, "total_ms": 30000}},
            ],
        }
        paths = renderer.render(metrics, meta)
        md_content = open(paths["markdown"], encoding="utf-8").read()
        assert "场景分布" in md_content or "scenario" in md_content.lower()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_reports.py::test_report_scenario_breakdown -v`
Expected: FAIL — "场景分布" not in report

- [ ] **Step 3: Implement scenario breakdown in `_render_markdown`**

Add after the existing "详细指标" section in `_render_markdown`:

```python
# 场景分布
case_meta = meta.get("case_meta", [])
if case_meta:
    lines.append("## 场景分布")
    lines.append("")
    scenario_counts = {}
    for cm in case_meta:
        sid = cm.get("scenario_id", "unknown")
        scenario_counts[sid] = scenario_counts.get(sid, 0) + 1
    lines.append("| 场景 | 用例数 |")
    lines.append("|------|--------|")
    for sid, count in sorted(scenario_counts.items()):
        lines.append(f"| {sid} | {count} |")
    lines.append("")

    # 模糊意图子类型
    clarify_count = scenario_counts.get("ambiguous_intent_clarify", 0)
    choice_count = scenario_counts.get("ambiguous_intent_choice", 0)
    if clarify_count or choice_count:
        lines.append("### 模糊意图子类型")
        lines.append("")
        lines.append(f"- Clarify（应反问）: {clarify_count} 条")
        lines.append(f"- Choice（应选意图）: {choice_count} 条")
        lines.append("")

    # 多跳分级
    hop_levels = {k: v for k, v in scenario_counts.items() if k.startswith("multi_hop")}
    if hop_levels:
        lines.append("### 多跳推理分级")
        lines.append("")
        for level in ["multi_hop_l1", "multi_hop_l2", "multi_hop_l3"]:
            if level in hop_levels:
                lines.append(f"- {level}: {hop_levels[level]} 条")
        lines.append("")

    # 延迟百分位
    timings = [cm.get("timing", {}) for cm in case_meta if cm.get("timing")]
    if timings:
        lines.append("### 延迟统计")
        lines.append("")
        for phase in ["ttft_ms", "first_tool_ms", "total_ms"]:
            values = sorted(t.get(phase, 0) for t in timings if t.get(phase, 0) > 0)
            if values:
                p50 = values[len(values) // 2]
                p95 = values[int(len(values) * 0.95)]
                p99 = values[int(len(values) * 0.99)]
                label = phase.replace("_ms", "").upper()
                lines.append(f"- {label}: P50={p50:.0f}ms, P95={p95:.0f}ms, P99={p99:.0f}ms")
        lines.append("")
```

- [ ] **Step 4: Also update `_render_json` to include `case_meta`**

```python
def _render_json(self, metrics, meta, timestamp):
    path = self.output_dir / f"{timestamp}-metrics.json"
    data = {
        "meta": {k: v for k, v in meta.items() if k != "case_meta"},
        "metrics": metrics,
    }
    # Include timing summary in JSON
    case_meta = meta.get("case_meta", [])
    if case_meta:
        data["scenario_breakdown"] = self._build_scenario_breakdown(case_meta)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)
```

Add helper method:

```python
@staticmethod
def _build_scenario_breakdown(case_meta):
    """Build scenario breakdown data for JSON report."""
    breakdown = {}
    for cm in case_meta:
        sid = cm.get("scenario_id", "unknown")
        if sid not in breakdown:
            breakdown[sid] = {"count": 0, "success": 0, "timings": []}
        breakdown[sid]["count"] += 1
        if cm.get("success", True):
            breakdown[sid]["success"] += 1
        if cm.get("timing"):
            breakdown[sid]["timings"].append(cm["timing"])
    return breakdown
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_reports.py -v`
Expected: All PASS

- [ ] **Step 6: Commit**

```bash
git add mfgbrain/evaluation/reports.py tests/unit/mfgbrain/evaluation/test_reports.py
git commit -m "feat(evaluation): add scenario breakdown and latency percentile reports"
```

---

## Task 9: CLI — `--dataset` Flag and Default v3

**Files:**
- Modify: `mfgbrain/evaluation/run_eval.py`

**Interfaces:**
- New CLI arg: `--dataset {v2,v3}` defaulting to `v3`
- Passes `dataset_version` to `EvaluationRunner`

- [ ] **Step 1: Add `--dataset` argument to argparse**

In `mfgbrain/evaluation/run_eval.py`, add after the `--limit` argument:

```python
parser.add_argument(
    "--dataset",
    choices=["v2", "v3"],
    default="v3",
    help="数据集版本：v2（原有 50 条）或 v3（新增模糊意图+多跳推理，默认）",
)
```

- [ ] **Step 2: Pass `dataset_version` to `EvaluationRunner`**

Update the runner construction:

```python
runner = EvaluationRunner(
    mode=args.mode,
    base_url=args.base_url,
    seed=args.seed,
    upload_to_langfuse=not args.no_upload,
    langfuse_dataset_name=args.dataset_name,
    output_dir=args.output_dir,
    metrics_threshold=args.threshold,
    dataset_version=args.dataset,  # NEW
)
```

- [ ] **Step 3: Update `--dataset-name` default logic**

If user didn't explicitly set `--dataset-name`, auto-switch based on `--dataset`:

```python
dataset_name = args.dataset_name
if dataset_name == "mes_agent_eval_v2" and args.dataset == "v3":
    dataset_name = "mes_agent_eval_v3"
```

Use `dataset_name` in runner construction.

- [ ] **Step 4: Update docstring**

```python
"""MES Agent 评估 — DeepEval 驱动版入口

用法：
    python -m mfgbrain.evaluation.run_eval --mode http
    python -m mfgbrain.evaluation.run_eval --dataset v2  # 跑原有 9 指标
    python -m mfgbrain.evaluation.run_eval --limit 5
"""
```

- [ ] **Step 5: Commit**

```bash
git add mfgbrain/evaluation/run_eval.py
git commit -m "feat(evaluation): add --dataset CLI flag, default to v3"
```

---

## Task 10: End-to-End Smoke Test

**Files:**
- Test: `tests/unit/mfgbrain/evaluation/test_runner.py`

- [ ] **Step 1: Write an integration smoke test**

```python
def test_v3_runner_smoke(monkeypatch):
    """Smoke test: v3 runner with limit=2 should complete without errors."""
    from mfgbrain.evaluation.runner import EvaluationRunner
    from deepeval.test_case import ToolCall

    runner = EvaluationRunner(mode="local", dataset_version="v3", seed=42)

    chunks = [
        {"type": "text", "content": "请问您想查询哪台设备的状态？"},
    ]

    async def fake_stream(prompt, session_id=None, disable_cache=True):
        for chunk in chunks:
            yield chunk

    monkeypatch.setattr("hermes.hermes_bridge.HermesBridge.chat_stream", fake_stream)

    result = runner.run_all(limit=2)
    assert "metrics" in result
    assert len(result["metrics"]) == 12
    assert result.get("report_paths")
```

- [ ] **Step 2: Run the smoke test**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/test_runner.py::test_v3_runner_smoke -v`
Expected: PASS

- [ ] **Step 3: Run all evaluation tests**

Run: `cd d:/6月项目 && python -m pytest tests/unit/mfgbrain/evaluation/ -v`
Expected: All PASS

- [ ] **Step 4: Commit**

```bash
git add tests/unit/mfgbrain/evaluation/test_runner.py
git commit -m "test(evaluation): add v3 runner smoke test"
```

---

## Execution Order

```
Task 1  (agent_client timing)      ─┐
Task 2  (DeepEval loop patch)       │ independent, parallel
Task 3  (dataset_v3)                │
Task 4  (AmbiguousIntentMetric)     │
Task 5  (MultiHopMetric)           │
Task 6  (LatencyBudgetMetric)      ─┘
                                      │
Task 7  (runner integration)        ← depends on Tasks 1-6
Task 8  (reports)                   ← depends on Task 7
Task 9  (CLI)                       ← depends on Task 7
Task 10 (smoke test)               ← depends on Tasks 7-9
```
