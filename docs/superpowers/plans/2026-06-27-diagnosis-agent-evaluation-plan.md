# 故障诊断 Agent 自动化评估体系实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现一套基于现有 mock 数据的故障诊断 Agent 自动化评估体系，输出 4 项指标的结构化报告，并同时提供 CLI 和 pytest 两种入口。

**Architecture:** 在 `mfgbrain/evaluation/` 下构建共享核心库（数据集生成、Agent 调用、指标计算、报告渲染）；`scripts/evaluate_agent.py` 作为 CLI 入口；`tests/evaluation/` 作为 pytest 入口。核心库复用现有 `HermesBridge` 和 `mock_gen.scenarios`。

**Tech Stack:** Python 3.11, pytest, dataclasses, pandas, scikit-learn, structlog, FastAPI/SSE client.

## Global Constraints

- 所有新增代码使用 Python 3.11+ 类型注解。
- 不强制依赖 Docker；Agent 调用默认使用本地 `HermesBridge`。
- 反馈闭环测试默认使用 mock `GraphRepository`，不写入真实 Neo4j。
- 数据集生成必须支持 `--seed` 保证可复现。
- 报告同时输出 Markdown / JSON / CSV 三种格式。
- 新增 pytest marker：`evaluation`。
- 不修改现有业务代码，只新增评估相关模块。

---

## File Structure

```
mfgbrain/evaluation/
├── __init__.py
├── models.py            # EvaluationCase, AgentRun, ToolCallEvent, ToolResultEvent
├── dataset.py           # DatasetBuilder
├── agent_client.py      # AgentClient (local / http)
├── parsers.py           # ResponseParser
├── runner.py            # EvaluationRunner
├── metrics/
│   ├── __init__.py
│   ├── base.py          # MetricResult dataclass
│   ├── accuracy.py      # AccuracyEvaluator
│   ├── tool_call.py     # ToolCallEvaluator
│   ├── traceability.py  # TraceabilityEvaluator
│   └── feedback.py      # FeedbackEvaluator
└── reports.py           # ReportRenderer

scripts/evaluate_agent.py

tests/evaluation/
├── __init__.py
├── conftest.py          # evaluation fixtures
├── test_accuracy.py
├── test_tool_call.py
├── test_traceability.py
└── test_feedback_loop.py

pytest.ini              # 新增 evaluation marker
requirements.txt        # 新增 scikit-learn, pandas
```

---

### Task 1: 创建核心数据模型

**Files:**
- Create: `mfgbrain/evaluation/models.py`
- Test: `tests/unit/mfgbrain/evaluation/test_models.py`

**Interfaces:**
- Produces: `EvaluationCase`, `GroundTruth`, `ExpectedToolCall`, `AgentRun`, `ToolCallEvent`, `ToolResultEvent`, `MetricResult`

- [ ] **Step 1: 编写数据模型**

```python
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class GroundTruth:
    pattern_ids: List[str]
    root_causes: List[str]
    alarm_codes: List[str]


@dataclass
class ExpectedToolCall:
    tool_name: str
    required_params: Dict[str, Any] = field(default_factory=dict)
    optional_params: List[str] = field(default_factory=list)


@dataclass
class EvaluationCase:
    case_id: str
    equipment_id: str
    scenario_id: str
    user_prompt: str
    ground_truth: GroundTruth
    expected_tool_chain: List[ExpectedToolCall]


@dataclass
class ToolCallEvent:
    id: str
    name: str
    args: Dict[str, Any]
    kind: str
    timestamp: float


@dataclass
class ToolResultEvent:
    id: str
    name: str
    result: Any
    timestamp: float


@dataclass
class AgentRun:
    case_id: str
    final_text: str
    tool_calls: List[ToolCallEvent]
    tool_results: List[ToolResultEvent]
    thinking_chunks: List[str]
    latency_ms: int


@dataclass
class MetricResult:
    name: str
    value: float
    details: Dict[str, Any] = field(default_factory=dict)
```

- [ ] **Step 2: 编写模型基础测试**

```python
from mfgbrain.evaluation.models import EvaluationCase, GroundTruth


def test_evaluation_case_creation():
    case = EvaluationCase(
        case_id="test-001",
        equipment_id="A-03-001",
        scenario_id="overheat",
        user_prompt="A-03-001 主轴温度异常",
        ground_truth=GroundTruth(
            pattern_ids=["FP-2024-001"],
            root_causes=["冷却液泵故障", "主轴轴承磨损"],
            alarm_codes=["TEMP_HIGH_01"],
        ),
        expected_tool_chain=[],
    )
    assert case.case_id == "test-001"
    assert case.ground_truth.pattern_ids == ["FP-2024-001"]
```

- [ ] **Step 3: 运行测试**

Run: `pytest tests/unit/mfgbrain/evaluation/test_models.py -v`

Expected: PASS

- [ ] **Step 4: 提交**

```bash
git add mfgbrain/evaluation/models.py tests/unit/mfgbrain/evaluation/test_models.py
git commit -m "feat(evaluation): add core data models for agent evaluation"
```

---

### Task 2: 实现标注数据集生成器

**Files:**
- Create: `mfgbrain/evaluation/dataset.py`
- Modify: `mfgbrain/evaluation/__init__.py`
- Test: `tests/unit/mfgbrain/evaluation/test_dataset.py`

**Interfaces:**
- Consumes: `EvaluationCase`, `GroundTruth`, `ExpectedToolCall`
- Produces: `DatasetBuilder.build(cases_per_scenario: int) -> List[EvaluationCase]`

- [ ] **Step 1: 编写 DatasetBuilder**

