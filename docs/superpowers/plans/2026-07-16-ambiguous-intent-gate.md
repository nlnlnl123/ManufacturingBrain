# 意图模糊前置网关（Intent Gate）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在调用主模型/工具前，用确定性规则网关拦截"未点名设备/产线"的模糊意图并结构化澄清，使 `ambiguous_intent_clarify` 场景的 Agent 不再误调工具。

**Architecture:** 新增纯函数模块 `hermes/intent_gate.py`（槽位检测 + 意图分类 + 必填槽校验 + 历史继承 + 否定词防护），在两个入口前置短路：
1. `hermes/hermes_bridge.chat_stream` 顶部（覆盖评测 local 路径 + 生产非缓存路径，生成器 yield）；
2. `hermes/web_adapter.chat_completions` 的 **L3 缓存查询之前**（覆盖生产重复查询，直接返回澄清响应）。
保留 `SOUL.md` 第 35 行改写作为兜底；修复评测指标 `_is_global_query` 对 `parallel_query` 的漏识别。

**Tech Stack:** Python 3（仅标准库 `re`/`dataclasses`）、pytest、deepeval `ToolCall`、前端 React（`ChatContext`/`ChatPage`）。

> 本计划已通过 grill-me 烤问，落入以下决议（详见 `specs/...-design.md` 末尾"Grill 决议"）：
> - 多轮上下文：读历史继承设备槽（正则扫描近 N 轮用户消息）。
> - 澄清交付：富事件 `{"type":"clarify",...}` + 前端可点击设备 ID 卡片。
> - 误触发防护：双重防护（删裸词"问题/故障" + 否定词检测降级）。
> - 评测前缀：EVAL_SYSTEM_PROMPT 为英文且无设备 ID，删除裸"问题"后网关实际只解析用户中文问题，路径安全。
> - 生产覆盖：生产 HTTP 路径经 `web_adapter → chat_stream`，单一插入点 `chat_stream` 即覆盖；另在 `web_adapter` 缓存前再加一道，杜绝重复模糊查询命中旧缓存。
> - L3 缓存绕过：网关前置到缓存之前（两处插入）。

---

### Task 1: 实现意图识别网关 `hermes/intent_gate.py`

**Files:**
- Create: `hermes/intent_gate.py`
- Test: `tests/hermes/test_intent_gate.py`

**Interfaces:**
- Produces: `IntentResult` (dataclass) 与 `classify(user_input, history=None) -> IntentResult`，供 Task 2 / Task 3 调用。

**关键设计（含 grill 决议）：**
- `classify(user_input, history: Optional[List[str]] = None)`：先解析 `user_input`，若无设备/产线槽则**正则扫描 `history`（近 N=6 轮，从新到旧）**继承设备槽（决议：读历史继承设备槽 / 正则扫描）。
- 设备 ID 正则 `\b[AB]-\d{2}-\d{3}\b` + 模块内 `KNOWN_EQUIPMENT` 别名映射（5 台，与 `dataset_v2.EQUIPMENT_LIST` 对齐）。`intent_gate` 自带，避免 `hermes→mfgbrain` 耦合（单数据源留作后续）。
- **双重防护（误触发）**：
  - 收窄：`alarm` 关键词**删除裸词"问题""故障"**，仅保留"有问题吗/有什么问题/出故障/有故障/报警/告警/异常/不对劲/出问题"等带上下文词。
  - 否定检测：若裸词"异常"被"没/无/不/暂时/目前/没有"修饰（如"没问题""没有故障""暂时没异常"），降级为 `unknown`→放行主模型。
- 全局意图关键词优先 → `action="act"`。
- 必填槽校验：缺设备/产线 → `action="clarify"`，`missing_required=["equipment_id"]`（或含 `line_code`）。
- `IntentResult` 增加 `clarify_options`（设备 ID 列表）+ 保留 `clarify_prompt`，供富事件交付（决议：富事件+前端卡片）。

- [ ] **Step 1: 写失败测试**

