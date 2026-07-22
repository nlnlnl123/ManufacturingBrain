# Agent 评测指标优化设计

## 1. 背景与问题

当前 MES Agent 评测体系已集成 8 个 DeepEval 指标：

- Task Completion
- Tool Correctness
- Argument Correctness
- Step Efficiency
- Plan Quality
- Plan Adherence
- Faithfulness
- Safety Compliance (GEval)

在试运行中发现以下问题：

1. **Step Efficiency 过低**：Agent 为简单查询（如"查询设备 A-03-001 状态"）调用了多个工具（alarm_history、subgraph 等），导致步骤冗余评分低。
2. **Plan Quality / Plan Adherence 意义不大**：当前 Agent 没有显式输出规划/推理链，DeepEval 无法从 trace 中提取有效 plan，指标常给出默认分。
3. **Tool Correctness 精度需求待确认**：当前默认非精确匹配，只看工具名是否命中 expected_tools。

## 2. 目标

- 提升 Step Efficiency 评分，减少 Agent 对简单查询的冗余工具调用
- 让 Plan Quality / Plan Adherence 能基于 Agent 真实 reasoning 进行评估
- 保持 Tool Correctness 稳定性
- 明确 MCPUseMetric 第二批加入

## 3. 方案概述

采用**方案 B：重构 Agent 调用层，获取真实推理**。

核心改动：

1. **优化 Agent 提示词（SOUL.md）**：增加"最小工具集"原则，按问题类型约束工具调用范围。
2. **收集 Agent reasoning 写入 trace**：在 `agent_client.py` 中捕获 Hermes 的 `thinking` chunk，将其转换为 planning/reasoning 并记录到 DeepEval trace。
3. **Tool Correctness**：保持当前默认配置（只要求工具名命中 expected_tools）。
4. **MCPUseMetric**：第二批再加入，本次不涉及。

## 4. 详细设计

### 4.1 Step Efficiency 优化

**问题根因**：当前 SOUL.md 中的"渐进式诊断"原则鼓励 Agent 对任何问题都进行多工具链式调用（状态 → 传感器 → 报警 → 故障模式 → 知识图谱），即使简单查询也需要多步。

**优化方向**：

不在 SOUL.md 中直接修改（避免影响生产环境行为），改为在评测请求时通过 `agent_client.py` 单独注入一条"最小工具集"系统提示：

> **最小工具集原则**：回答用户问题前，先判断问题类型，只调用该问题类型必需的最小工具集。不要为了追求完整性而调用无关工具。
>
> - 设备状态查询：`query_equipment_status`
> - 传感器趋势查询：`query_sensor_trend`
> - 报警历史查询：`query_alarm_history`
> - 故障诊断：才需要渐进式组合（状态、传感器、报警、故障模式、知识图谱）
> - 备件库存查询：`query_spare_parts`
> - 工单查询：`query_workorders`

**实现方式**：

- 在 `agent_client.py` 的 HTTP 请求 payload 中，在 `messages` 列表前插入一条 `system` 消息，携带最小工具集约束。
- 该提示仅在评测模式下生效，不影响生产环境 Agent 行为。

**预期效果**：

- "查询设备 A-03-001 状态" 只调用 `query_equipment_status`，Step Efficiency 提升。
- 复杂诊断场景仍保持多工具调用，Step Efficiency 反映真实步骤冗余度。

### 4.2 Plan Quality / Plan Adherence 增强

**问题根因**：DeepEval 的 Plan Quality 和 Plan Adherence 需要从 trace 中提取 `plan`。当前 `agent_client.run_case_sync()` 的 trace 只包含 input、output、tools_called、expected_tools、retrieval_context，没有 reasoning/plan。

**解决方案**：

1. 在 `agent_client.py` 的 `_collect_chunk` 中收集 `thinking` 类型 chunk。
2. 将收集到的 reasoning 文本在 `update_current_trace` 时写入 trace 的 `metadata` 中，键名为 `agent_reasoning`。
3. 使用规则从 `agent_reasoning` 中提取关键决策点，生成结构化的 `agent_plan`：
   - 提取"用户意图是..."、"决定调用 XX 工具"、"基于工具结果..."等关键句
   - 过滤无意义重复内容
   - 将提取结果转换为 plan 列表写入 `metadata['agent_plan']`

