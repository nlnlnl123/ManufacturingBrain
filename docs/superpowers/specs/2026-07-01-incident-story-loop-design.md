> ⚠️ **已弃用：Kafka 链路已移除（2026-07-21）**：本文档描述的 Kafka 消息队列已从项目中移除，数据采集现由 `mock_gen.producer` 直写 TimescaleDB（参见 `docker-compose.dev.yml` 的 `data-producer` 服务）。

# 故障事件故事闭环设计

## 1. 背景与问题

当前设备状态页显示 24 小时报警 561 次、5 台设备全部故障，但用户无法从海量离散报警中理解：
- 这些报警之间是什么关系？
- 哪个报警导致了工单？
- 维修记录和知识图谱诊断有没有联动？

结果：数据很多，却讲不出一个完整的故事。

## 2. 设计目标

1. **降噪**：把大量同类/连续报警聚合成少量可管理的"异常事件"。
2. **闭环**：每个事件都能展示从征兆 → 报警 → 工单 → 维修 → 知识图谱诊断的完整时间线。
3. **连通**：设备页、新增事件中心、知识图谱页三个入口互相跳转，信息不孤立。

## 3. 关键决策

通过设计讨论确认以下方向：

| 维度 | 选择 | 说明 |
|------|------|------|
| 范围 | C. 两者都要 | 先聚合降噪，再基于聚合后的事件生成故事线 |
| 中心 | B. 以异常事件为中心 | 每个聚合后的异常是一条独立故事，最能体现因果闭环 |
| 呈现 | C. 混合方案 | 设备页显示事件卡片 + 新增事件中心总览 + 知识图谱双向跳转 |
| 聚合规则 | C. correlation_id + 启发式回退 | 修复 correlation_id 落库问题，真实数据缺失时退化到"同设备+同报警代码+时间窗口"聚合 |
| 状态机 | C. 按生命周期事件推导 | 有 completed maintenance → resolved；有有效 workorder 且无完成维修 → in_progress；否则 open |
| 异常开始 | C. incidents 视图预计算 | 取该 correlation_id 下所有相关记录的最早时间作为"异常开始"，不依赖 readings 表 |
| 实时策略 | C. 实时聚合 + Redis 缓存 | 首次查询实时聚合，结果缓存 5 分钟，兼顾实时性和性能 |

## 4. 数据聚合规则

### 4.1 事件定义

一个"异常事件"（Incident）是一组具有相同 `correlation_id` 的跨系统数据：

- 传感器异常读数（readings）
- 报警记录（alarms）
- 工单（workorder）
- 维修记录（maintenance）

当 `correlation_id` 缺失时，降级为启发式聚合：同设备 + 同报警代码 + 30 分钟滑动窗口内的报警聚合为一个事件。

### 4.2 事件状态

按生命周期事件推导：

- `resolved`：存在状态为 `completed` 的 maintenance 记录，或存在 `completed_at` 时间戳。
- `in_progress`：存在状态非 `cancelled` 的 workorder，但无 completed maintenance。
- `open`：只有报警/异常，没有有效 workorder；或所有 workorder 都被取消。

边界处理：
- cancelled 工单视为未解决，状态回退到 open。
- 一个事件多个工单/维修时，以最新有效记录为准。

### 4.3 事件属性

```json
{
  "incident_id": "INC-20260701-001",
  "correlation_id": "corr-uuid",
  "equipment_id": "A-01-001",
  "equipment_name": "产线A 设备001",
  "title": "设备过热事件",
  "scenario": "overheat",
  "status": "resolved",
  "started_at": "2026-07-01T09:15:00Z",
  "resolved_at": "2026-07-01T10:40:00Z",
  "alarm_count": 12,
  "workorder_id": "WO-20260701-001",
  "maintenance_id": "MR-20260701-001",
  "diagnosis": {
    "pattern_id": "FP-2024-001",
    "pattern_name": "主轴高温导致精度下降",
    "confidence": 0.78
  }
}
```

### 4.4 incidents 表设计

**表名**：`incidents`