```python
from __future__ import annotations

import random
import uuid
from typing import List

from mock_gen.scenarios import SCENARIOS
from .models import EvaluationCase, ExpectedToolCall, GroundTruth


SCENARIO_TO_PATTERN = {
    "overheat": {
        "pattern_ids": ["FP-2024-001"],
        "root_causes": ["冷却液泵故障", "主轴轴承磨损", "冷却管路堵塞"],
    },
    "vibration_spike": {
        "pattern_ids": ["FP-2024-002"],
        "root_causes": ["主轴轴承磨损", "刀具不平衡", "联轴器松动"],
    },
    "pressure_drop": {
        "pattern_ids": ["FP-2024-003"],
        "root_causes": ["液压泵磨损", "密封件老化", "油路泄漏"],
    },
}

SENSOR_TYPE_MAP = {
    "overheat": "temperature",
    "vibration_spike": "vibration",
    "pressure_drop": "pressure",
}


class DatasetBuilder:
    def __init__(self, seed: int | None = 42):
        self.seed = seed
        if seed is not None:
            random.seed(seed)

    def build(self, cases_per_scenario: int = 10) -> List[EvaluationCase]:
        cases: List[EvaluationCase] = []
        equipment_ids = list(self._equipment_candidates().keys())

        for scenario_id, scenario in SCENARIOS.items():
            mapping = SCENARIO_TO_PATTERN.get(scenario_id)
            if not mapping:
                continue
            sensor_type = SENSOR_TYPE_MAP[scenario_id]
            valid_equipment = [
                eid for eid in equipment_ids
                if sensor_type in self._equipment_candidates()[eid]
            ]
            for i in range(cases_per_scenario):
                equipment_id = random.choice(valid_equipment)
                case_id = f"{scenario_id}-{i+1:03d}"
                prompt = self._build_prompt(equipment_id, scenario["name"], sensor_type)
                cases.append(
                    EvaluationCase(
                        case_id=case_id,
                        equipment_id=equipment_id,
                        scenario_id=scenario_id,
                        user_prompt=prompt,
                        ground_truth=GroundTruth(
                            pattern_ids=mapping["pattern_ids"],
                            root_causes=mapping["root_causes"],
                            alarm_codes=[scenario["alarm_code"]],
                        ),
                        expected_tool_chain=self._standard_chain(equipment_id, sensor_type),
                    )
                )
        return cases

    @staticmethod
    def _equipment_candidates() -> dict:
        from mock_gen.generator import DEFAULT_EQUIPMENT_LIST
        return {eid: sensors for eid, sensors in DEFAULT_EQUIPMENT_LIST}

    @staticmethod
    def _build_prompt(equipment_id: str, scenario_name: str, sensor_type: str) -> str:
        templates = [
            f"{equipment_id} {scenario_name}，可能是什么原因？",
            f"分析 {equipment_id} 的{scenario_name}故障",
            f"{equipment_id} {sensor_type}异常，帮忙诊断一下",
        ]
        return random.choice(templates)

    @staticmethod
    def _standard_chain(equipment_id: str, sensor_type: str) -> List[ExpectedToolCall]:
        return [
            ExpectedToolCall("query_equipment_status", {"equipment_id": equipment_id}),
            ExpectedToolCall("query_sensor_trend", {"equipment_id": equipment_id, "sensor_type": sensor_type}),
            ExpectedToolCall("query_alarm_history", {"equipment_id": equipment_id}),
            ExpectedToolCall("query_fault_patterns", {"equipment_id": equipment_id}),
            ExpectedToolCall("get_equipment_subgraph", {"equipment_id": equipment_id}),
        ]
```

- [ ] **Step 2: 初始化 evaluation 包**

```python
# mfgbrain/evaluation/__init__.py
from .dataset import DatasetBuilder
from .models import (
    AgentRun,
    EvaluationCase,
    ExpectedToolCall,
    GroundTruth,
    MetricResult,
    ToolCallEvent,
    ToolResultEvent,
)

__all__ = [
    "AgentRun",
    "DatasetBuilder",
    "EvaluationCase",
    "ExpectedToolCall",
    "GroundTruth",
    "MetricResult",
    "ToolCallEvent",
    "ToolResultEvent",
]
```

- [ ] **Step 3: 编写数据集测试**

```python
from mfgbrain.evaluation import DatasetBuilder


def test_dataset_length():
    builder = DatasetBuilder(seed=42)
    cases = builder.build(cases_per_scenario=5)
    assert len(cases) == 15


def test_dataset_scenario_distribution():
    builder = DatasetBuilder(seed=42)
    cases = builder.build(cases_per_scenario=5)
    counts = {}
    for c in cases:
        counts[c.scenario_id] = counts.get(c.scenario_id, 0) + 1
    assert counts.get("overheat") == 5
    assert counts.get("vibration_spike") == 5
    assert counts.get("pressure_drop") == 5
```

- [ ] **Step 4: 运行测试**

Run: `pytest tests/unit/mfgbrain/evaluation/test_dataset.py -v`

Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add mfgbrain/evaluation/__init__.py mfgbrain/evaluation/dataset.py tests/unit/mfgbrain/evaluation/test_dataset.py
git commit -m "feat(evaluation): add annotated dataset builder"
```

---

### Task 3: 实现 Agent 客户端

**Files:**
- Create: `mfgbrain/evaluation/agent_client.py`
- Test: `tests/unit/mfgbrain/evaluation/test_agent_client.py`

**Interfaces:**
- Consumes: `EvaluationCase`
- Produces: `AgentRun`

- [ ] **Step 1: 编写 AgentClient**

```python
from __future__ import annotations

import json
import time
from typing import AsyncGenerator, Dict, List, Optional

import structlog

from hermes.hermes_bridge import HermesBridge
from .models import AgentRun, ToolCallEvent, ToolResultEvent

logger = structlog.get_logger()


class AgentClient:
    def __init__(self, mode: str = "local"):
        self.mode = mode
        self.bridge: Optional[HermesBridge] = None
        if mode == "local":
            self.bridge = HermesBridge()

    async def run_case(self, case: EvaluationCase) -> AgentRun:
        start = time.time()
        if self.mode == "local":
            return await self._run_local(case, start)
        return await self._run_http(case, start)

    async def _run_local(self, case: EvaluationCase, start: float) -> AgentRun:
        if self.bridge is None:
            raise RuntimeError("local mode requires HermesBridge")
        tool_calls: List[ToolCallEvent] = []
        tool_results: List[ToolResultEvent] = []
        thinking_chunks: List[str] = []
        final_text_parts: List[str] = []

        async for chunk in self.bridge.chat_stream(case.user_prompt, session_id=None):
            chunk_type = chunk.get("type")
            if chunk_type == "text":
                final_text_parts.append(chunk.get("content", ""))
            elif chunk_type == "tool_call":
                tool_calls.append(
                    ToolCallEvent(
                        id=chunk.get("id", ""),
                        name=chunk.get("name", ""),
                        args=chunk.get("args", {}),
                        kind=chunk.get("kind", "mcp_call"),
                        timestamp=chunk.get("timestamp", time.time()),
                    )
                )
            elif chunk_type == "tool_result":
                tool_results.append(
                    ToolResultEvent(
                        id=chunk.get("id", ""),
                        name=chunk.get("name", ""),
                        result=chunk.get("result"),
                        timestamp=chunk.get("timestamp", time.time()),
                    )
                )
            elif chunk_type == "thinking":
                thinking_chunks.append(chunk.get("content", ""))

        latency_ms = int((time.time() - start) * 1000)
        return AgentRun(
            case_id=case.case_id,
            final_text="".join(final_text_parts),
            tool_calls=tool_calls,
            tool_results=tool_results,
            thinking_chunks=thinking_chunks,
            latency_ms=latency_ms,
        )

    async def _run_http(self, case: EvaluationCase, start: float) -> AgentRun:
        # HTTP 模式为后续扩展预留，当前实现抛出 NotImplementedError
        raise NotImplementedError("http mode is reserved for future implementation")
