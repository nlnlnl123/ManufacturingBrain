# MCP 工具与 Skill 冗余清理设计方案

## 1. 背景与目标

### 1.1 当前问题

当前制造业 Agent 系统存在明显的工具/技能层级冗余：

- **MCP 工具层**：13 个独立工具，其中 `query_equipment_status` 与 `query_alarm_history` 在 90% 的场景下成对出现；`query_sensor_trend`、`query_fault_patterns`、`get_equipment_subgraph` 在诊断场景下几乎总是同时被调用。
- **Skill 层**：13 个 skill，存在大量触发词重叠。例如 `equipment_diagnosis` 与 `mes_equipment_status` 都命中"状态"类关键词；`daily_report` 与 `mes_daily_report` 都命中"日报"。
- **聚合工具与手工流程并存**：`generate_report` 一个工具即可生成日报，但 `daily_report` skill 又用 4 个工具手工拼接。
- **数据集复杂度**：V2/V3 数据集的 `expected_tools` 与 skill 硬规则不一致，导致 Tool Selection 和 Parameter Accuracy 指标难以设计。

### 1.2 设计目标

1. 将 MCP 工具从 13 个合并为 8 个，减少 Agent 的选择负担
2. 将 Skill 从 13 个合并为 7 个，消除触发词重叠
3. 删除 `parallel_query` 独立工具，但保留"并行调用"作为实现思想
4. 让数据集 `expected_tools` 与 Skill `required_tools` 严格对齐
5. 让前端/评测能清晰识别"技能触发指令"

## 2. 关键设计决策

| 决策项 | 选择 | 理由 |
|---|---|---|
| 重构力度 | 大破大立 | 当前系统已运行，但冗余已到必须重构的程度；历史评测结果不再严格可比 |
| `parallel_query` 处理 | 删除工具，保留思想 | 并行能力下沉到粗粒度工具内部；跨域调用通过顺序调用表达，由运行时框架自动并行 |
| Skill 判定 | 语义强度优先 | 简单状态查询只命中 `equipment_status`，诊断类查询才命中 `fault_diagnosis`，避免 tool 数降序导致的误判 |
| 数据集锚点 | 以 Skill Registry 为唯一黄金标准 | 每个用例显式标注 `expected_skill`，`expected_tools` 从 skill 派生 |

## 3. MCP 工具层设计

### 3.1 工具合并映射

| 新工具 | 替代旧工具 | 参数 | 返回 |
|---|---|---|---|
| `get_equipment_overview` | `query_equipment_status` + `query_alarm_history` | `equipment_id`（必填）<br>`alarm_limit`（默认 10） | `status`<br>`health_score`<br>`active_alarms`<br>`alarm_history` |
| `get_equipment_health` | `query_sensor_trend` + `query_fault_patterns` + `get_equipment_subgraph` | `equipment_id`（必填）<br>`sensor_types`（数组，空则全查）<br>`depth`（默认 2） | `sensor_trends`<br>`fault_patterns`<br>`subgraph` |
| `get_equipment_quality` | `analyze_quality` | `equipment_id`（可选）<br>`hours`（默认 24）<br>`limit`（默认 200） | `quality_summary`<br>`defect_distribution`<br>`risk_level` |
| `query_workorders` | 保留 | `equipment_id`<br>`status`<br>`limit` | 工单列表 |
| `create_workorder` | 保留（不合并） | `equipment_id`<br>`fault_description`<br>`priority` | 创建的工单信息 |
| `update_workorder` | `update_workorder_status` 重命名 | `workorder_id`<br>`status`<br>`notes` | 更新后的工单信息 |
| `query_spare_parts` | 保留 | `part_id` 或 `equipment_model`<br>`low_stock_only` | 备件信息 |
| `generate_report` | 保留 | `report_type`: `daily` / `weekly`<br>`date` | 综合报告 |
| `submit_feedback` | 保留 | `pattern_id`<br>`correct`<br>`comment`<br>`actual_pattern_id` | 提交确认 |

### 3.2 删除的工具