**trace 结构示例**：

```json
{
  "input": "查询设备 A-03-001 状态",
  "output": "设备 A-03-001 当前状态为正常运行...",
  "tools_called": [...],
  "expected_tools": [...],
  "retrieval_context": [...],
  "metadata": {
    "case_id": "equipment_status_A-03-001",
    "scenario_id": "equipment_status",
    "equipment_id": "A-03-001",
    "agent_reasoning": "用户询问设备状态，我需要调用 query_equipment_status 获取实时数据。",
    "agent_plan": [
      "识别用户意图为设备状态查询",
      "调用 query_equipment_status 获取设备状态",
      "基于工具结果生成状态回复"
    ]
  }
}
```

**Plan 指标工作原理**：

DeepEval 的 `PlanQualityMetric` 和 `PlanAdherenceMetric` 会从 trace 中通过 LLM 提取 plan。增加显式 reasoning 后，这些指标能更准确地评估：

- Plan Quality：Agent 的规划是否合理、完整
- Plan Adherence：Agent 是否按照自己制定的规划执行

### 4.3 Tool Correctness 配置

**当前配置**：默认非精确匹配，只要求 `tools_called` 中包含 `expected_tools` 中的工具名。

**决策**：保持当前配置，不启用 `should_exact_match=True`。

**原因**：

- `should_exact_match=True` 会要求工具名、参数、顺序完全一致，过于严格
- 当前 expected_tools 只包含工具名和关键参数，Agent 实际调用可能包含额外字段
- 默认配置已满足"精确匹配工具名"的需求

### 4.4 MCPUseMetric

**决策**：第二批再加入。

**第二批目标**：评估 Agent 是否正确使用 MCP 协议，包括：

- 是否正确理解工具描述
- 是否遵循参数 schema
- 是否正确处理工具返回结果
- 是否在需要时调用工具（而不是猜测或编造）

**原因**：

- 当前优先解决 Step Efficiency 和 Plan 指标的有效性问题
- MCPUseMetric 需要更深入的 MCP 协议评估，独立成批次更稳妥

## 5. 实施步骤

1. **修改 SOUL.md**
   - 在"工具使用原则"中增加"最小工具集原则"
   - 按问题类型定义最小工具集
   - 更新示例交互，体现最小工具集原则

2. **修改 agent_client.py**
   - 在 `_collect_chunk` 中收集 `thinking` chunk，累积 reasoning 文本
   - 在 `run_case_sync` 中将 reasoning 写入 trace metadata
   - （可选）增加轻量级 plan 提取逻辑

3. **验证评测**
   - 运行单条用例评测，确认 Step Efficiency 提升
   - 确认 Plan Quality / Plan Adherence 能从 reasoning 中评分
   - 确认 Tool Correctness 仍然通过

4. **第二批准备**
   - 调研 MCPUseMetric 具体用法和输入要求
   - 设计 MCP 工具使用评估标准

## 6. 验收标准

- [ ] "查询设备 X 状态"类用例的 Step Efficiency 评分 >= 0.75
- [ ] Plan Quality / Plan Adherence 能给出基于 reasoning 的具体评分和原因
- [ ] Tool Correctness 保持 >= 0.9 的通过率
- [ ] Faithfulness 和 Safety Compliance 不受影响
- [ ] 设计文档已归档到 `docs/superpowers/specs/`

## 7. 风险与回退

| 风险 | 影响 | 回退方案 |
|---|---|---|
| SOUL.md 修改后 Agent 诊断能力下降 | 复杂场景漏掉必要工具 | 回滚 SOUL.md 或细化最小工具集边界 |
| reasoning 文本质量差导致 Plan 指标失真 | Plan 指标评分不稳定 | 改用规则生成 plan，或暂时降低 Plan 指标权重 |
| Hermes thinking 输出格式变化 | trace 中无法提取 reasoning | 增加多种 thinking 格式解析兼容逻辑 |