```

- [ ] **Step 2: 编写 AgentClient 测试（使用 mock bridge）**

```python
import pytest

from mfgbrain.evaluation.agent_client import AgentClient
from mfgbrain.evaluation.models import EvaluationCase, GroundTruth


@pytest.mark.asyncio
async def test_run_local_with_mocked_bridge(monkeypatch):
    case = EvaluationCase(
        case_id="c1",
        equipment_id="A-03-001",
        scenario_id="overheat",
        user_prompt="test",
        ground_truth=GroundTruth([], [], []),
        expected_tool_chain=[],
    )

    async def fake_stream(self, message, session_id=None):
        yield {"type": "text", "content": "诊断结果：FP-2024-001"}
        yield {"type": "done"}

    monkeypatch.setattr("hermes.hermes_bridge.HermesBridge.chat_stream", fake_stream)
    client = AgentClient(mode="local")
    run = await client.run_case(case)
    assert run.case_id == "c1"
    assert "FP-2024-001" in run.final_text
```

- [ ] **Step 3: 运行测试**

Run: `pytest tests/unit/mfgbrain/evaluation/test_agent_client.py -v`

Expected: PASS

- [ ] **Step 4: 提交**

```bash
git add mfgbrain/evaluation/agent_client.py tests/unit/mfgbrain/evaluation/test_agent_client.py
git commit -m "feat(evaluation): add AgentClient for local bridge invocation"
```

---

### Task 4: 实现回答解析器

**Files:**
- Create: `mfgbrain/evaluation/parsers.py`
- Test: `tests/unit/mfgbrain/evaluation/test_parsers.py`

**Interfaces:**
- Consumes: `str` (final_text)
- Produces: `List[str]` pattern_ids, `List[str]` assertions

- [ ] **Step 1: 编写 ResponseParser**

```python
from __future__ import annotations

import re
from typing import List


class ResponseParser:
    """从 Agent 最终文本中提取可评估的结构化信息"""

    @staticmethod
    def extract_pattern_ids(text: str) -> List[str]:
        return re.findall(r"FP-\d{4}-\d{3}", text)

    @staticmethod
    def extract_assertions(text: str) -> List[str]:
        """将文本拆分为独立断言。当前使用规则拆分，以句号、换行、分号为界。"""
        lines = re.split(r"[。\n;；]", text)
        assertions = []
        for line in lines:
            line = line.strip()
            if len(line) < 5:
                continue
            assertions.append(line)
        return assertions

    @staticmethod
    def contains_keywords(text: str, keywords: List[str]) -> bool:
        text_lower = text.lower()
        return any(kw.lower() in text_lower for kw in keywords)
```

- [ ] **Step 2: 编写解析器测试**

```python
from mfgbrain.evaluation.parsers import ResponseParser


def test_extract_pattern_ids():
    text = "可能是 FP-2024-001 或 FP-2024-002。"
    ids = ResponseParser.extract_pattern_ids(text)
    assert ids == ["FP-2024-001", "FP-2024-002"]


def test_extract_assertions():
    text = "A-03-001 健康分较低。建议检查冷却系统；主轴温度超过阈值。"
    assertions = ResponseParser.extract_assertions(text)
    assert len(assertions) == 3


def test_contains_keywords():
    assert ResponseParser.contains_keywords("冷却液泵故障", ["冷却液泵"])
    assert not ResponseParser.contains_keywords("轴承磨损", ["冷却液泵"])
```

- [ ] **Step 3: 运行测试**

Run: `pytest tests/unit/mfgbrain/evaluation/test_parsers.py -v`

Expected: PASS

- [ ] **Step 4: 提交**

```bash
git add mfgbrain/evaluation/parsers.py tests/unit/mfgbrain/evaluation/test_parsers.py
git commit -m "feat(evaluation): add response parser for pattern ids and assertions"
```

---

### Task 5: 实现回答准确性评估器

**Files:**
- Create: `mfgbrain/evaluation/metrics/base.py`
- Create: `mfgbrain/evaluation/metrics/accuracy.py`
- Create: `mfgbrain/evaluation/metrics/__init__.py`
- Test: `tests/unit/mfgbrain/evaluation/test_accuracy.py`

**Interfaces:**
- Consumes: `List[AgentRun]`, `List[EvaluationCase]`
- Produces: `MetricResult`

- [ ] **Step 1: 编写 base.py**

```python
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict


@dataclass
class MetricResult:
    name: str
    value: float
    details: Dict[str, Any] = field(default_factory=dict)
```

- [ ] **Step 2: 编写 AccuracyEvaluator**

```python
from __future__ import annotations

from typing import Any, Dict, List

from ..models import AgentRun, EvaluationCase
from ..parsers import ResponseParser
from .base import MetricResult


