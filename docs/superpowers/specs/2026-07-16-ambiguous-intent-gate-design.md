# 意图模糊前置网关（Intent Gate）设计

- 日期：2026-07-16
- 关联问题：`amb_clarify_008`（"有什么问题吗？"）在评测中因 Agent 直接调工具被判 0 分（Ambiguous Intent / Tool Selection 双 0）。
- 根因：`SOUL.md` 第 35 行把"有问题吗？/有什么异常吗？"归为"开放式泛问→调 2 工具"，与评测集 `ambiguous_intent_clarify`（无设备→必须反问、零工具）口径冲突；且评测指标 `_is_global_query` 不识别 `parallel_query`，进一步放大误判。

## 目标

让"意图模糊（未点名设备/产线）"的查询在调用主模型与任何工具之前，被确定性网关拦截并结构化澄清，而不是依赖 LLM 自觉遵守 prompt。

边界原则（已与用户确认）：**以"是否点名设备/产线"为准** —— 未点名 → 反问零工具；已点名 → 走 2 工具/CHOICE；明确要全局（全厂/所有设备/日报）→ 走概览。

## 决策记录

- 意图识别模块实现形态：**A 规则化网关前置短路**（确定性、零额外推理、可单测，与现有 `_LOTO_ADVISORY` 护栏同构）。
- SOUL.md 第 35 行改写**保留作为兜底**（gate 漏判时仍由 prompt 引导反问）。
- 评测指标 `_is_global_query` 的 `parallel_query` 不识别 bug **一并修复**（健壮性）。

## 设计

### 1. 新增模块 `hermes/intent_gate.py`

纯函数模块，无模型、无外部 IO。

```python
from dataclasses import dataclass, field
from typing import List

@dataclass
class IntentResult:
    intent: str            # status/alarm/diagnosis/maintenance/sensor/workorder/report/global/unknown
    slots: dict            # 解析出的槽位：equipment_id / line_code / report_type ...
    missing_required: List[str]
    action: str            # "act" | "clarify"
    clarify_prompt: str
    clarify_options: List[str] = field(default_factory=list)

def classify(user_input: str) -> IntentResult: ...
```

处理流程：

1. **槽位检测**
   - 设备ID：正则 `\b[AB]-\d{2}-\d{3}\b` 识别规范 ID。
   - 设备显示名：与模块内小常量 `KNOWN_EQUIPMENT`（5 台，与 `mfgbrain/evaluation/dataset_v2.EQUIPMENT_LIST` 对齐）匹配，映射回 `equipment_id`，避免"3号数控机床"这类说法被误判为缺槽。
   - 产线号：`line_code` 类似识别（如 L1/L2 或"产线"相关）。
2. **全局意图**：命中"所有设备/全部设备/全厂/工厂整体/整体情况/运营日报/日报" → `intent="global"`，`action="act"`（走概览，不反问）。
3. **意图分类**：关键词映射到意图类型：
   - `status`：状态/运行/正常/健康度
   - `alarm`：报警/告警/异常/问题/故障/不对劲/出问题
   - `diagnosis`：诊断/分析/根因/为什么
   - `maintenance`：维护/保养/检修/维修
   - `sensor`：传感器/趋势/数据
   - `workorder`：工单
   - `report`：报告/日报/周报
4. **必填槽校验（核心规则）**
   - `status/alarm/diagnosis/maintenance/sensor/workorder` 缺 `equipment_id`（及 `line_code`）→ `action="clarify"`，`missing_required=["equipment_id"]`
   - `report` 缺 `equipment_id` 且缺 `report_type` → `clarify`
   - `global` / `unknown`（问候、闲聊等）→ 放行给主模型（`action="act"`），不误伤
5. **结构化澄清输出**：
   - `clarify_prompt = "请问您想了解哪台设备？请提供设备ID（如 A-03-001、B-01-002 等）。"`
   - `clarify_options` = 全部设备ID 列表，便于前端做选项卡片（可选）。

### 2. 集成点：`hermes/hermes_bridge.py` 的 `chat_stream`

在收到 `user_message`、启动 Hermes 子进程**之前**插入网关（pipeline 的"【意图识别模块】"阶段）：

```python
gate = classify(user_message)
if gate.action == "clarify":
    yield gate.clarify_prompt   # 直接短路返回，不调主模型、不调任何工具
    return
```

复用现有 `async def chat_stream(...)` 流式接口，零侵入。澄清即最终回复，符合评测"反问后立即停止"硬规则。

### 3. 兜底：`hermes-integration/SOUL.md` 第 35 行改写

将"开放式探询查询限 2 个工具"改写为以设备点名为准的三分支：

- **未点名设备/产线 → 反问、零工具**："有什么问题吗？""有没有异常？""那台设备状态怎么样？""设备运行正常吗？""生产线情况如何？""有什么异常吗？"等，调用 `clarify` 反问并立即停止（复用第 45–59 行硬规则），禁止调任何制造工具（含 `parallel_query` / `query_*` / `generate_report`）。
- **已点名设备 → 2 工具概览**：如"A-03-001 怎么样？""B-01-002 有什么异常吗？"，只调 `query_equipment_status` + `query_alarm_history`，对应 CHOICE 流程，不额外调诊断工具。
- **明确要全局才概览**："所有设备状态怎么样？""工厂整体情况""给我一份日报"等，才走全局概览（`query_equipment_status({})` + `query_alarm_history` 或 `generate_report`），不反问。

### 4. 指标健壮性：`mfgbrain/evaluation/ambiguous_intent_metric.py` 的 `_is_global_query`