| 字段 | 类型 | 说明 |
|------|------|------|
| `incident_id` | VARCHAR(50) PRIMARY KEY | 自增/UUID 生成的事件唯一标识 |
| `correlation_id` | VARCHAR(50) | 关联 ID，可为空 |
| `equipment_id` | VARCHAR(50) NOT NULL | 设备 ID |
| `title` | VARCHAR(200) | 事件标题，如"设备过热事件" |
| `scenario` | VARCHAR(50) | 场景类型，如 overheat |
| `status` | VARCHAR(20) NOT NULL | open / in_progress / resolved |
| `started_at` | TIMESTAMPTZ | 事件开始时间 |
| `resolved_at` | TIMESTAMPTZ | 事件解决时间，可为空 |
| `alarm_count` | INT | 聚合的报警次数 |
| `workorder_id` | VARCHAR(50) | 主工单 ID，可为空 |
| `maintenance_id` | VARCHAR(50) | 主维修记录 ID，可为空 |
| `pattern_id` | VARCHAR(50) | 知识图谱诊断出的故障模式 ID，可为空 |
| `created_at` | TIMESTAMPTZ DEFAULT NOW() | 记录创建时间 |
| `updated_at` | TIMESTAMPTZ DEFAULT NOW() | 记录更新时间 |

**索引：**
- `idx_incidents_equipment_status` ON (`equipment_id`, `status`, `started_at DESC`)
- `idx_incidents_correlation` ON (`correlation_id`)
- `idx_incidents_started_at` ON (`started_at DESC`)

**生成策略（懒创建）：**
1. API 收到查询请求时，先检查 `incidents` 表是否已有匹配记录。
2. 如果不存在，实时聚合 `alarms/workorders/maintenance`，按 4.1/4.2 规则生成事件，写入 `incidents` 表。
3. 返回结果，后续查询直接走 `incidents` 表。

## 5. 系统架构

```
┌─────────────────┐     ┌─────────────────┐     ┌─────────────────┐
│   设备状态页     │────▶│   事件中心      │◀────│   知识图谱页    │
│  (事件卡片入口)  │     │  (故事时间线)   │     │  (节点关联事件) │
└─────────────────┘     └─────────────────┘     └─────────────────┘
           │                       │                       │
           └───────────────────────┼───────────────────────┘
                                   ▼
                    ┌─────────────────────────┐
                    │   backend API           │
                    │   /api/v1/incidents     │
                    └─────────────────────────┘
                                   │
           ┌───────────────────────┼───────────────────────┐
           ▼                       ▼                       ▼
    ┌─────────────┐        ┌─────────────┐        ┌─────────────┐
    │  TimescaleDB │        │    Neo4j    │        │    Kafka    │
    │  alarms/wo  │        │  knowledge  │        │  realtime   │
    └─────────────┘        └─────────────┘        └─────────────┘
```

## 6. API 设计

### 6.1 事件列表

```http
GET /api/v1/incidents?equipment_id=A-01-001&status=open&limit=20
```

响应：

```json
{
  "items": [
    {
      "incident_id": "INC-20260701-001",
      "equipment_id": "A-01-001",
      "equipment_name": "产线A 设备001",
      "title": "设备过热事件",
      "status": "resolved",
      "started_at": "2026-07-01T09:15:00Z",
      "duration_minutes": 85,
      "alarm_count": 12,
      "workorder_id": "WO-20260701-001"
    }
  ]
}
```

### 6.2 事件详情（故事时间线）

```http
GET /api/v1/incidents/{incident_id}/timeline
```

响应：

```json
{
  "incident_id": "INC-20260701-001",
  "correlation_id": "corr-uuid",
  "equipment_id": "A-01-001",
  "title": "设备过热事件",
  "status": "resolved",
  "events": [
    {
      "type": "anomaly_start",
      "timestamp": "2026-07-01T09:15:00Z",
      "title": "异常开始",
      "description": "温度传感器检测到持续升温",
      "data": { "sensor_type": "temperature", "max_value": 102 }
    },
    {
      "type": "alarm",
      "timestamp": "2026-07-01T09:18:00Z",
      "title": "触发报警",
      "description": "TEMP_HIGH_01 共 12 次",
      "data": { "alarm_code": "TEMP_HIGH_01", "count": 12 }
    },
    {
      "type": "workorder",
      "timestamp": "2026-07-01T09:25:00Z",
      "title": "生成工单",
      "description": "WO-20260701-001 [紧急]",
      "data": { "workorder_id": "WO-20260701-001", "type": "emergency" }
    },
    {
      "type": "diagnosis",
      "timestamp": "2026-07-01T09:30:00Z",
      "title": "知识图谱诊断",
      "description": "主轴高温导致精度下降",
      "data": { "pattern_id": "FP-2024-001", "confidence": 0.78 }
    },
    {
      "type": "maintenance",
      "timestamp": "2026-07-01T10:40:00Z",
      "title": "维修完成",
      "description": "更换主轴轴承，事件关闭",
      "data": { "maintenance_id": "MR-20260701-001", "action": "更换主轴轴承" }
    }
  ]
}
```