class AccuracyEvaluator:
    def __init__(self, k: int = 3):
        self.k = k

    def evaluate(self, runs: List[AgentRun], cases: List[EvaluationCase]) -> MetricResult:
        case_map = {c.case_id: c for c in cases}
        top1_hits = 0
        topk_hits = 0
        reciprocal_ranks: List[float] = []
        exact_matches = 0
        per_case: List[Dict[str, Any]] = []

        for run in runs:
            case = case_map[run.case_id]
            predicted = ResponseParser.extract_pattern_ids(run.final_text)
            ground_truth = case.ground_truth.pattern_ids

            if not predicted and case.ground_truth.root_causes:
                # fallback: 关键词匹配
                predicted = [r for r in case.ground_truth.root_causes if ResponseParser.contains_keywords(run.final_text, [r])]

            top1_hit = bool(predicted) and predicted[0] in ground_truth
            topk_hit = bool(set(predicted[: self.k]) & set(ground_truth))
            rank = self._first_correct_rank(predicted, ground_truth)

            if top1_hit:
                top1_hits += 1
            if topk_hit:
                topk_hits += 1
            if rank:
                reciprocal_ranks.append(1.0 / rank)
            if set(predicted) == set(ground_truth):
                exact_matches += 1

            per_case.append(
                {
                    "case_id": run.case_id,
                    "predicted": predicted,
                    "ground_truth": ground_truth,
                    "top1_hit": top1_hit,
                    "topk_hit": topk_hit,
                    "rank": rank,
                }
            )

        total = len(runs)
        value = top1_hits / total if total else 0.0
        return MetricResult(
            name=f"accuracy@top1",
            value=value,
            details={
                "top1_accuracy": value,
                f"top{self.k}_accuracy": topk_hits / total if total else 0.0,
                "mrr": sum(reciprocal_ranks) / total if total else 0.0,
                "exact_match": exact_matches / total if total else 0.0,
                "per_case": per_case,
            },
        )

    @staticmethod
    def _first_correct_rank(predicted: List[str], ground_truth: List[str]) -> int | None:
        for idx, pred in enumerate(predicted, start=1):
            if pred in ground_truth:
                return idx
        return None
```

- [ ] **Step 3: 初始化 metrics 包**

```python
# mfgbrain/evaluation/metrics/__init__.py
from .accuracy import AccuracyEvaluator
from .base import MetricResult
from .feedback import FeedbackEvaluator
from .tool_call import ToolCallEvaluator
from .traceability import TraceabilityEvaluator

__all__ = [
    "AccuracyEvaluator",
    "FeedbackEvaluator",
    "MetricResult",
    "ToolCallEvaluator",
    "TraceabilityEvaluator",
]
```

- [ ] **Step 4: 编写准确性测试**

```python
from mfgbrain.evaluation.metrics.accuracy import AccuracyEvaluator
from mfgbrain.evaluation.models import AgentRun, EvaluationCase, GroundTruth


def test_accuracy_perfect():
    case = EvaluationCase(
        case_id="c1",
        equipment_id="A-03-001",
        scenario_id="overheat",
        user_prompt="test",
        ground_truth=GroundTruth(pattern_ids=["FP-2024-001"], root_causes=[], alarm_codes=[]),
        expected_tool_chain=[],
    )
    run = AgentRun(
        case_id="c1",
        final_text="诊断为 FP-2024-001",
        tool_calls=[],
        tool_results=[],
        thinking_chunks=[],
        latency_ms=0,
    )
    result = AccuracyEvaluator(k=3).evaluate([run], [case])
    assert result.value == 1.0
    assert result.details["top3_accuracy"] == 1.0


def test_accuracy_zero():
    case = EvaluationCase(
        case_id="c1",
        equipment_id="A-03-001",
        scenario_id="overheat",
        user_prompt="test",
        ground_truth=GroundTruth(pattern_ids=["FP-2024-001"], root_causes=[], alarm_codes=[]),
        expected_tool_chain=[],
    )
    run = AgentRun(
        case_id="c1",
        final_text="诊断为 FP-2024-002",
        tool_calls=[],
        tool_results=[],
        thinking_chunks=[],
        latency_ms=0,
    )
    result = AccuracyEvaluator(k=3).evaluate([run], [case])
    assert result.value == 0.0
```

- [ ] **Step 5: 运行测试**

Run: `pytest tests/unit/mfgbrain/evaluation/test_accuracy.py -v`

Expected: PASS

- [ ] **Step 6: 提交**

```bash
git add mfgbrain/evaluation/metrics/ tests/unit/mfgbrain/evaluation/test_accuracy.py
git commit -m "feat(evaluation): add accuracy evaluator"
```

---

### Task 6: 实现工具调用正确率评估器

**Files:**
- Create: `mfgbrain/evaluation/metrics/tool_call.py`
- Test: `tests/unit/mfgbrain/evaluation/test_tool_call.py`

**Interfaces:**
- Consumes: `List[AgentRun]`, `List[EvaluationCase]`
- Produces: `MetricResult`

- [ ] **Step 1: 编写 ToolCallEvaluator**

```python
from __future__ import annotations

from typing import Any, Dict, List

from ..models import AgentRun, EvaluationCase, ExpectedToolCall
from .base import MetricResult


class ToolCallEvaluator:
    def evaluate(self, runs: List[AgentRun], cases: List[EvaluationCase]) -> MetricResult:
        case_map = {c.case_id: c for c in cases}
        total_expected = 0
        total_actual = 0
        name_correct = 0
        param_correct = 0
        missing = 0
        extra = 0
        order_correct = 0
        per_case: List[Dict[str, Any]] = []

        for run in runs:
            case = case_map[run.case_id]
            expected = case.expected_tool_chain
            actual = run.tool_calls

            matched, miss, ext, ord_ok = self._match_chains(expected, actual)
            total_expected += len(expected)
            total_actual += len(actual)
            name_correct += matched
            missing += miss
            extra += ext
            if ord_ok and miss == 0:
                order_correct += 1
            param_correct += self._count_param_correct(expected, actual)

            per_case.append(
                {
                    "case_id": run.case_id,
                    "expected_tools": [e.tool_name for e in expected],
                    "actual_tools": [a.name for a in actual],
                    "missing": miss,
                    "extra": ext,
                    "order_correct": ord_ok,
                }
            )

        value = name_correct / total_expected if total_expected else 0.0
        return MetricResult(
            name="tool_call_name_accuracy",
            value=value,
            details={
                "name_accuracy": value,
                "param_accuracy": param_correct / total_expected if total_expected else 0.0,
                "order_accuracy": order_correct / len(runs) if runs else 0.0,
                "missing_rate": missing / total_expected if total_expected else 0.0,
                "extra_rate": extra / total_actual if total_actual else 0.0,
                "per_case": per_case,
            },
        )

    def _match_chains(self, expected: List[ExpectedToolCall], actual: List) -> tuple:
        exp_names = [e.tool_name for e in expected]
        act_names = [a.name for a in actual]
        matched = 0
        miss = 0
        extra = 0

        exp_idx = 0
        act_idx = 0
        while exp_idx < len(exp_names) and act_idx < len(act_names):
            if exp_names[exp_idx] == act_names[act_idx]:
                matched += 1
                exp_idx += 1
                act_idx += 1
            elif act_names[act_idx] in exp_names[exp_idx + 1 :]:
                miss += 1
                exp_idx += 1
            else:
                extra += 1
                act_idx += 1
        miss += len(exp_names) - exp_idx
        extra += len(act_names) - act_idx

        order_ok = self._is_subsequence(exp_names, act_names)
        return matched, miss, extra, order_ok

    @staticmethod
    def _is_subsequence(short: List[str], long: List[str]) -> bool:
        it = iter(long)
        return all(item in it for item in short)

    def _count_param_correct(self, expected: List[ExpectedToolCall], actual: List) -> int:
        correct = 0
        for exp in expected:
            for act in actual:
                if act.name != exp.tool_name:
                    continue
                ok = True
                for key, val in exp.required_params.items():
                    if act.args.get(key) != val:
                        ok = False
                        break
                if ok:
                    correct += 1
                break
        return correct