```python
# tests/hermes/test_intent_gate.py
from hermes.intent_gate import classify, IntentResult


def test_clarify_templates_all_clarify():
    questions = [
        "那台设备状态怎么样？", "帮我查一下最近的告警。", "看一下传感器数据。",
        "有没有异常？", "帮我建个工单。", "设备健康度多少？",
        "最近有什么故障？", "对比一下两台设备的报警次数。", "那台设备工单进度？",
        "设备运行正常吗？", "生产线情况如何？", "那台机器最近老是出问题。",
        "有什么问题吗？", "发个报告给我。", "需要维护吗？",
    ]
    for q in questions:
        r = classify(q)
        assert r.action == "clarify", f"应为 clarify: {q} -> {r}"
        assert "equipment_id" in r.missing_required, f"缺 equipment_id: {q} -> {r}"


def test_choice_templates_with_device_act():
    questions = [
        "A-03-001 怎么样？", "B-01-002 有什么异常吗？",
        "帮我看看 A-03-003 的情况。", "A-03-001 最近不太对劲,帮我分析一下。",
    ]
    for q in questions:
        r = classify(q)
        assert r.action == "act", f"应为 act: {q} -> {r}"
        assert r.slots.get("equipment_id"), f"应解析出设备ID: {q} -> {r}"


def test_global_intent_acts():
    for q in ["所有设备状态怎么样？", "工厂整体情况", "给我一份日报", "全厂报警概况"]:
        r = classify(q)
        assert r.action == "act" and r.intent == "global"


def test_display_name_resolves_to_id():
    r = classify("3号数控机床状态怎么样？")
    assert r.action == "act" and r.slots.get("equipment_id") == "A-03-001"


def test_negation_not_clarify():
    # 双重防护：否定句不应误触发
    for q in ["好的，没问题", "目前没有故障", "暂时没异常", "没有问题了"]:
        r = classify(q)
        assert r.action == "act", f"否定句应放行: {q} -> {r}"


def test_history_inherits_equipment():
    # 读历史继承设备槽（决议）
    history = ["帮我看看 A-03-001 的情况。", "它的报警有哪些？"]
    r = classify("有什么异常吗？", history=history)
    assert r.action == "act", f"历史应继承设备: {r}"
    assert r.slots.get("equipment_id") == "A-03-001"


def test_greeting_passes_through():
    r = classify("你好")
    assert r.action == "act" and r.intent == "unknown"
```

- [ ] **Step 2: 运行测试确认失败**
Run: `cd d:\6月项目 && python -m pytest tests/hermes/test_intent_gate.py -v`
Expected: FAIL（`ModuleNotFoundError: hermes.intent_gate`）

- [ ] **Step 3: 写最小实现**（要点：收窄关键词 + 否定检测 + history 参数 + 富事件字段）

