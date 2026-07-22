---
name: equipment_status
version: "2.0"
description: 设备状态与报警概览
tools:
  - get_equipment_overview
triggers:
  - 状态
  - 健康度
  - 运行
  - 报警
  - 有没有异常
  - 设备状态
  - 产线设备
  - 状态怎么样
  - 哪些设备
priority: high
---

# equipment_status

> ⚡ **SKILL: equipment_status** — 触发此技能时，输出开头必须包含 `⚡ SKILL: equipment_status`

## 何时使用

用户询问某台设备的状态、健康度、运行情况、报警信息或产线设备列表时使用。

## 🔒 硬规则

1. **必须且只能调用 `get_equipment_overview` 1 个工具**
   - 该工具内部已并行聚合 `query_equipment_status` + `query_alarm_history`
   - **禁止**单独调用 `query_equipment_status` 或 `query_alarm_history`
2. **设备引用解析**：先从用户消息中解析出 `equipment_id`，再决定分支：
   - **完整 ID**（如「A-03-001」）→ 已点名
   - **自然语言引用**（如「产线A 设备001」「A线001号」「A-03产线的001设备」「A产线001设备」「A 产线 001」）→ 调用 `get_equipment_overview({})` 取设备清单，按「产线 + 设备号」做**唯一匹配**（例：「产线A 设备001」= 产线 A 下设备号 001 = `A-03-001`）。唯一命中 → 已点名（用匹配到的 ID）；无法唯一匹配 → 视为未点名
   - **未引用任何设备**（「那台设备状态怎么样？」）→ 未点名
   - **明确全局**（「所有设备状态」）→ 全局
   - **已点名** → `get_equipment_overview(equipment_id="<ID>")`
   - **未点名** → **必须先反问设备 ID，立即停止，禁止调任何工具**
   - **全局** → `get_equipment_overview({})`
3. **"健康度"≠"健康诊断"**：
   - 用户问"状态和健康度""健康评分是多少" → `get_equipment_overview` 已返回 `health_score`，**只调这 1 个工具**
   - 只有用户问"为什么异常/什么原因/故障模式/根因分析" → 才进入 `fault_diagnosis`，调用 `get_equipment_health`
4. **否定句不触发**："正常""没有问题""好的" → 直接确认回复，不调工具
5. **设备信息逐字引用**：name/location/line_code 必须与工具返回值完全一致，禁止编造
6. **报警码必须从 `valid_alarm_codes` 逐字引用**：`get_equipment_overview` 返回的 `valid_alarm_codes` 是该设备全部合法报警码的白名单。提到的任何报警码必须一字不差来自该列表，禁止根据命名模式（如 PRES_LOW_01 → PRES_LOW_02）推断编造。

## 工具

- `get_equipment_overview(equipment_id?, alarm_limit=10)`

## 参数说明

- `equipment_id`: `str | null` — 设备ID，如 `"A-03-001"`。为空则返回列表。
- `alarm_limit`: `int` — 返回最近告警条数，默认 10。

## 输出格式

```
⚡ SKILL: equipment_status

## 设备状态：A-03-001
- 运行状态：{status}
- 健康度：{health_score}
- 活动报警数：{active_alarms}
- 最近报警：{alarm_history 摘要}
```

## 示例问题

- "A-03-001 当前状态" → `get_equipment_overview(equipment_id="A-03-001")`
- "A-03-001 的运行状态和健康度" → `get_equipment_overview(equipment_id="A-03-001")`（health_score 在 overview 中）
- "A-03 产线有哪些设备" → `get_equipment_overview({})` 后按产线过滤
- "显示所有故障设备" → `get_equipment_overview({})` 后按 status 过滤
