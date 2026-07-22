---
name: workorder
version: "2.0"
description: 工单查询与管理
tools:
  - query_workorders
  - create_workorder
  - update_workorder
triggers:
  - 工单
  - 维修单
  - 巡检
  - 开单
  - 建单
  - 更新工单
priority: high
---

# workorder

> ⚡ **SKILL: workorder** — 触发此技能时，输出开头必须包含 `⚡ SKILL: workorder`

## 何时使用

用户要求查询工单、创建维修/巡检/保养工单、更新工单状态时使用。

## 🔒 硬规则

1. **查询工单**：调用 `query_workorders`。`equipment_id`、`status`、`start_time`、`end_time` 全部可选；未指定时直接返回全部工单，禁止以缺少设备ID为由反问。回答"有哪些高优先级工单""工单 WO-001 的详情是什么"等查询类问题时，必须先调用 `query_workorders()` 获取结果，再从中筛选/定位目标工单
2. **创建工单**：调用 `create_workorder(equipment_id, work_type, description, priority, assigned_to?)`
   - `work_type` 必须是：maintenance / inspection / repair / calibration / upgrade
   - 创建前若缺少 `equipment_id` 或 `description` 必须先反问
3. **更新工单**：调用 `update_workorder(workorder_id, status, notes?)`
   - `status` 必须是：planned / in_progress / completed / delayed / cancelled
4. **写操作与查询有依赖关系**，禁止无意义并行；创建/更新后如需刷新列表再调 `query_workorders`
5. **工单统计结论必须从 summary 字段取**：`query_workorders` 返回的 `priority_status_summary`（各优先级下 completed/delayed 数量）、`description_summary`（按描述分类数量）等 summary 字段已聚合全部工单。回答"多少/大部分/多数/很少"等量化结论时，必须直接引用 summary 中的计数，禁止从单条或少数明细样例推断整体比例

## 工具

- `query_workorders(equipment_id?, status?, start_time?, end_time?, limit=50)`
- `create_workorder(equipment_id, work_type, description, priority="medium", assigned_to?)`
- `update_workorder(workorder_id, status, notes?)`

## 输出格式

```
⚡ SKILL: workorder

## 工单管理
### 查询结果
{workorders 列表或摘要}

### 操作结果（如创建/更新）
- 工单ID：{workorder_id}
- 状态：{status}
- 备注：{notes}
```

## 示例问题

- "A-03-001 有哪些工单" → `query_workorders(equipment_id="A-03-001")`
- "有哪些高优先级的工单？" → `query_workorders()`，然后从 `priority_status_summary` 取高优先级计数
- "工单 WO-001 的详情是什么？" → `query_workorders()`，然后从返回列表中定位 `WO-001`
- "给 A-03-001 建个维修工单，振动异常" → `create_workorder(equipment_id="A-03-001", work_type="repair", description="振动异常")`
- "把 WO-123 标记为已完成" → `update_workorder(workorder_id="WO-123", status="completed", notes="维修完成")`