```python
# hermes/intent_gate.py
from __future__ import annotations
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

KNOWN_EQUIPMENT: List[Dict[str, str]] = [
    {"id": "A-03-001", "aliases": ["3号数控机床", "三号数控机床"]},
    {"id": "A-03-002", "aliases": ["4号数控机床", "四号数控机床"]},
    {"id": "A-03-003", "aliases": ["5号加工中心", "五号加工中心"]},
    {"id": "B-01-001", "aliases": ["1号注塑机", "一号注塑机"]},
    {"id": "B-01-002", "aliases": ["2号注塑机", "二号注塑机"]},
]

_EQUIPMENT_ID_RE = re.compile(r"\b[AB]-\d{2}-\d{3}\b")
_GLOBAL_KEYWORDS = ["所有设备", "全部设备", "全厂", "工厂整体", "整体情况", "运营日报", "日报"]
# 双重防护：alarm 已删除裸词"问题/故障"，仅保留带上下文词
_INTENT_KEYWORDS: Dict[str, List[str]] = {
    "report": ["报告", "周报"],
    "status": ["状态", "运行中", "运行正常", "正常吗", "健康度", "运行情况"],
    "alarm": ["报警", "告警", "异常", "不对劲", "出问题", "有问题吗", "有什么问题", "出故障", "有故障"],
    "diagnosis": ["诊断", "分析", "根因", "为什么", "怎么回事"],
    "maintenance": ["维护", "保养", "检修", "维修", "需要维护吗", "需要保养"],
    "sensor": ["传感器", "趋势", "数据"],
    "workorder": ["工单"],
}
_DEVICE_REQUIRED_INTENTS = {"status", "alarm", "diagnosis", "maintenance", "sensor", "workorder"}
_NEGATION_PREFIX = ("没", "无", "不", "暂时", "目前", "没有")


@dataclass
class IntentResult:
    intent: str
    slots: Dict[str, str] = field(default_factory=dict)
    missing_required: List[str] = field(default_factory=list)
    action: str = "act"                     # "act" | "clarify"
    clarify_prompt: str = ""
    clarify_options: List[str] = field(default_factory=list)


def _detect_equipment(text: str) -> str:
    m = _EQUIPMENT_ID_RE.search(text)
    if m:
        return m.group(0)
    for eq in KNOWN_EQUIPMENT:
        for alias in eq["aliases"]:
            if alias in text:
                return eq["id"]
    return ""


def _is_negated(keyword: str, text: str) -> bool:
    """否定检测：keyword 前 2 字内出现否定词则视为否定句"""
    idx = text.find(keyword)
    if idx <= 0:
        return False
    window = text[max(0, idx - 2):idx]
    return any(neg in window for neg in _NEGATION_PREFIX)


def classify(user_input: str, history: Optional[List[str]] = None) -> IntentResult:
    text = (user_input or "").strip()
    equipment_id = _detect_equipment(text)

    # 1) 全局意图优先
    if any(kw in text for kw in _GLOBAL_KEYWORDS):
        return IntentResult(intent="global", slots={"equipment_id": equipment_id}, action="act")

    # 2) 产线级模糊 → 澄清
    if ("生产线" in text or "产线" in text) and not equipment_id:
        return IntentResult(
            intent="line", slots={}, missing_required=["line_code", "equipment_id"],
            action="clarify",
            clarify_prompt="请问您想了解哪条产线或哪台设备？请提供产线编号或设备ID（如 A-03-001）。",
            clarify_options=[eq["id"] for eq in KNOWN_EQUIPMENT],
        )

    # 3) 意图分类（首个命中优先）
    intent = "unknown"
    for intent_type, keywords in _INTENT_KEYWORDS.items():
        for kw in keywords:
            if kw in text:
                # 双重防护：裸词被否定则跳过该意图
                if intent_type == "alarm" and _is_negated(kw, text):
                    continue
                intent = intent_type
                break
        if intent != "unknown":
            break

    # 4) 闲聊/未知 → 放行
    if intent == "unknown":
        return IntentResult(intent="unknown", slots={"equipment_id": equipment_id}, action="act")

    # 5) 必填槽校验（含历史继承）
    if intent in _DEVICE_REQUIRED_INTENTS and not equipment_id and history:
        for prev in history[::-1][:6]:               # 近 6 轮，从新到旧
            eq = _detect_equipment(prev)
            if eq:
                equipment_id = eq
                break

    if intent in _DEVICE_REQUIRED_INTENTS and not equipment_id:
        options = [eq["id"] for eq in KNOWN_EQUIPMENT]
        return IntentResult(
            intent=intent, slots={}, missing_required=["equipment_id"],
            action="clarify",
            clarify_prompt="请问您想了解哪台设备？请提供设备ID（如 A-03-001、B-01-002 等）。",
            clarify_options=options,
        )

    if intent == "report" and not equipment_id:
        return IntentResult(
            intent="report", slots={}, missing_required=["equipment_id", "report_type"],
            action="clarify",
            clarify_prompt="请问您想查看哪台设备的报告？请提供设备ID（如 A-03-001），或说明报告类型（如运营日报）。",
            clarify_options=[eq["id"] for eq in KNOWN_EQUIPMENT],
        )

    return IntentResult(intent=intent, slots={"equipment_id": equipment_id}, action="act")
```

- [ ] **Step 4: 运行测试确认通过**
Run: `cd d:\6月项目 && python -m pytest tests/hermes/test_intent_gate.py -v`
Expected: PASS（全部 7 个测试）

- [ ] **Step 5: 提交**
```bash
git add hermes/intent_gate.py tests/hermes/test_intent_gate.py
git commit -m "feat(hermes): 新增意图识别网关 intent_gate（历史继承+双重误触发防护）"
```

---

### Task 2: `chat_stream` 入口接入网关（生成器短路）

**Files:**
- Modify: `hermes/hermes_bridge.py`（`chat_stream` 方法顶部，docstring 之后、`if self.runtime_available:` 之前）
- Test: `tests/hermes/test_intent_gate_integration.py`

**Interfaces:** 消费 `classify(user_input, history)`；模糊时 yield 富事件 `{"type":"clarify","content":...,"options":[...]}` + `{"type":"done"}`，不启动 Hermes、不调工具。

- [ ] **Step 1: 写失败测试**

