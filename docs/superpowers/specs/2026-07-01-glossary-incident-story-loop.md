# 术语表：故障事件故事闭环

## Incident（异常事件）

一组具有业务关联的跨系统数据集合，通常由同一个 `correlation_id` 标识。一个异常事件包含：异常征兆、报警记录、工单、维修记录、知识图谱诊断结果。

示例："设备 001 在 2026-07-01 09:15 开始的温度过高事件"。

## MaintenanceRecord（维修记录节点）

知识图谱中的新增节点类型，对应一次实际维修活动。属性包括 `record_id`、`maintenance_type`、`started_at`、`completed_at`、`technician_id`、`parts_used` 等。

## 图谱故事链路

知识图谱中描述完整故障处理流程的节点关系链：

```
Equipment --HAS_ALARM--> AlarmCode --MATCHES_PATTERN--> FaultPattern
WorkOrder --TRIGGERED_BY--> AlarmCode
WorkOrder --ADDRESSES--> FaultPattern
MaintenanceRecord --RECORDED_FOR--> WorkOrder
MaintenanceRecord --RESOLVED_BY--> FaultPattern
MaintenanceRecord --USES_PART--> SparePart
```

## incidents 表

持久化异常事件的数据库表。采用懒创建策略：首次查询时如果记录不存在，则实时聚合 alarms/workorders/maintenance 生成事件并写入该表。主键 `incident_id` 由数据库自增或 UUID 生成。

## Lazy Creation（懒创建）

incidents 表的生成策略。不在数据写入时或定时任务中生成事件记录，而是在 API 首次查询对应事件时实时聚合并持久化。后续查询直接读取已持久化的记录。

## Story Timeline（故事时间线）

按时间顺序展示一个异常事件从发生到关闭全过程的可视化组件。典型节点包括：

- 异常开始
- 触发报警
- 生成工单
- 知识图谱诊断
- 维修完成

## correlation_id（关联 ID）

由 `mock_gen/scenarios.py` 生成的唯一标识符，用于把一次场景注入产生的传感器异常、报警、工单、维修记录关联起来。是实现事件聚合的最准确依据。

## 启发式聚合

当 `correlation_id` 缺失时，按"同设备 + 同报警代码 + 30 分钟滑动窗口"把多个离散报警聚合为一个异常事件的降级策略。

## 事件状态

异常事件的生命周期状态：

- **open**：只有报警/异常，没有有效工单；或所有工单都被取消。
- **in_progress**：已生成有效工单，但维修尚未完成。
- **resolved**：已有维修记录标记完成。

## 事件中心（Incidents Page）

新增的前端页面，提供：

- 异常事件列表（支持按设备、状态筛选）
- 选中事件的故事时间线
- 跳转到设备详情、工单、知识图谱的入口

## 混合呈现方案

把事件相关入口分布在三处的交互设计：

1. 设备状态页：显示事件摘要徽章
2. 事件中心：展示完整故事时间线
3. 知识图谱页：节点详情显示相关事件并支持跳转