### 6.3 设备事件摘要

```http
GET /api/v1/equipment/{equipment_id}/incidents/summary
```

响应：

```json
{
  "equipment_id": "A-01-001",
  "open_incidents": 1,
  "resolved_today": 3,
  "latest_incident": {
    "incident_id": "INC-20260701-005",
    "title": "振动异常事件",
    "started_at": "2026-07-01T14:20:00Z"
  }
}
```

## 7. 前端页面设计

### 7.1 设备状态页改动

- 设备卡片上增加事件摘要徽章：
  - 红色：`N 个未关闭事件`
  - 灰色：`今日已解决 N 个`
- 点击徽章或设备卡片跳转事件中心，并自动过滤该设备。

### 7.2 事件中心（新页面）

布局：

```
┌────────────────────────────────────────────────────────────┐
│  事件中心                                      [筛选器]    │
├──────────────┬─────────────────────────────────────────────┤
│              │                                             │
│  事件列表     │         故事时间线                          │
│  ─────────   │         ──────────────                      │
│  事件 1      │         09:15 异常开始                       │
│  事件 2      │         09:18 触发报警                       │
│  事件 3      │         09:25 生成工单                       │
│              │         09:30 知识图谱诊断                   │
│              │         10:40 维修完成                       │
│              │                                             │
│              │  [查看关联图谱] [查看设备] [查看工单]        │
└──────────────┴─────────────────────────────────────────────┘
```

事件列表字段：设备、事件标题、状态、开始时间、报警次数、工单号。
时间线按 `timestamp` 升序排列，不同类型用不同颜色标识。

### 7.3 知识图谱页改动

- 节点详情面板增加「相关事件」区域：
  - 如果是设备节点：列出该设备最近 3 个事件
  - 如果是报警/故障模式节点：列出关联事件
- 每个事件可点击跳转事件中心详情。

## 8. 知识图谱联动

### 8.1 事件中心与现有图谱的联动

- 事件时间线中的"知识图谱诊断"节点，点击后打开知识图谱页并高亮对应故障模式节点。
- 知识图谱页中，选中设备节点后显示「该设备事件」入口，点击跳转事件中心。
- 通过 `equipment_id` 和 `pattern_id` 作为跳转参数。

### 8.2 知识图谱增强：把工单/维修织入图谱

为了让图谱本身也能讲述完整故事，在现有图模型基础上增加以下节点和关系。

**新增节点：**

| 节点标签 | 唯一键 | 说明 |
|---------|--------|------|
| `MaintenanceRecord` | `record_id` | 维修记录节点 |

**新增关系：**

| 关系类型 | 起点 | 终点 | 说明 |
|---------|------|------|------|
| `TRIGGERED_BY` | `WorkOrder` | `AlarmCode` | 工单由哪个报警触发 |
| `ADDRESSES` | `WorkOrder` | `FaultPattern` | 工单针对哪个故障模式 |
| `RESOLVED_BY` | `FaultPattern` | `MaintenanceRecord` | 故障模式通过哪次维修解决 |
| `RECORDED_FOR` | `MaintenanceRecord` | `WorkOrder` | 维修记录属于哪个工单 |
| `USES_PART` | `MaintenanceRecord` | `SparePart` | 维修使用了哪些备件 |

**增强后的故事链路示例：**

```
Equipment --HAS_ALARM--> AlarmCode
    AlarmCode --MATCHES_PATTERN--> FaultPattern
    FaultPattern --SOLVED_BY--> Solution
    FaultPattern --NEEDS_PART--> SparePart
    WorkOrder --TRIGGERED_BY--> AlarmCode
    WorkOrder --ADDRESSES--> FaultPattern
    MaintenanceRecord --RECORDED_FOR--> WorkOrder
    MaintenanceRecord --RESOLVED_BY--> FaultPattern
    MaintenanceRecord --USES_PART--> SparePart
```

**数据导入方式：**

- `mfgbrain/importer.py` 增加对 `MaintenanceRecord` 的导入映射。
- `mfgbrain/repository.py` 增加 `create_maintenance_record()` 方法，创建节点并建立关系。
- 在事件聚合时，如果发现 correlation_id 对应的 WorkOrder/MaintenanceRecord 还没进图谱，异步调用 mfgbrain 接口写入。

## 9. 实施范围

### 9.1 后端

1. `backend/api.py` 新增 incidents 路由：
   - `GET /api/v1/incidents`
   - `GET /api/v1/incidents/{id}/timeline`
   - `GET /api/v1/equipment/{id}/incidents/summary`