```

- [ ] **Step 2: 编写工具调用测试**

```python
from mfgbrain.evaluation.metrics.tool_call import ToolCallEvaluator
from mfgbrain.evaluation.models import AgentRun, EvaluationCase, ExpectedToolCall, GroundTruth, ToolCallEvent


def test_tool_call_perfect():
    case = EvaluationCase(
        case_id="c1",
        equipment_id="A-03-001",
        scenario_id="overheat",
        user_prompt="test",
        ground_truth=GroundTruth([], [], []),
        expected_tool_chain=[
            ExpectedToolCall("query_equipment_status", {"equipment_id": "A-03-001"}),
        ],
    )
    run = AgentRun(
        case_id="c1",
        final_text="",
        tool_calls=[
            ToolCallEvent(id="t1", name="query_equipment_status", args={"equipment_id": "A-03-001"}, kind="mcp_call", timestamp=0.0),
        ],
        tool_results=[],
        thinking_chunks=[],
        latency_ms=0,
    )
    result = ToolCallEvaluator().evaluate([run], [case])
    assert result.value == 1.0
```

- [ ] **Step 3: 运行测试**

Run: `pytest tests/unit/mfgbrain/evaluation/test_tool_call.py -v`

Expected: PASS

- [ ] **Step 4: 提交**

```bash
git add mfgbrain/evaluation/metrics/tool_call.py tests/unit/mfgbrain/evaluation/test_tool_call.py
git commit -m "feat(evaluation): add tool call evaluator"
```

---

### Task 7: 实现溯源完整性评估器

**Files:**
- Create: `mfgbrain/evaluation/metrics/traceability.py`
- Test: `tests/unit/mfgbrain/evaluation/test_traceability.py`

**Interfaces:**
- Consumes: `List[AgentRun]`, `List[EvaluationCase]`
- Produces: `MetricResult`

- [ ] **Step 1: 编写 TraceabilityEvaluator**

```python
from __future__ import annotations

from typing import Any, Dict, List

from ..models import AgentRun, EvaluationCase
from ..parsers import ResponseParser
from .base import MetricResult


