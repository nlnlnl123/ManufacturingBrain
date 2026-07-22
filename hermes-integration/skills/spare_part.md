---
name: spare_part
version: "2.0"
description: 备件库存查询
tools:
  - query_spare_parts
triggers:
  - 备件
  - 库存
  - 低库存
priority: medium
---

# spare_part

> ⚡ **SKILL: spare_part** — 触发此技能时，输出开头必须包含 `⚡ SKILL: spare_part`

## 何时使用

用户询问备件库存、低库存预警、某个备件/设备关联备件时使用。

## 🔒 硬规则

1. **必须且只能调用 `query_spare_parts` 1 个工具**
2. **严格区分 `part_id` 与 `equipment_id`**：
   - 备件ID（如 BRG-001、SP-001）必须传 `part_id`
   - 设备ID（如 A-03-001）必须传 `equipment_id`
   - 禁止把备件ID传成 `equipment_id`
3. 低库存预警传 `low_stock_only=True`

## 工具

- `query_spare_parts(part_id?, equipment_id?, low_stock_only=False, limit=50)`

## 输出格式

```
⚡ SKILL: spare_part

## 备件库存
- 查询条件：{part_id/equipment_id/low_stock_only}
- 库存结果：{parts 摘要}
```

## 示例问题

- "BRG-001 库存多少" → `query_spare_parts(part_id="BRG-001")`
- "A-03-001 有哪些关联备件" → `query_spare_parts(equipment_id="A-03-001")`
- "哪些备件低库存" → `query_spare_parts(low_stock_only=True)`
