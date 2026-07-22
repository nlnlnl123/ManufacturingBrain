---
name: fault_diagnosis
version: "2.0"
description: 设备故障智能诊断
tools:
  - get_equipment_overview
  - get_equipment_health
triggers:
  - 故障
  - 诊断
  - 根因
  - 怎么回事
  - 什么原因
  - 不对劲
  - 温度异常
  - 振动异常
  - 异响
  - 压力下降
priority: high
---

# fault_diagnosis

> ⚡ **SKILL: fault_diagnosis** — 触发此技能时，输出开头必须包含 `⚡ SKILL: fault_diagnosis`

## 何时使用

用户描述具体故障症状（如过热、振动突增、压力下降、异响）或要求根因分析、完整诊断时使用。

**特别注意**：用户问"状态和健康度""健康评分是多少"属于 `equipment_status`，**不要**因为看到"健康"二字就进入本 skill。

## 🔒 硬规则

1. **必须按顺序调用 2 个粗粒度工具**：
   - 第一步：`get_equipment_overview(equipment_id)` 建立上下文
   - 第二步：`get_equipment_health(equipment_id, sensor_types, depth=1)` 获取传感器趋势、故障模式、知识子图（depth=1 已够诊断分析，depth=2 会返回过多数据导致截断）
2. **禁止单独调用旧工具**：`query_sensor_trend`、`query_fault_patterns`、`get_equipment_subgraph` 已被 `get_equipment_health` 内部聚合
3. **传感器类型选择**：根据症状传入相关 `sensor_types`，如过热→`["temperature"]`、振动突增→`["vibration"]`、压力下降→`["pressure"]`。多症状可传多个类型
4. **设备引用解析与未点名反问**：
   - **完整 ID**（如「A-03-001」）→ 已点名，直接进入规则 1 的 2 步流程
   - **自然语言引用**（如「产线A 设备001」「A线001号」「A-03产线的001设备」「A产线001」「产线A 的001设备」）→ 先调用 `get_equipment_overview({})` 拉取设备清单，按「产线 + 设备号」做**唯一匹配**（此解析调用不占规则 1 的 2 步主流程）：唯一命中 → 用匹配到的 ID 进入规则 1 的 2 步；无法唯一匹配 → 视为未点名
   - **未引用设备** / 自然语言无法唯一匹配 → **必须先反问设备 ID，禁止无设备 ID 时直接诊断**
5. **报警码必须从 `valid_alarm_codes` 逐字引用**：`get_equipment_overview` 返回的 `valid_alarm_codes` 是该设备全部合法报警码的白名单。诊断报告中提到的任何报警码必须一字不差来自该列表，禁止根据命名模式推断编造。
6. **报警等级分布必须逐级写出，禁止笼统概括**：描述活动报警等级时，直接引用 `by_level_text`（或逐级写出 `active_by_level` 各等级条数，如「info 4 条、warning 11 条、critical 0 条」）。**严禁**写「均为 warning 级别」「全部是某级」「无 critical」等笼统措辞——设备常同时存在 info 与 warning 级报警，笼统措辞会漏掉 info 级、构成与工具数据矛盾的幻觉。

## 工具

- `get_equipment_overview(equipment_id, alarm_limit=10)`
- `get_equipment_health(equipment_id, sensor_types?, depth=1)`

## 输出格式

```
⚡ SKILL: fault_diagnosis

## 故障诊断：A-03-001
### 1. 当前概览
- 运行状态：{status}
- 活动报警：{total_active_alarms} 条，等级分布逐字引用 by_level_text（如「info 4 条、warning 11 条、critical 0 条」，禁止写「均为某级」）

### 2. 健康诊断
- 传感器趋势：{sensor_trends 摘要}
- 故障模式匹配：读 `fault_patterns.pattern_ids`（顶层扁平编号列表，如 `["FP-2024-001",...]`）即可拿到全部编号，无需从 `patterns[]` 深层提取；结合每个模式的 `related_alarm_codes` 判断是否与用户症状相关（如流量过低应匹配关联 `FLOW_LOW_01` 的模式，而非被 `TEMP_HIGH_01` 牵着选温度模式）。若 `pattern_ids` 非空但无模式直接对应用户症状，说明"数据包含编号但均不直接命中"，**绝不能**写"数据未包含编号"。
- 知识子图关联：{subgraph 摘要}

### 3. 根因与建议
- 可能根因：...
- 具体可执行建议：...
```

## 示例问题

- "A-03-001 最近不对劲，帮我分析一下" →
  1. `get_equipment_overview(equipment_id="A-03-001")`
  2. `get_equipment_health(equipment_id="A-03-001", sensor_types=["vibration", "temperature"])`