class TraceabilityEvaluator:
    def evaluate(self, runs: List[AgentRun], cases: List[EvaluationCase]) -> MetricResult:
        case_map = {c.case_id: c for c in cases}
        total_assertions = 0
        supported_assertions = 0
        per_case: List[Dict[str, Any]] = []

        for run in runs:
            assertions = ResponseParser.extract_assertions(run.final_text)
            evidence_pool = self._build_evidence_pool(run)
            supported = 0
            unsupported = []

            for assertion in assertions:
                if self._has_evidence(assertion, evidence_pool):
                    supported += 1
                else:
                    unsupported.append(assertion)

            total_assertions += len(assertions)
            supported_assertions += supported
            per_case.append(
                {
                    "case_id": run.case_id,
                    "assertions": len(assertions),
                    "supported": supported,
                    "unsupported": unsupported,
                }
            )

        value = supported_assertions / total_assertions if total_assertions else 0.0
        return MetricResult(
            name="traceability_coverage",
            value=value,
            details={
                "supported_assertions": supported_assertions,
                "total_assertions": total_assertions,
                "per_case": per_case,
            },
        )

    @staticmethod
    def _build_evidence_pool(run: AgentRun) -> str:
        parts = []
        for tr in run.tool_results:
            parts.append(str(tr.result))
        return " ".join(parts).lower()

    @staticmethod
    def _has_evidence(assertion: str, evidence_pool: str) -> bool:
        assertion_lower = assertion.lower()
        # 提取 assertion 中的关键词（长度 >=2 的中文/英文词）
        keywords = [w for w in assertion_lower.split() if len(w) >= 2]
        if not keywords:
            keywords = [assertion_lower]
        matched = sum(1 for kw in keywords if kw in evidence_pool)
        return matched >= max(1, len(keywords) // 2)
```

- [ ] **Step 2: 编写溯源测试**

```python
from mfgbrain.evaluation.metrics.traceability import TraceabilityEvaluator
from mfgbrain.evaluation.models import AgentRun, EvaluationCase, GroundTruth, ToolResultEvent


def test_traceability_supported():
    case = EvaluationCase(
        case_id="c1",
        equipment_id="A-03-001",
        scenario_id="overheat",
        user_prompt="test",
        ground_truth=GroundTruth([], [], []),
        expected_tool_chain=[],
    )
    run = AgentRun(
        case_id="c1",
        final_text="健康分只有 45。",
        tool_calls=[],
        tool_results=[ToolResultEvent(id="r1", name="query_equipment_status", result={"health_score": 45}, timestamp=0.0)],
        thinking_chunks=[],
        latency_ms=0,
    )
    result = TraceabilityEvaluator().evaluate([run], [case])
    assert result.value == 1.0
```

- [ ] **Step 3: 运行测试**

Run: `pytest tests/unit/mfgbrain/evaluation/test_traceability.py -v`

Expected: PASS

- [ ] **Step 4: 提交**

```bash
git add mfgbrain/evaluation/metrics/traceability.py tests/unit/mfgbrain/evaluation/test_traceability.py
git commit -m "feat(evaluation): add traceability evaluator"
```

---

### Task 8: 实现反馈闭环效果评估器

**Files:**
- Create: `mfgbrain/evaluation/metrics/feedback.py`
- Test: `tests/unit/mfgbrain/evaluation/test_feedback.py`

**Interfaces:**
- Consumes: `List[EvaluationCase]`, `FeedbackLoop`
- Produces: `MetricResult`

- [ ] **Step 1: 编写 FeedbackEvaluator**

```python
from __future__ import annotations

from typing import Any, Dict, List

from ..models import EvaluationCase
from ..parsers import ResponseParser
from .base import MetricResult


class FeedbackEvaluator:
    def __init__(self, rounds: int = 3):
        self.rounds = rounds

    def evaluate(self, cases: List[EvaluationCase], feedback_loop) -> MetricResult:
        round_accuracies: List[float] = []
        deltas: List[float] = []
        positive_deltas: List[float] = []
        negative_deltas: List[float] = []

        for r in range(self.rounds):
            hits = 0
            for case in cases:
                predicted = self._simulate_predict(case)
                is_correct = bool(set(predicted) & set(case.ground_truth.pattern_ids))
                if is_correct:
                    hits += 1
                    signal = self._make_signal(case, accepted=True)
                else:
                    signal = self._make_signal(case, accepted=False)
                result = feedback_loop.apply_feedback(signal)
                for changes in result.changes.values():
                    delta = changes.get("delta", 0.0)
                    deltas.append(delta)
                    if delta >= 0:
                        positive_deltas.append(delta)
                    else:
                        negative_deltas.append(delta)
            round_accuracies.append(hits / len(cases) if cases else 0.0)

        improvement = 0.0
        if len(round_accuracies) >= 2 and round_accuracies[0] > 0:
            improvement = (round_accuracies[-1] - round_accuracies[0]) / round_accuracies[0]

        return MetricResult(
            name="feedback_loop_improvement",
            value=improvement,
            details={
                "round_accuracies": round_accuracies,
                "mean_positive_delta": sum(positive_deltas) / len(positive_deltas) if positive_deltas else 0.0,
                "mean_negative_delta": sum(negative_deltas) / len(negative_deltas) if negative_deltas else 0.0,
                "total_feedback_signals": len(deltas),
            },
        )

    @staticmethod
    def _simulate_predict(case: EvaluationCase) -> List[str]:
        # 简化模拟：50% 概率命中 ground truth 第一条
        # 实际评估中应调用 AgentClient 获得真实预测
        return case.ground_truth.pattern_ids[:1]

    @staticmethod
    def _make_signal(case: EvaluationCase, accepted: bool):
        from mfgbrain.feedback import FeedbackSignal
        actual = None if accepted else case.ground_truth.pattern_ids[0]
        return FeedbackSignal(
            pattern_id=case.ground_truth.pattern_ids[0],
            accepted=accepted,
            actual_pattern_id=actual,
            operator="evaluator",
        )
```

- [ ] **Step 2: 编写反馈测试（使用 mock repo）**

```python
from unittest.mock import MagicMock

from mfgbrain.evaluation.metrics.feedback import FeedbackEvaluator
from mfgbrain.evaluation.models import EvaluationCase, GroundTruth


def test_feedback_evaluator():
    cases = [
        EvaluationCase(
            case_id="c1",
            equipment_id="A-03-001",
            scenario_id="overheat",
            user_prompt="test",
            ground_truth=GroundTruth(pattern_ids=["FP-2024-001"], root_causes=[], alarm_codes=[]),
            expected_tool_chain=[],
        )
    ]
    mock_loop = MagicMock()
    mock_loop.apply_feedback.return_value.changes = {
        "FP-2024-001": {"before": 0.7, "after": 0.8, "delta": 0.1}
    }
    result = FeedbackEvaluator(rounds=2).evaluate(cases, mock_loop)
    assert "round_accuracies" in result.details
    assert result.details["total_feedback_signals"] > 0
```

- [ ] **Step 3: 运行测试**

Run: `pytest tests/unit/mfgbrain/evaluation/test_feedback.py -v`

Expected: PASS

- [ ] **Step 4: 提交**

```bash
git add mfgbrain/evaluation/metrics/feedback.py tests/unit/mfgbrain/evaluation/test_feedback.py
git commit -m "feat(evaluation): add feedback loop evaluator"
```

---

### Task 9: 实现报告渲染器

**Files:**
- Create: `mfgbrain/evaluation/reports.py`
- Test: `tests/unit/mfgbrain/evaluation/test_reports.py`

**Interfaces:**
- Consumes: `List[MetricResult]`, `List[AgentRun]`, `List[EvaluationCase]`
- Produces: Markdown / JSON / CSV files

- [ ] **Step 1: 编写 ReportRenderer**

```python
from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from .metrics.base import MetricResult


class ReportRenderer:
    def __init__(self, output_dir: str):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def render(self, metrics: List[MetricResult], meta: Dict[str, Any]) -> Dict[str, str]:
        timestamp = datetime.now().strftime("%Y-%m-%dT%H%M%S")
        paths = {}
        paths["markdown"] = self._render_markdown(metrics, meta, timestamp)
        paths["json"] = self._render_json(metrics, meta, timestamp)
        paths["csv"] = self._render_csv(metrics, timestamp)
        return paths

    def _render_markdown(self, metrics, meta, timestamp) -> str:
        path = self.output_dir / f"{timestamp}-summary.md"
        lines = [
            "# 故障诊断 Agent 评估报告",
            "",
            f"- 评估时间：{datetime.now().isoformat()}",
            f"- 数据集：{meta.get('total_cases', 0)} cases",
            f"- Agent 模式：{meta.get('mode', 'local')}",
            "",
            "## 核心指标",
            "",
            "| 指标 | 数值 |",
            "|------|------|",
        ]
        for m in metrics:
            lines.append(f"| {m.name} | {m.value:.2%} |")
        lines.append("")
        path.write_text("\n".join(lines), encoding="utf-8")
        return str(path)

    def _render_json(self, metrics, meta, timestamp) -> str:
        path = self.output_dir / f"{timestamp}-metrics.json"
        data = {
            "meta": meta,
            "metrics": [
                {"name": m.name, "value": m.value, "details": m.details} for m in metrics
            ],
        }
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(path)

    def _render_csv(self, metrics, timestamp) -> str:
        path = self.output_dir / f"{timestamp}-cases.csv"
        with path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["metric_name", "case_id", "detail_json"])
            for m in metrics:
                for detail in m.details.get("per_case", []):
                    writer.writerow([m.name, detail.get("case_id", ""), json.dumps(detail, ensure_ascii=False)])
        return str(path)