2. 查询逻辑：按 `correlation_id` 从 TimescaleDB 聚合 alarms、workorders、maintenance。
3. 调用 mfgbrain 诊断接口，补充知识图谱诊断结果。
4. 事件写入时同步/异步调用 mfgbrain，将 WorkOrder 和 MaintenanceRecord 写入 Neo4j。

### 9.1.5 mfgbrain 知识图谱增强

1. `mfgbrain/schema.py`：
   - 增加 `LABEL_MAINTENANCE_RECORD = "MaintenanceRecord"`。
   - 增加关系类型：`REL_TRIGGERED_BY`、`REL_ADDRESSES`、`REL_RESOLVED_BY`、`REL_RECORDED_FOR`。
   - 增加唯一键约束：`maintenance_record_id`。
2. `mfgbrain/models.py`：
   - 增加 `MaintenanceRecord` Pydantic 模型。
3. `mfgbrain/repository.py`：
   - 增加 `create_maintenance_record()` 方法，创建节点并建立 `RECORDED_FOR`、`RESOLVED_BY`、`USES_PART` 关系。
   - 修改 `create_workorder()`，支持建立 `TRIGGERED_BY` 和 `ADDRESSES` 关系。
4. `mfgbrain/importer.py`：
   - 增加 `MaintenanceRecord` 导入映射。
   - 增加批量导入维修记录的逻辑。
5. `mfgbrain/api.py`：
   - 增加内部接口 `/internal/sync-incident-to-graph`，供 backend 调用。

### 9.2 前端

1. 新增 `frontend/src/pages/IncidentsPage.tsx`。
2. 修改 `EquipmentPage.tsx`：增加事件摘要徽章。
3. 修改 `KnowledgeGraphPage.tsx`：节点详情增加相关事件入口。
4. 新增 `frontend/src/hooks/useIncidents.ts`。

### 9.3 数据层改造

1. 修改 `init-scripts/timescaledb/01-init-schema.sql`：
   - 给 `scada_alarms`、`mes_workorders`、`maintenance_records` 增加 `correlation_id VARCHAR(50)` 字段。
   - 给三个字段分别加索引：`idx_alarms_correlation`、`idx_wo_correlation`、`idx_mr_correlation`。
2. 修改 `mock_gen/generator.py`：
   - `_INSERT_ALARM`、`_INSERT_WORKORDER`、`_INSERT_MAINTENANCE` 包含 `correlation_id`。
   - 写入时从 adapter 对象中提取 `correlation_id`。
3. 数据迁移：
   - 开发环境直接 `docker compose down -v` 后重建。
   - 生产环境需要写一个迁移脚本，按时间窗口和设备/报警代码给历史数据回填 correlation_id。

### 9.4 缓存策略

- 使用 Redis 缓存 incidents 列表和时间线，key 格式：
  - `incidents:list:<equipment_id>:<status>:<page>`
  - `incidents:timeline:<incident_id>`
- TTL 300 秒（5 分钟）。
- 数据写入后不需要立即失效，因为事件状态变化不频繁，5 分钟延迟可接受。
- 首次查询未命中缓存且 incidents 表不存在记录时，执行实时聚合并写入 incidents 表，然后缓存结果。

### 9.5 incidents 表初始化

1. 修改 `init-scripts/timescaledb/01-init-schema.sql`，创建 `incidents` 表（见 4.4）。
2. 不需要一次性回填历史数据，采用懒创建策略在首次查询时生成。

## 10. 验收标准

- [ ] 设备状态页每个设备卡片显示事件摘要徽章。
- [ ] 点击徽章能跳转到事件中心并正确过滤。
- [ ] 事件中心列表展示所有事件，选择事件后展示完整故事时间线。
- [ ] 故事时间线包含：异常开始、报警、工单、知识图谱诊断、维修完成。
- [ ] 知识图谱页设备节点详情显示该设备相关事件，点击可跳转事件中心。
- [ ] 事件时间线中的诊断可跳转知识图谱并高亮对应节点。
- [ ] 561 次报警被聚合为远少于 561 个事件，页面不再刷屏。
- [ ] Neo4j 中存在 `MaintenanceRecord` 节点。
- [ ] `WorkOrder` 节点可通过 `TRIGGERED_BY` 关联到 `AlarmCode`。
- [ ] `MaintenanceRecord` 节点可通过 `RECORDED_FOR` 关联到 `WorkOrder`。
- [ ] 知识图谱页选中 WorkOrder 或 MaintenanceRecord 节点时，详情面板展示完整属性。
