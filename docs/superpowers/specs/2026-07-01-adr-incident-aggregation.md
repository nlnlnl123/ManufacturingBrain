> ⚠️ **已弃用：Kafka 链路已移除（2026-07-21）**：本文档描述的 Kafka 消息队列已从项目中移除，数据采集现由 `mock_gen.producer` 直写 TimescaleDB（参见 `docker-compose.dev.yml` 的 `data-producer` 服务）。

# ADR: 故障事件聚合与故事闭环

## 背景

设备状态页显示 24 小时报警 561 次，5 台设备全部故障。用户无法从离散报警中理解因果关系，希望故障、工单、维修记录、知识图谱能联动，形成完整的故事闭环。

## 决策

### 1. 范围：聚合降噪 + 故事闭环两者都要

**选项：**
- A. 只做报警聚合，不讲故事
- B. 只讲故事，不减少报警数量
- C. 两者都要

**选择：C**

**理由：** 单纯聚合只能解决"页面刷屏"问题，不能解决"看不懂逻辑"问题；单纯讲故事但报警数量不变，会让故事线被噪音淹没。两者结合才能同时解决两个痛点。

### 2. 故事中心：以异常事件为中心

**选项：**
- A. 以设备为中心
- B. 以异常事件为中心
- C. 以工单为中心

**选择：B**

**理由：** 异常事件天然包含"征兆 → 报警 → 工单 → 维修 → 诊断"的完整因果链，最能体现故事闭环。设备视角更适合作为入口，工单视角更适合管理报表。

### 3. 呈现方式：混合方案

**选项：**
- A. 新增独立事件中心页面
- B. 全部集成到设备状态页
- C. 混合方案（设备页入口 + 事件中心详情 + 知识图谱双向跳转）

**选择：C**

**理由：** 设备页是用户当前最自然的入口；事件中心提供不受设备限制的总览；知识图谱双向跳转让诊断和事件互相连通。单独任何一种方案都会割裂使用路径。

### 4. 聚合规则：correlation_id + 启发式回退

**选项：**
- A. 只依赖 correlation_id
- B. 只用"同设备 + 同报警代码 + 时间窗口"启发式聚合
- C. 优先 correlation_id，缺失时启发式回退

**选择：C**

**理由：** 当前 mock 数据已经生成 correlation_id，按它聚合最真实、最能对齐工单和维修。但数据库 schema 目前没有 correlation_id 字段，写入逻辑也没有持久化它；未来接入真实 SCADA/MES/ERP 时也可能没有 correlation_id。支持回退可以让系统优雅降级。

**后果：** 必须修改数据库 schema 和 `mock_gen/generator.py` 写入逻辑，给 `scada_alarms`、`mes_workorders`、`maintenance_records` 增加 `correlation_id` 字段和索引。

### 5. 事件状态机：按生命周期事件推导

**选项：**
- A. 最新记录决定状态
- B. 严格按完成标记
- C. 按生命周期事件推导

**选择：C**

**理由：** 需要考虑 cancelled 工单、多个工单/维修、维修开始但未完成等边界。按生命周期事件推导最符合业务语义：completed maintenance = resolved；有效 workorder 无完成维修 = in_progress；否则 open。cancelled 工单视为未解决。

### 6. 异常开始时间：incidents 视图预计算

**选项：**
- A. 查询 sensor readings 表
- B. 从报警时间推导
- C. 取该 correlation_id 下所有相关记录的最早时间

**选择：C**

**理由：** readings 表数据量最大，按 correlation_id 查询需要额外索引且成本高；从报警时间减固定偏移不精确。取 alarms/workorders/maintenance 中最早的 timestamp 既足够表达"异常开始"，又避免依赖大表。

### 7. 查询策略：实时聚合 + Redis 缓存

**选项：**
- A. 实时聚合
- B. 物化视图 / incidents 表
- C. 实时聚合 + Redis 缓存

**选择：C**

**理由：** 事件数据变化不频繁（按场景生成），5 分钟缓存延迟可接受；系统已有 Redis 服务。物化视图查询最快，但首版实现成本高；纯实时聚合在高并发时可能性能不足。C 是平衡实现成本和性能的选择。

### 8. 事件 ID 与 incidents 表

**选项：**
- A. 从 correlation_id 派生
- B. 按设备+最早报警时间哈希
- C. incidents 表自增/UUID

**选择：C**

**理由：** 自增/UUID ID 最灵活，不依赖 correlation_id 格式，也便于未来扩展。incidents 表持久化后还可以支持更复杂的查询和状态管理。

### 9. incidents 表生成时机

**选项：**
- A. 数据写入时生成
- B. 后台定时任务生成
- C. 懒创建（首次查询时生成）

**选择：C**

**理由：** 不需要改造 producer 的写入逻辑，也不需要接受定时任务的延迟。首次查询时实时聚合并持久化，后续查询直接走表，兼顾实时性和实现成本。

### 10. 知识图谱增强：把工单/维修织入图谱

**选项：**
- A. 不改图谱，只通过事件中心讲故事
- B. 把 WorkOrder/MaintenanceRecord 作为节点织入图谱

**选择：B**

**理由：** 事件中心能解决"看故事"的问题，但图谱本身仍然是诊断专用。把工单和维修节点织入图谱后，图谱也能讲述"设备 → 报警 → 故障模式 → 工单 → 维修"的完整因果链，并且知识图谱页可以展示更丰富的节点关联。这是更彻底的数据联动方案。

**新增节点与关系：**
- 节点：`MaintenanceRecord`
- 关系：`WorkOrder --TRIGGERED_BY--> AlarmCode`、`WorkOrder --ADDRESSES--> FaultPattern`、`MaintenanceRecord --RECORDED_FOR--> WorkOrder`、`MaintenanceRecord --RESOLVED_BY--> FaultPattern`、`MaintenanceRecord --USES_PART--> SparePart`

**后果：** 需要修改 `mfgbrain/schema.py`、`models.py`、`repository.py`、`importer.py`、`api.py`，工作量显著增加，但图谱价值和数据一致性更高。

## 风险

1. **数据迁移风险**：生产环境历史数据没有 correlation_id，需要回填，可能不准确。
2. **性能风险**：如果事件数量激增，实时聚合 + 缓存可能不够，需要升级为物化视图。
3. **状态一致性风险**：Redis 缓存 5 分钟，期间写入新数据不会立即反映。
4. **图谱改造风险**：Neo4j 图模型扩展后，现有诊断查询可能受到影响，需要回归测试。

## 状态

已批准，进入实施阶段。