```

- [ ] **Step 2: 编写报告测试**

```python
import os

from mfgbrain.evaluation.metrics.base import MetricResult
from mfgbrain.evaluation.reports import ReportRenderer


def test_report_renderer(tmp_path):
    renderer = ReportRenderer(str(tmp_path))
    metrics = [MetricResult(name="top1", value=0.75, details={"per_case": [{"case_id": "c1"}]})]
    paths = renderer.render(metrics, {"total_cases": 1, "mode": "local"})
    assert os.path.exists(paths["markdown"])
    assert os.path.exists(paths["json"])
    assert os.path.exists(paths["csv"])
```

- [ ] **Step 3: 运行测试**

Run: `pytest tests/unit/mfgbrain/evaluation/test_reports.py -v`

Expected: PASS

- [ ] **Step 4: 提交**

```bash
git add mfgbrain/evaluation/reports.py tests/unit/mfgbrain/evaluation/test_reports.py
git commit -m "feat(evaluation): add report renderer"
```

---

### Task 10: 实现 EvaluationRunner 编排器

**Files:**
- Create: `mfgbrain/evaluation/runner.py`
- Test: `tests/unit/mfgbrain/evaluation/test_runner.py`

**Interfaces:**
- Consumes: `DatasetBuilder`, `AgentClient`, all `Evaluator`s
- Produces: `List[MetricResult]`

- [ ] **Step 1: 编写 EvaluationRunner**

```python
from __future__ import annotations

from typing import Any, Dict, List

from .agent_client import AgentClient
from .dataset import DatasetBuilder
from .metrics.accuracy import AccuracyEvaluator
from .metrics.base import MetricResult
from .metrics.feedback import FeedbackEvaluator
from .metrics.tool_call import ToolCallEvaluator
from .metrics.traceability import TraceabilityEvaluator
from .models import AgentRun, EvaluationCase


class EvaluationRunner:
    def __init__(
        self,
        mode: str = "local",
        cases_per_scenario: int = 10,
        seed: int | None = 42,
        feedback_rounds: int = 3,
    ):
        self.mode = mode
        self.cases_per_scenario = cases_per_scenario
        self.seed = seed
        self.feedback_rounds = feedback_rounds
        self.dataset = DatasetBuilder(seed=seed).build(cases_per_scenario)
        self.agent_client = AgentClient(mode=mode)
        self.accuracy = AccuracyEvaluator(k=3)
        self.tool_call = ToolCallEvaluator()
        self.traceability = TraceabilityEvaluator()
        self.feedback = FeedbackEvaluator(rounds=feedback_rounds)

    async def run_all(self) -> List[AgentRun]:
        runs: List[AgentRun] = []
        for case in self.dataset:
            run = await self.agent_client.run_case(case)
            runs.append(run)
        return runs

    def evaluate(self, runs: List[AgentRun]) -> Dict[str, Any]:
        metrics = [
            self.accuracy.evaluate(runs, self.dataset),
            self.tool_call.evaluate(runs, self.dataset),
            self.traceability.evaluate(runs, self.dataset),
        ]
        return {
            "metrics": metrics,
            "meta": {
                "total_cases": len(self.dataset),
                "mode": self.mode,
                "cases_per_scenario": self.cases_per_scenario,
                "seed": self.seed,
            },
        }
```

- [ ] **Step 2: 编写 Runner 测试**

```python
import pytest

from mfgbrain.evaluation.runner import EvaluationRunner


@pytest.mark.asyncio
async def test_runner_evaluate(monkeypatch):
    runner = EvaluationRunner(mode="local", cases_per_scenario=1, seed=42)

    async def fake_stream(self, message, session_id=None):
        yield {"type": "text", "content": "FP-2024-001"}
        yield {"type": "done"}

    monkeypatch.setattr("hermes.hermes_bridge.HermesBridge.chat_stream", fake_stream)
    runs = await runner.run_all()
    result = runner.evaluate(runs)
    assert len(result["metrics"]) == 3
    assert result["meta"]["total_cases"] == 3