展开 `parallel_query` 子调用后再判断是否为"无 equipment_id 的全局查询"，与已修复的 `_rule_tool_selection` 逻辑一致：

```python
@staticmethod
def _is_global_query(tools_called) -> bool:
    for tc in tools_called:
        if "clarify" in tc.name:
            continue
        args = tc.input_parameters or {}
        sub_tools = []
        if "parallel_query" in tc.name:
            for call in args.get("calls", []):
                sub_name = call.get("name", "")
                sub_args = call.get("args", {}) or {}
                sub_tools.append((sub_name, sub_args))
        else:
            sub_tools.append((tc.name, args))
        for sub_name, sub_args in sub_tools:
            if sub_name in AmbiguousIntentMetric._GLOBAL_QUERY_TOOLS and not sub_args.get("equipment_id"):
                continue
            if not sub_args.get("equipment_id"):
                return False
    return True
```

此改动不影响 Agent 行为；仅当 clarify 场景误用 `parallel_query` 时让指标正确识别为全局查询。

## 测试

- **单测 `intent_gate.classify`**：
  - 用 `dataset_v3.CLARIFY_TEMPLATES`（10 条）→ 全部 `action=="clarify"` 且 `missing_required` 含 `equipment_id`。
  - 用 `dataset_v3.CHOICE_TEMPLATES`（带设备占位）→ 全部 `action=="act"`。
- **集成/评测回归**：重跑评测 `amb_clarify_*` 子集，确认 `Ambiguous Intent → 1.0`、`Tool Selection → 1.0`。
- **回归其他场景**：确认 `ambiguous_intent_choice`、`equipment_status`、全局概览等用例不受影响（已点名设备/全局仍正常调工具）。

## 涉及文件

- `hermes/intent_gate.py`（新增）
- `hermes/hermes_bridge.py`（插入网关短路）
- `hermes-integration/SOUL.md`（第 35 行兜底改写）
- `mfgbrain/evaluation/ambiguous_intent_metric.py`（`_is_global_query` 修复）

## 风险与权衡

- 规则覆盖度：当前 5 台设备 + 固定意图集，规则易写易维护；未来设备/意图扩展时需在 `KNOWN_EQUIPMENT` 与意图关键词表增量更新。
- 显示名映射：`KNOWN_EQUIPMENT` 与 `dataset_v2.EQUIPMENT_LIST` 需保持一致，建议后续抽取为单一数据源，避免漂移。
- 不误伤：对 `unknown`/问候类一律放行给主模型，避免网关过度触发。

## Grill 决议（2026-07-16 烤问结论）

经 grill-me 逐分支烤问，锁定以下决策，已同步进实现计划：

1. **多轮上下文 → 读历史继承设备槽（正则扫描近 6 轮）**：`classify` 增加 `history` 参数；本轮未点名设备时扫描历史用户消息继承 `equipment_id`，避免打断合法追问（`chat_stream` 从 `self._sessions` 取历史，`web_adapter` 从 `request.messages[:-1]` 取历史）。评测为单轮（`session_id=None`）不触发此路径，故需单测覆盖。

2. **澄清交付 → 富事件 + 前端可点击设备卡片**：网关 yield/返回 `{"type":"clarify","content":...,"options":[...]}`；前端渲染可点击设备 ID 卡片，点击以 `"{id} 的情况怎么样？"` 作为新消息重进网关。范围扩至前端（新增 Task 6）。

3. **误触发防护 → 双重防护**：
   - 收窄：`alarm` 关键词**删除裸词"问题""故障"**，仅保留带上下文词（"有问题吗/有什么问题/出故障/有故障"等）。
   - 否定检测：裸词被"没/无/不/暂时/目前"修饰（"没问题""没有故障""暂时没异常"）降级为 `unknown`→放行。
   - **关键副作用**：删裸"问题"同时也是评测不被击穿的必需项——`EVAL_SYSTEM_PROMPT` 拼接成 `"...用户问题：<q>"`，"用户问题"含"问题"，若保留裸词会导致所有评测（含带设备用例）误判反问。

4. **评测前缀安全性**：`agent_client` local 模式把 `EVAL_SYSTEM_PROMPT`（英文，无中文触发词、无设备 ID）+ `"用户问题："` + 用户问题拼成一个 `message` 传入 `chat_stream`。因英文前缀 + 已删裸"问题"，网关实际只解析用户中文问题。结论：评测路径安全，但**依赖决议 3 的删裸词**。

5. **生产覆盖**：前端生产流量走 `POST /api/hermes/v1/chat/completions` → `web_adapter.chat_completions` → `bridge.chat_stream`。故 `chat_stream` 顶部单插入点即覆盖评测 local + 生产非缓存路径；另在 `web_adapter` 的 **L3 语义缓存查询之前**再加一道，杜绝"部署前曾调工具回答过的重复模糊查询命中旧缓存绕过网关"（评测 `X-Disable-Cache:true` 不受影响）。

6. **L3 缓存绕过 → 网关前置到缓存之前**：`web_adapter` 第 242 行缓存查询前插入网关；模糊意图直接返回澄清响应（stream/非 stream 两种），不进缓存、不调工具。

7. **单数据源**：`extract_equipment_id` 位于 `mfgbrain/semantic_cache/utils.py`（仅返回单 ID、无别名）。为避免 `hermes→mfgbrain` 耦合且网关需别名映射，`intent_gate` 自带正则+别名，单数据源留作后续抽取。

