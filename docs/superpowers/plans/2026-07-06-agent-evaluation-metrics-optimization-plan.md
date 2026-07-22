# Agent 评测指标优化实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 优化 MES Agent 评测指标：提升 Step Efficiency、让 Plan Quality/Adherence 基于真实 reasoning 评分，同时保持其他指标稳定。

**Architecture:** 在 `agent_client.py` 评测请求中注入最小工具集系统提示以约束 Agent 工具调用；捕获 Hermes `thinking` chunk，用规则提取关键决策点并写入 DeepEval trace metadata，供 Plan 指标评估。

**Tech Stack:** Python 3.11, DeepEval 4.0.7, Hermes CLI, httpx, asyncio

## Global Constraints

- 只修改评测相关代码，不直接修改生产环境 `SOUL.md`
- 所有新提示仅作用于评测 HTTP 请求
- 保持 Tool Correctness 默认配置不变
- MCPUseMetric 第二批再加入，本次不涉及
- 使用 DeepSeek `deepseek-v4-flash` 作为 LLM-as-a-Judge

---

## Task 1: 在 AgentClient 中注入最小工具集系统提示

**Files:**
- Modify: `mfgbrain/evaluation/agent_client.py:180-220`
- Test: `mfgbrain/evaluation/run_eval.py`（运行单条用例验证 Step Efficiency）

**Interfaces:**
- Consumes: `_run_http` 中已有的 `payload` 构造逻辑
- Produces: 在 `messages` 列表前插入一条 `system` 消息

- [ ] **Step 1: 定义最小工具集系统提示常量**

在 `agent_client.py` 顶部（imports 之后）添加：

```python
MINIMAL_TOOLSET_PROMPT = """\
You are being evaluated. Follow the minimal toolset principle:

Before calling any tool, classify the user question into one of these types and use ONLY the listed tools:

- equipment_status query: query_equipment_status
- sensor_trend query: query_sensor_trend
- alarm_history query: query_alarm_history
- spare_parts query: query_spare_parts
- workorder query: query_workorders
- fault_diagnosis: query_equipment_status, query_sensor_trend, query_alarm_history, query_fault_patterns, get_equipment_subgraph

Do NOT call additional tools "for completeness" if the question can be answered with the minimal set.\
"""
```

- [ ] **Step 2: 在 HTTP payload 中插入 system 提示**

找到 `_run_http` 中的 `payload` 构造代码：

```python
payload = {
    "model": "hermes-agent",
    "messages": [{"role": "user", "content": user_prompt}],
    "stream": True,
    "session_id": f"eval-{int(time.time())}",
}
```

修改为：

```python
payload = {
    "model": "hermes-agent",
    "messages": [
        {"role": "system", "content": MINIMAL_TOOLSET_PROMPT},
        {"role": "user", "content": user_prompt},
    ],
    "stream": True,
    "session_id": f"eval-{int(time.time())}",
}
```

- [ ] **Step 3: 运行单条用例验证 Step Efficiency 提升**

运行：

```powershell
cd "d:\6月项目"
D:\python311\python.exe -m mfgbrain.evaluation.run_eval --mode http --limit 1 --no-upload 2>&1
```

Expected: Step Efficiency 评分 >= 0.75，Tool Correctness 保持 1.0

- [ ] **Step 4: Commit**

```bash
git add mfgbrain/evaluation/agent_client.py
git commit -m "feat(eval): inject minimal toolset prompt during evaluation to improve step efficiency"
```

---

## Task 2: 捕获 thinking chunk 并提取 plan 写入 trace

**Files:**
- Modify: `mfgbrain/evaluation/agent_client.py:1-30`, `mfgbrain/evaluation/agent_client.py:140-170`, `mfgbrain/evaluation/agent_client.py:230-250`
- Test: `mfgbrain/evaluation/run_eval.py`（运行单条用例验证 Plan 指标）

**Interfaces:**
- Consumes: `_collect_chunk` 中 `thinking` 类型 chunk
- Produces: `update_current_trace(metadata={..., "agent_reasoning": str, "agent_plan": List[str]})`

- [ ] **Step 1: 添加 reasoning 收集变量和 plan 提取函数**

在 `AgentClient` 类的 `__init__` 之后添加静态方法：

```python
@staticmethod
def _extract_plan_from_reasoning(reasoning_text: str) -> List[str]:
    """从 reasoning 文本中用规则提取关键决策点作为 plan"""
    if not reasoning_text:
        return []

    patterns = [
        r"(?:用户意图|用户想问|用户询问|问题是)[是为：:]\s*(.+?)(?:[。；\n]|$)",
        r"(?:决定|需要|应该|我将|我要|先)[调用调]?用?\s*([a-z_]+)\s*(?:工具|获取|查询)?",
        r"(?:基于|根据|从)\s*(.+?)(?:结果|数据|信息)",
        r"(?:接下来|然后|最后|再)[，,\s]*(.*?)($|[。；\n])",
    ]

    plan: List[str] = []
    seen: set = set()
    for pattern in patterns:
        for match in re.finditer(pattern, reasoning_text, re.IGNORECASE):
            sentence = match.group(0).strip(" 。；\n")
            if sentence and sentence not in seen:
                seen.add(sentence)
                plan.append(sentence)

    return plan
```