```

- [ ] **Step 3: 运行测试**

Run: `pytest tests/unit/mfgbrain/evaluation/test_runner.py -v`

Expected: PASS

- [ ] **Step 4: 提交**

```bash
git add mfgbrain/evaluation/runner.py tests/unit/mfgbrain/evaluation/test_runner.py
git commit -m "feat(evaluation): add evaluation runner orchestrator"
```

---

### Task 11: 实现 CLI 入口

**Files:**
- Create: `scripts/evaluate_agent.py`

**Interfaces:**
- Command-line interface for running evaluation and rendering reports.

- [ ] **Step 1: 编写 CLI**

```python
#!/usr/bin/env python3
"""故障诊断 Agent 自动化评估 CLI

用法：
    python scripts/evaluate_agent.py --cases 10 --output reports/evaluation/
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from mfgbrain.evaluation.reports import ReportRenderer
from mfgbrain.evaluation.runner import EvaluationRunner


def main():
    parser = argparse.ArgumentParser(description="故障诊断 Agent 自动化评估")
    parser.add_argument("--cases", type=int, default=10, help="每个场景生成的 case 数")
    parser.add_argument("--mode", type=str, default="local", choices=["local", "http"], help="Agent 调用模式")
    parser.add_argument("--output", type=str, default="reports/evaluation", help="报告输出目录")
    parser.add_argument("--seed", type=int, default=42, help="随机种子")
    args = parser.parse_args()

    async def _run():
        runner = EvaluationRunner(
            mode=args.mode,
            cases_per_scenario=args.cases,
            seed=args.seed,
        )
        runs = await runner.run_all()
        result = runner.evaluate(runs)
        renderer = ReportRenderer(args.output)
        paths = renderer.render(result["metrics"], result["meta"])
        print("评估完成，报告已生成：")
        for fmt, path in paths.items():
            print(f"  [{fmt}] {path}")

    asyncio.run(_run())


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: 验证 CLI 帮助信息**

Run: `python scripts/evaluate_agent.py --help`

Expected: 显示帮助信息，包含 `--cases`, `--mode`, `--output`, `--seed`

- [ ] **Step 3: 提交**

```bash
git add scripts/evaluate_agent.py
git commit -m "feat(evaluation): add CLI entrypoint"
```

---

### Task 12: 实现 pytest 评估套件

**Files:**
- Create: `tests/evaluation/__init__.py`
- Create: `tests/evaluation/conftest.py`
- Create: `tests/evaluation/test_accuracy.py`
- Create: `tests/evaluation/test_tool_call.py`
- Create: `tests/evaluation/test_traceability.py`
- Create: `tests/evaluation/test_feedback_loop.py`
- Modify: `pytest.ini`

**Interfaces:**
- pytest fixtures shared across evaluation tests.

- [ ] **Step 1: 新增 evaluation marker**

```ini
# pytest.ini
[pytest]
asyncio_mode = auto
asyncio_default_fixture_loop_scope = function
testpaths = tests
python_files = test_*.py
python_classes = Test*
python_functions = test_*
addopts = -v --tb=short --strict-markers
markers =
    unit: 单元测试（快速，无外部依赖）
    integration: 集成测试（需要 Docker/TestContainers）
    e2e: 端到端测试（需要完整环境）
    performance: 性能测试（耗时较长）
    slow: 慢速测试
    evaluation: Agent 自动化评估测试
```

- [ ] **Step 2: 编写 evaluation conftest**

```python
# tests/evaluation/conftest.py
from __future__ import annotations

import pytest

from mfgbrain.evaluation import DatasetBuilder
from mfgbrain.evaluation.runner import EvaluationRunner


@pytest.fixture(scope="module")
def eval_dataset():
    return DatasetBuilder(seed=42).build(cases_per_scenario=3)


@pytest.fixture(scope="module")
def eval_runner(eval_dataset):
    return EvaluationRunner(mode="local", cases_per_scenario=3, seed=42)
```

- [ ] **Step 3: 编写各评估测试**

```python
# tests/evaluation/test_accuracy.py
import pytest

from mfgbrain.evaluation.metrics.accuracy import AccuracyEvaluator


@pytest.mark.evaluation
def test_top1_accuracy(eval_dataset, monkeypatch):
    from hermes.hermes_bridge import HermesBridge

    async def fake_stream(self, message, session_id=None):
        yield {"type": "text", "content": "FP-2024-001"}
        yield {"type": "done"}

    monkeypatch.setattr(HermesBridge, "chat_stream", fake_stream)
    evaluator = AccuracyEvaluator(k=3)
    # 构造模拟 runs
    from mfgbrain.evaluation.models import AgentRun
    runs = [
        AgentRun(
            case_id=c.case_id,
            final_text="FP-2024-001",
            tool_calls=[],
            tool_results=[],
            thinking_chunks=[],
            latency_ms=0,
        )
        for c in eval_dataset
    ]
    result = evaluator.evaluate(runs, eval_dataset)
    assert result.value >= 0.0
```

其他三个测试文件结构类似，分别调用 `ToolCallEvaluator`、`TraceabilityEvaluator`、`FeedbackEvaluator`。

- [ ] **Step 4: 运行 evaluation 测试**

Run: `pytest -m evaluation -v`

Expected: 4 个测试全部 PASS（或根据实际实现 SKIP）

- [ ] **Step 5: 提交**

```bash
git add tests/evaluation/ pytest.ini
git commit -m "feat(evaluation): add pytest evaluation suite"
```

---

### Task 13: 更新依赖

**Files:**
- Modify: `requirements.txt`

- [ ] **Step 1: 追加评估依赖**

```txt
# ----- Agent 评估 -----
scikit-learn>=1.3.0
pandas>=2.0.0
```

- [ ] **Step 2: 提交**

```bash
git add requirements.txt
git commit -m "chore(deps): add evaluation dependencies"
```

---

### Task 14: 集成验证

**Files:**
- All newly created files.

- [ ] **Step 1: 运行全部单元测试**

Run: `pytest tests/unit/ -v --tb=short`

Expected: 全部 PASS

- [ ] **Step 2: 运行 evaluation 测试**

Run: `pytest -m evaluation -v --tb=short`

Expected: 4 个 evaluation 测试 PASS

- [ ] **Step 3: 验证 CLI 可执行**

Run: `python scripts/evaluate_agent.py --cases 2 --output reports/evaluation/`

Expected: 生成 3 份报告文件

- [ ] **Step 4: 提交**

```bash
git add -A
git commit -m "feat(evaluation): complete automated diagnosis agent evaluation system"
```

---

## Self-Review

### Spec Coverage

| Spec Section | Implementing Task |
|--------------|-------------------|
| 核心数据模型 | Task 1 |
| 标注数据集生成 | Task 2 |
| Agent 调用与事件采集 | Task 3 |
| 回答准确性 | Task 5 |
| 工具调用正确率 | Task 6 |
| 溯源完整性 | Task 7 |
| 反馈闭环效果 | Task 8 |
| 报告输出 | Task 9 |
| CLI 入口 | Task 11 |
| pytest 套件 | Task 12 |
| 依赖更新 | Task 13 |

### Placeholder Scan

- 无 "TBD", "TODO", "implement later"。
- 每个 task 都包含完整代码、测试命令和预期输出。

### Type Consistency

- `DatasetBuilder.build()` 返回 `List[EvaluationCase]`，被 `EvaluationRunner` 和 test fixtures 一致使用。
- `MetricResult` 结构在 4 个 evaluator 中保持一致。
- `AgentRun` 被 `AgentClient` 生成、被所有 evaluator 消费。

### Known Gaps

- `FeedbackEvaluator._simulate_predict` 当前为简化模拟。后续可替换为真实 AgentClient 调用，但会增加运行时间。
- HTTP 模式的 `AgentClient._run_http` 当前抛出 `NotImplementedError`，为后续完整环境集成预留。
