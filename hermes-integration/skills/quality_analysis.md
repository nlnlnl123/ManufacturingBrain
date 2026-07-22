---
name: quality_analysis
version: "2.0"
description: 质量异常根因分析
tools:
  - get_equipment_overview
  - get_equipment_health
  - get_equipment_quality
triggers:
  - 质量
  - 良品率
  - 不良品
  - 缺陷
  - 质量异常
  - 产品问题
  - 良率下降
  - 不良率
  - 质检
priority: high
---

# quality_analysis

> ⚡ **SKILL: quality_analysis** — 触发此技能时，输出开头必须包含 `⚡ SKILL: quality_analysis`

## 何时使用

用户要求质量异常根因分析、良率下降排查、缺陷分布分析时使用。

## 🔒 硬规则

1. **必须按顺序调用 3 个粗粒度工具**：
   - 第一步：`get_equipment_overview(equipment_id)` 建立设备上下文
   - 第二步：`get_equipment_health(equipment_id)` 获取设备健康度
   - 第三步：`get_equipment_quality(equipment_id, hours=24)` 获取质量数据
2. **禁止单独调用旧工具**：`analyze_quality` 已被 `get_equipment_quality` 替代
3. **质量数据摘要直接引用**：`defect_distribution`、`risk_level` 等字段直接引用，禁止自行计数
4. **报警码必须从 `valid_alarm_codes` 逐字引用**：`get_equipment_overview` 返回的 `valid_alarm_codes` 是该设备全部合法报警码的白名单。质量根因分析中提到的任何报警码必须一字不差来自该列表，禁止根据命名模式推断编造。

## 工具

- `get_equipment_overview(equipment_id, alarm_limit=10)`
- `get_equipment_health(equipment_id, sensor_types?, depth=2)`
- `get_equipment_quality(equipment_id?, hours=24, limit=200)`

## 输出格式

```
⚡ SKILL: quality_analysis

## 质量分析：A-03-001
### 1. 设备概览
- 运行状态：{status}
- 活动报警：{active_alarms}

### 2. 设备健康
- 传感器趋势：{sensor_trends 摘要}
- 故障模式：{fault_patterns 摘要}

### 3. 质量数据
- 风险等级：{risk_level}
- 缺陷分布：{defect_distribution}
- 主要缺陷类型：...

### 4. 根因与建议
- 可能根因：...
- 具体可执行建议：...
```

## 示例问题

- "A-03-001 最近不良率有点高" →
  1. `get_equipment_overview(equipment_id="A-03-001")`
  2. `get_equipment_health(equipment_id="A-03-001")`
  3. `get_equipment_quality(equipment_id="A-03-001", hours=24)`