```python
# tests/hermes/test_intent_gate_integration.py
import asyncio, pytest
from hermes.hermes_bridge import HermesBridge

def test_clarify_short_circuits_without_runtime():
    bridge = HermesBridge.__new__(HermesBridge)
    bridge.runtime_available = False
    bridge.hermes_available = False
    events = []
    async def collect():
        async for ev in bridge.chat_stream("有什么问题吗？"):
            events.append(ev)
    asyncio.run(collect())
    types = [e.get("type") for e in events]
    assert "error" not in types
    assert types[-1] == "done"
    clarify = [e for e in events if e.get("type") == "clarify"]
    assert clarify, "应产出 clarify 富事件"
    assert "设备ID" in clarify[0].get("content", "")
    assert clarify[0].get("options")  # 富事件含可选项
```

- [ ] **Step 2: 运行测试确认失败**
Run: `cd d:\6月项目 && python -m pytest tests/hermes/test_intent_gate_integration.py -v`
Expected: FAIL

- [ ] **Step 3: 插入网关短路**

在 `hermes/hermes_bridge.py` 顶部 import 区增加：
```python
from hermes.intent_gate import classify as _gate_classify
```
在 `chat_stream` 方法体第一行（docstring 之后）插入：
```python
        # ── 意图识别网关（前置短路，覆盖评测 local + 生产非缓存路径）──
        _history = None
        if session_id and self._sessions.get(session_id) is not None:
            _history = [m.get("content", "") for m in self._sessions[session_id].get("messages", []) if m.get("role") == "user"]
        _gate = _gate_classify(message, history=_history)
        if _gate.action == "clarify":
            yield {"type": "clarify", "content": _gate.clarify_prompt, "options": _gate.clarify_options}
            yield {"type": "done"}
            return
```
> 注：`message` 在生产为干净用户文本；评测 local 为 `EVAL_SYSTEM_PROMPT\n\n用户问题：<q>`——因英文前缀 + 已删裸"问题"，实际只解析用户问题（见 spec 评测前缀说明）。

- [ ] **Step 4: 运行测试确认通过**
Run: `cd d:\6月项目 && python -m pytest tests/hermes/test_intent_gate_integration.py -v`
Expected: PASS

- [ ] **Step 5: 提交**
```bash
git add hermes/hermes_bridge.py tests/hermes/test_intent_gate_integration.py
git commit -m "feat(hermes): chat_stream 接入意图网关，模糊意图前置短路（富事件）"
```

---

### Task 3: `web_adapter` 在 L3 缓存之前接入网关（覆盖重复查询）

**Files:**
- Modify: `hermes/web_adapter.py`（`chat_completions` 内，L3 缓存查询（约 line 242）**之前**）
- Test: `tests/hermes/test_web_adapter_gate.py`

**Interfaces:** 消费 `classify(user_input, history)`；模糊时**直接返回**澄清响应（stream / 非 stream 两种），不经缓存、不进模型。

- [ ] **Step 1: 写失败测试**
```python
# tests/hermes/test_web_adapter_gate.py
from hermes import web_adapter

def test_gate_before_cache_returns_clarify(monkeypatch):
    # 即便 L3 缓存命中，模糊意图也应先反问
    monkeypatch.setattr(web_adapter, "_get_cache_store", lambda: None)
    req = web_adapter.ChatCompletionRequest(
        model="hermes-agent",
        messages=[{"role": "user", "content": "有什么问题吗？"}],
        stream=False, session_id="s1",
    )
    # 用 TestClient 或直接调用 chat_completions 的纯函数部分
    ...  # 视 web_adapter 可测性，必要时抽出 _maybe_gate(user_msg, history) 辅助函数
```

- [ ] **Step 2: 抽出可复用辅助并插入**

在 `web_adapter.py` 增加辅助（供 chat_completions 复用）：
```python
def _clarify_response(request, gate) -> "Response":
    content = gate.clarify_prompt
    options = gate.clarify_options
    if request.stream:
        async def gen():
            yield _sse_chunk(content)
            yield _sse_event("clarify_options", {"options": options})
            yield _sse_event("done", {"status": "complete"})
        return StreamingResponse(gen(), media_type="text/event-stream")
    return JSONResponse(content={"type": "clarify", "content": content, "options": options})
```
在 `chat_completions` 中、L3 缓存查询之前插入：
```python
        history = [m.content for m in request.messages[:-1] if m.role == "user"]
        _gate = _gate_classify(user_msg, history=history)
        if _gate.action == "clarify":
            return _clarify_response(request, _gate)
```

- [ ] **Step 3: 运行测试确认通过**
- [ ] **Step 4: 提交**
```bash
git add hermes/web_adapter.py tests/hermes/test_web_adapter_gate.py
git commit -m "feat(hermes): web_adapter 在 L3 缓存前接入意图网关，覆盖重复模糊查询"
```

---