- `query_equipment_status`
- `query_alarm_history`
- `query_sensor_trend`
- `query_fault_patterns`
- `get_equipment_subgraph`
- `analyze_quality`
- `update_workorder_status`（重命名为 `update_workorder`）
- `parallel_query`

### 3.3 内部并行实现

`get_equipment_overview` 和 `get_equipment_health` 在 MCP Server 内部并行调用底层数据服务，对外表现为单个工具调用。这样 Agent 不需要知道并行细节，但系统仍能获得并行性能收益。

```python
# 示例：get_equipment_health 内部实现
async def get_equipment_health(equipment_id, sensor_types, depth):
    tasks = [
        fetch_sensor_trends(equipment_id, sensor_types),
        fetch_fault_patterns(equipment_id),
        fetch_equipment_subgraph(equipment_id, depth),
    ]
    sensor_trends, fault_patterns, subgraph = await asyncio.gather(*tasks)
    return {
        "sensor_trends": sensor_trends,
        "fault_patterns": fault_patterns,
        "subgraph": subgraph,
    }
```

## 4. Skill 层设计

### 4.1 合并后的 Skills

| Skill | 触发关键词 | 调用工具 | 说明 |
|---|---|---|---|
| `equipment_status` | 状态、健康度、运行、报警、有没有异常 | `get_equipment_overview` | 设备状态与报警概览 |
| `fault_diagnosis` | 诊断、怎么回事、什么原因、根因、故障、不对劲 | `get_equipment_overview` + `get_equipment_health` | 完整故障诊断 |
| `quality_analysis` | 质量、不良率、缺陷、良率下降 | `get_equipment_overview` + `get_equipment_health` + `get_equipment_quality` | 质量根因分析 |
| `workorder` | 工单、维修单、开单、建单 | `query_workorders` / `create_workorder` / `update_workorder` | 工单查询与管理 |
| `spare_part` | 备件、库存、低库存 | `query_spare_parts` | 备件库存查询 |
| `report` | 日报、周报、全厂概览、汇总 | `generate_report` | 综合运营报告 |
| `feedback` | 反馈、确认命中、误判 | `submit_feedback` | 诊断反馈提交 |

### 4.2 删除的 Skills

- `mes_equipment_status`
- `mes_alarm_query`
- `mes_sensor_query`
- `mes_fault_diagnosis`
- `mes_spare_part_query`
- `mes_subgraph_query`
- `mes_daily_report`
- `mes_quality_analysis`
- `mes_feedback_submit`
- `workorder_query`
- `daily_report`
- `quality_analysis`（旧版）
- `equipment_diagnosis`（旧版）

### 4.4 Skill 触发判定规则

采用 **运行时语义强度 + 评测硬编码** 双轨策略：

**运行时（前端提示 / Agent 参考）**：
- 如果用户问题同时命中多个 skill，按语义强度选择：
  - 含"原因""根因""诊断""分析""怎么回事" → 优先 `fault_diagnosis`
  - 仅含"状态""健康度""报警""运行" → 优先 `equipment_status`
  - 含"质量""不良率""缺陷" → 优先 `quality_analysis`
- 无诊断强词时，默认走最轻量的 skill

**评测时（黄金标准）**：
- 以数据集中每个用例的 `expected_skill` 字段为准
- 不依赖关键词匹配，避免运行时误判影响评测结果
- `SkillTriggerMetric` 检查 Agent 输出是否包含 `⚡ SKILL: <expected_skill>`

### 4.5 Skill 触发标记

每个 skill 触发时，Agent 输出开头必须包含：

```
⚡ SKILL: <skill_name>
```

例如：

```
⚡ SKILL: fault_diagnosis

## 诊断结果：A-03-001
...
```

前端消息流和评测指标都可以识别这个标记。

## 5. 数据集迁移方案

### 5.1 现有用例迁移