- [ ] **Step 2: 在 `_run_http` 和 `_run_local` 中累积 reasoning 文本**

在 `_run_http` 和 `_run_local` 方法开头添加：

```python
reasoning_parts: List[str] = []
```

在 `_collect_chunk` 中处理 `thinking` 类型：

```python
elif chunk_type == "thinking":
    reasoning_parts.append(chunk.get("content", ""))
```

由于 `_collect_chunk` 是静态方法，需要把 `reasoning_parts` 作为参数传入，或在调用处单独处理。

建议改为：在 `_run_http` / `_run_local` 中直接处理 thinking chunk，不经过 `_collect_chunk`。

更简单的方式：在 `_collect_chunk` 的 signature 中增加可选的 `reasoning_parts` 参数：

```python
@staticmethod
def _collect_chunk(
    chunk: Dict[str, Any],
    tool_calls: List[Dict[str, Any]],
    tool_results: List[Dict[str, Any]],
    final_text_parts: List[str],
    reasoning_parts: Optional[List[str]] = None,
) -> None:
    ...
    elif chunk_type == "thinking":
        if reasoning_parts is not None:
            reasoning_parts.append(chunk.get("content", ""))
```

- [ ] **Step 3: 将 reasoning 和 plan 写入 trace metadata**

在 `run_case_sync` 的第二个 `update_current_trace` 调用中，将 `metadata` 扩展为：

```python
reasoning_text = "\n".join(reasoning_parts).strip()
agent_plan = self._extract_plan_from_reasoning(reasoning_text)

update_current_trace(
    output=final_text,
    tools_called=[...],
    expected_tools=expected_tools,
    retrieval_context=...,
    metadata={
        "case_id": case_id,
        "scenario_id": scenario_id,
        "equipment_id": equipment_id,
        "agent_reasoning": reasoning_text,
        "agent_plan": agent_plan,
    },
)
```

- [ ] **Step 4: 运行单条用例验证 Plan 指标有具体评分**

运行：

```powershell
cd "d:\6月项目"
D:\python311\python.exe -m mfgbrain.evaluation.run_eval --mode http --limit 1 --no-upload 2>&1
```

Expected: Plan Quality 和 Plan Adherence 给出基于 reasoning 的具体评分（不再只是默认分），reasoning 文本出现在 trace metadata 中。

- [ ] **Step 5: Commit**

```bash
git add mfgbrain/evaluation/agent_client.py
git commit -m "feat(eval): capture hermes thinking chunk and extract plan for trace"
```

---

## Task 3: 全量验证并更新报告

**Files:**
- Test: `mfgbrain/evaluation/run_eval.py`
- Modify: `mfgbrain/evaluation/reports.py`（如需要展示新 metadata）

**Interfaces:**
- Consumes: Task 1 和 Task 2 的改动
- Produces: 完整评测报告

- [ ] **Step 1: 运行 5-10 条用例全量验证**

运行：

```powershell
cd "d:\6月项目"
D:\python311\python.exe -m mfgbrain.evaluation.run_eval --mode http --limit 5 --no-upload 2>&1
```

Expected:
- Step Efficiency 平均分 >= 0.6（相比之前 0.25 提升）
- Tool Correctness 保持 >= 0.9
- Plan Quality / Plan Adherence 给出非默认评分
- Faithfulness / Safety Compliance 不受影响

- [ ] **Step 2: 检查报告中的 metadata 展示**

查看生成的 Markdown 报告，确认 `agent_reasoning` 和 `agent_plan` 是否正确展示。

- [ ] **Step 3: Commit**

```bash
git add evaluation_reports/ docs/superpowers/plans/2026-07-06-agent-evaluation-metrics-optimization-plan.md
git commit -m "test(eval): validate optimized metrics on 5 test cases"
```

---

## Spec Coverage Check

| Spec Requirement | Implementing Task |
|---|---|
| 评测时单独注入最小工具集提示 | Task 1 |
| 用规则提取 reasoning 关键决策点生成 plan | Task 2 |
| Tool Correctness 保持默认配置 | 已满足，无需改动 |
| MCPUseMetric 第二批再加入 | 不在本计划范围 |
| Step Efficiency >= 0.75 | Task 1, Task 3 |
| Plan 指标基于 reasoning 评分 | Task 2, Task 3 |

## Placeholder Scan

- 无 TBD/TODO
- 无 "implement later"
- 所有代码步骤包含具体代码
- 所有命令包含预期输出

## Type Consistency

- `MINIMAL_TOOLSET_PROMPT`: `str`
- `_extract_plan_from_reasoning`: `(str) -> List[str]`
- `reasoning_parts`: `List[str]`
- `metadata["agent_reasoning"]`: `str`
- `metadata["agent_plan"]`: `List[str]`