### Task 4: `SOUL.md` 第 35 行兜底改写

**Files:** Modify: `hermes-integration/SOUL.md:35`

- [ ] **Step 1: 替换第 35 行**（与方案一致，三分支：未点名→反问零工具 / 已点名→2 工具 / 全局→概览）
见 spec 第 77–83 行原文。
- [ ] **Step 2: 核对与第 34 行最小工具集规则不冲突**
- [ ] **Step 3: 提交**
```bash
git add hermes-integration/SOUL.md
git commit -m "docs(hermes): SOUL 第35行改为按设备点名分流，模糊意图反问兜底"
```
> 注：`:ro` 绑定挂载，改动后需 `docker restart hermes-agent-dev`（见 memory 81232574）。

---

### Task 5: 修复评测指标 `_is_global_query` 对 `parallel_query` 的漏识别

**Files:** Modify: `mfgbrain/evaluation/ambiguous_intent_metric.py:142-153`
**内容同原计划 Task 4**（展开 `parallel_query` 子调用）。测试 `tests/unit/mfgbrain/evaluation/test_ambiguous_intent_metric.py` 三例。
- [ ] 提交：`fix(eval): _is_global_query 展开 parallel_query 子调用，修复 clarify 误判`

---

### Task 6: 前端渲染澄清富事件（可点击设备卡片）

**Files:** Modify: `frontend/src/stores/ChatContext.tsx`（或消息渲染处）、`frontend/src/pages/ChatPage.tsx`、`frontend/src/components/`（消息气泡）
**Interfaces:** 消费事件 `{"type":"clarify","content":...,"options":[...]}`；渲染为文本 + 设备 ID 可点击卡片。

- [ ] **Step 1: ChatContext 收集 clarify 事件**
在流式消费中识别 `type === "clarify"`，存入消息（携带 `options`）。
- [ ] **Step 2: 渲染卡片**
消息气泡内渲染 `content` 文本 + 一行可点击按钮（每个 `options` 一个）。
- [ ] **Step 3: 点击行为**
点击设备 ID → 以该 ID 构造追问（如 `"{id} 的情况怎么样？"`）作为新用户消息发送，重新进网关（本次带设备 → `act` → 模型）。
- [ ] **Step 4: 提交**
```bash
git add frontend/src
git commit -m "feat(frontend): 渲染意图网关澄清事件为可点击设备卡片"
```
> 注：前端改动需按 memory 16159808 重新 build 并 docker cp 到 frontend-dev，再 `nginx -s reload`。

---

### Task 7: 评测回归验证

**Files:** 无代码改动；验证 Task 1–6。

- [ ] **Step 1: 重启容器使 SOUL.md / 代码生效**
```bash
docker restart hermes-agent-dev
```
（前端若改动需按 memory 16159808 重新部署；web_adapter/bridge 改动随 hermes-agent-dev 重启生效。）
- [ ] **Step 2: 单元测试全集**
```bash
cd d:\6月项目 && python -m pytest tests/hermes tests/unit/mfgbrain/evaluation/test_ambiguous_intent_metric.py -v
```
Expected: 全部 PASS
- [ ] **Step 3: 运行评测核对 `amb_clarify` 子集**
确认 `Ambiguous Intent` 与 `Tool Selection` 均为 ✅；`ambiguous_intent_choice` / `equipment_status` / 全局概览不受影响。
> 入口：`python -m mfgbrain.evaluation.runner --help` 查具体命令。

---

## 自审要点（实现前对照 spec + grill 决议）

- 4 项原改动映射：Task1(gate)、Task2(bridge)、Task4(SOUL)、Task5(指标)；新增 Task3(web_adapter 缓存前)、Task6(前端卡片)、Task7(回归)。
- `classify(user_input, history=None)` 签名在 Task1 定义，Task2/Task3 消费，含 history 参数（决议：读历史继承）。
- 双重防护：删裸词 + 否定检测（决议），且删裸"问题"是评测前缀不被击穿的**必需项**。
- 澄清交付：富事件 `type:"clarify"` + `options`（决议：前端卡片），含 web_adapter 两种响应形态。
- 生产覆盖：chat_stream（评测 local + 生产非缓存）与 web_adapter 缓存前（生产重复查询）双插入点。
- `KNOWN_EQUIPMENT` 与 `dataset_v2.EQUIPMENT_LIST` 5 个 ID 一致；网关自带正则避免耦合。
- 网关短路事件类型（clarify + done）与既有 yield 契约一致，前端/评测可解析。