| 原 scenario_id | 新 expected_skill | expected_tools 变化 | 说明 |
|---|---|---|---|
| `equipment_status` | `equipment_status` | `get_equipment_overview` | 状态与报警合并 |
| `alarm_analysis` | `equipment_status` | `get_equipment_overview` | 报警查询归入状态概览 |
| `fault_diagnosis_*` | `fault_diagnosis` | `get_equipment_overview` + `get_equipment_health` | 完整诊断 |
| `multi_sensor_diagnosis` | `fault_diagnosis` | `get_equipment_overview` + `get_equipment_health`（sensor_types 传多个） | 并入诊断 skill |
| `spare_part` | `spare_part` | `query_spare_parts` | 保持不变 |
| `workorder` | `workorder` | `query_workorders` / `create_workorder` / `update_workorder` | 拆分工单操作 |
| `multi_hop_l1/l2/l3` | 废除该分类 | 内容按语义拆分到各 skill | 不再按跳数分类 |
| `ambiguous_intent_*` | 无 skill | 保持澄清/选择/不触发逻辑 | 意图网关逻辑不变 |

### 5.2 新增用例（补全缺失 skill）

- `report`：5 条日报/周报/全厂概览用例
- `quality_analysis`：5 条质量根因分析用例
- `feedback`：3 条诊断反馈用例

### 5.3 用例元数据结构

每个 Golden 的 `additional_metadata` 必须包含：

```python
{
    "case_id": "...",
    "scenario_id": "...",
    "expected_skill": "equipment_status",  # 新增
    "expected_tools": [
        {"tool": "get_equipment_overview", "params": {"equipment_id": "A-03-001"}}
    ],
    "reasoning_hops": 1,  # 影响工具数上限
    "latency_limits_ms": {...},
}
```

## 6. 评测指标适配

### 6.1 Tool Selection 指标

新规则：

1. **技能触发正确性**：实际调用的工具集合是否匹配 `expected_skill` 的 `required_tools`
2. **无冗余**：不调用预期外的工具
3. **无遗漏**：必备工具必须调用
4. **不再检查 `parallel_query`**：因为该工具已删除

评分公式：

```
Tool Selection = (正确调用的工具数) / (期望工具数 + 实际冗余工具数)
```

### 6.2 Parameter Accuracy 指标

新设计：

```
Parameter Accuracy = (完全正确的参数项数) / (期望参数项总数)
```

评分细则：

| 情况 | 计分 |
|---|---|
| 工具未调用 | 交给 Tool Selection，PA 不计入分母 |
| 工具已调用但缺少参数 | mismatch，分母 +1，该项 0 分 |
| 参数值精确匹配 | 1.0 |
| 参数值别名匹配 | 0.9 |
| 参数值类型等价（如 "85.3" vs 85.3） | 0.9 |
| 数组参数顺序无关 | 1.0 |
| 使用默认值（参数缺失但工具有默认值） | 不扣分，该项 1.0 |
| 未知参数（不在工具 schema 中） | 每个 -0.1，最多扣 0.3 |
| 多余参数（有 schema 但值等于默认值） | 不扣分 |

别名表示例：

```python
ALIAS_TABLE = {
    "temperature": ["temperature", "temp", "温度", "thermal"],
    "pressure": ["pressure", "press", "压力"],
    "vibration": ["vibration", "vib", "振动"],
    # ...
}
```

数组参数处理：

```python
def arrays_equal(a, b):
    return set(a) == set(b)
```

### 6.3 Skill Trigger 指标（新增）

新增一个专门评估技能触发正确性的指标：

```python
SkillTriggerMetric:
    - 检查 Agent 输出是否包含 ⚡ SKILL: <expected_skill>
    - 检查实际调用工具是否覆盖 expected_skill.required_tools
    - 得分 0-1
```

## 7. 实施步骤（分阶段灰度）

### Phase 1: MCP Server 新增工具（保留旧工具兼容层）

1. 在 `mcp_server` 中新增 9 个新工具：`get_equipment_overview`, `get_equipment_health`, `get_equipment_quality`, `update_workorder`
2. 新工具内部使用并行查询底层服务
3. **保留旧工具作为兼容层**：`query_equipment_status`, `query_alarm_history`, `query_sensor_trend`, `query_fault_patterns`, `get_equipment_subgraph`, `analyze_quality`, `update_workorder_status` 继续可用，但标记为 deprecated
4. 更新 `mcp_context.py` 中的 `MCP_TOOLS` 定义

### Phase 2: Skill 文件重构

1. 重写 7 个 skill 文件（`equipment_status.md`, `fault_diagnosis.md`, `quality_analysis.md`, `workorder.md`, `spare_part.md`, `report.md`, `feedback.md`）
2. 删除旧的 13 个 skill 文件
3. 确保每个 skill 文件包含：
   - YAML frontmatter（name/version/description/tools/triggers/priority）
   - `⚡ SKILL: <name>` 标记说明
   - 硬规则（来自 AGENTS.md）
   - 完整的工具调用示例
   - Skill 触发时优先使用新工具名，避免调用 deprecated 工具

### Phase 3: 数据集重构（统一为单一版本）

1. 删除 `dataset_v2.py` 和 `dataset_v3.py`，只保留一个统一的 `dataset.py`
2. 所有用例添加 `expected_skill` 字段
3. 将 V2/V3 用例按新 skill 映射整合到 `dataset.py`
4. 废除 `multi_hop_l1/l2/l3` 分类，内容按语义拆分到各 skill
5. 新增 report/quality/feedback 用例，确保 7 个 skill 每个至少 3 条用例
6. 评测入口统一读取 `dataset.py`，不再区分 V2/V3/V4

### Phase 4: 评测指标更新

1. 更新 `parameter_accuracy_metric.py`（按 D 方案）
2. 更新 `tool_selection_metric.py`（不再检查 `parallel_query`，按 skill expected_tools 匹配）
3. 新增 `skill_trigger_metric.py`（检查 `⚡ SKILL: <name>` 标记和工具覆盖）
4. 更新 `mcp_context.py` 中的 `SKILL_REGISTRY`（7 个 skill，无重叠触发词）

### Phase 5: 前端适配

1. 解析 Agent 输出中的 `⚡ SKILL: <name>` 标记
2. 在消息流中高亮显示技能触发事件
3. 可选：显示技能对应的工具调用卡片

### Phase 6: 下线旧工具（验证稳定后）

1. 当新工具 + 新 skill + 新数据集跑通至少 1 周后
2. 在 `mcp_server` 中移除 deprecated 旧工具
3. 更新 `mcp_context.py` 删除旧工具定义
4. 通知所有依赖方

## 8. 风险与回退方案

| 风险 | 影响 | 缓解措施 |
|---|---|---|
| MCP 工具改名导致 hermes-agent 无法调用 | 高 | Phase 1 保留旧工具兼容层；Phase 2 同步更新 hermes-integration 的 skill 文件；Phase 6 稳定后再下线旧工具 |
| 数据集迁移后历史评测不可比 | 中 | 统一为 `dataset.py` 单一版本；迁移前通过 git tag 或备份保留旧版本，需要时仍可回溯 |
| 粗粒度工具返回数据量过大 | 中 | 内部按需查询，不返回未请求字段；必要时加 `fields` 参数 |
| Agent 仍习惯调用旧工具名 | 中 | 在 skill 文件和 system prompt 中强制使用新工具名 |

## 9. 成功标准

1. MCP 工具数量从 13 降到 9（最终目标是 8，Phase 6 下线旧工具后达成）
2. Skill 数量从 13 降到 7
3. 数据集覆盖全部 7 个 skill，每个 skill 至少 3 条用例
4. `expected_tools` 与 skill `required_tools` 100% 一致
5. 前端能稳定显示 `⚡ SKILL: <name>` 标记
6. Tool Selection 和 Parameter Accuracy 指标在新的数据集上跑通

## 10. 附录：工具与 Skill 映射表

| Skill | 调用工具 | 是否内部并行 |
|---|---|---|
| `equipment_status` | `get_equipment_overview` | ✅ |
| `fault_diagnosis` | `get_equipment_overview` + `get_equipment_health` | ✅ |
| `quality_analysis` | `get_equipment_overview` + `get_equipment_health` + `get_equipment_quality` | ✅ |
| `workorder` | `query_workorders` / `create_workorder` / `update_workorder` | ❌ |
| `spare_part` | `query_spare_parts` | ❌ |
| `report` | `generate_report` | ✅ |
| `feedback` | `submit_feedback` | ❌ |
