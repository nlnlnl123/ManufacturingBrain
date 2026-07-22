> ⚠️ **已弃用：Kafka 链路已移除（2026-07-21）**：本文档描述的 Kafka 消息队列已从项目中移除，数据采集现由 `mock_gen.producer` 直写 TimescaleDB（参见 `docker-compose.dev.yml` 的 `data-producer` 服务）。

# Hermes + MfgBrain 制造业智能决策助手 - 详细设计方案

## 文档信息
- **版本**: v1.0
- **日期**: 2026-06-16
- **状态**: 设计评审
- **作者**: AI Assistant

---

## 目录

1. [项目概述](#1-项目概述)
2. [数据源架构](#2-数据源架构)
3. [系统设计组件](#3-系统设计组件)
4. [实现考虑](#4-实现考虑)
5. [成功标准](#5-成功标准)
6. [风险与缓解](#6-风险与缓解)

---

## 1. 项目概述

### 1.1 背景
制造业工厂面临设备故障定位慢、专家经验难沉淀、多系统数据孤岛的痛点。本方案基于 **Hermes Agent Runtime** + **MfgBrain 知识图谱引擎**，构建一套"自然语言交互 → 智能诊断 → 知识沉淀"的闭环系统。

### 1.2 目标
- 将设备故障平均定位时间从 **45-120分钟** 缩短至 **3-5分钟**
- 实现 **80%** 常见故障无需专家介入
- 构建可自我进化的工厂知识图谱

### 1.3 业务范围
- 设备故障诊断与根因分析
- 生产工单智能调度
- 质量异常追溯
- 设备预防性维护建议

---

## 2. 数据源架构

### 2.1 数据源清单

#### 2.1.1 内部数据源

| 数据源 | 类型 | 协议/接口 | 更新频率 | 数据量 | 负责人 |
|--------|------|----------|----------|--------|--------|
| **SCADA 实时数据** | 时序数据库 | OPC UA / MQTT | 1-10秒 | ~50GB/月 | 自动化部 |
| **MES 工单系统** | 关系型数据库 | REST API / SQL | 实时 | ~10GB/月 | 生产部 |
| **ERP 备件库存** | 关系型数据库 | REST API / SQL | 小时级 | ~5GB/月 | 供应链部 |
| **质量管理系统(QMS)** | 关系型数据库 | REST API | 小时级 | ~8GB/月 | 质量部 |
| **设备档案系统** | 文档+数据库 | File + API | 月度 | ~2GB/月 | 设备部 |
| **历史维修记录** | 关系型数据库 | SQL | 实时 | ~20GB(历史) | 维修部 |

#### 2.1.2 外部数据源

| 数据源 | 类型 | 用途 | 接入方式 |
|--------|------|------|----------|
| **设备厂商知识库** | API/文档 | 故障代码释义、维修手册 | REST API / 文件导入 |
| **行业标准库** | 结构化数据 | 故障模式标准分类 | 定期同步 |
| **天气数据** | API | 环境因素关联分析 | 第三方API |

### 2.2 数据流架构

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              数据源层                                         │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────────┐  │
│  │  SCADA   │  │   MES    │  │   ERP    │  │   QMS    │  │  外部知识库   │  │
│  │  OPC UA  │  │ REST API │  │ REST API │  │ REST API │  │   REST API   │  │
│  └────┬─────┘  └────┬─────┘  └────┬─────┘  └────┬─────┘  └──────┬───────┘  │
└───────┼─────────────┼─────────────┼─────────────┼───────────────┼──────────┘
        │             │             │             │               │
        └─────────────┴─────────────┴─────────────┘               │
                      │                                           │
                      ▼                                           │
        ┌─────────────────────────────────┐                       │
        │      数据采集与消息总线           │                       │
        │    ┌───────────────────────┐    │                       │
        │    │    MQTT Broker        │    │◄──────────────────────┘
        │    │    (EMQX / Mosquitto) │    │    外部数据推送
        │    └───────────────────────┘    │
        │              │                  │
        │    ┌─────────┴─────────┐        │
        │    │  Kafka / RabbitMQ │        │    数据缓冲与路由
        │    │    (消息队列)      │        │
        │    └─────────┬─────────┘        │
        └──────────────┼──────────────────┘
                       │
        ┌──────────────┼──────────────┐
        │              │              │
        ▼              ▼              ▼
┌──────────────┐ ┌──────────────┐ ┌──────────────┐
│   实时流处理   │ │   批处理ETL   │ │   文件导入   │
│  (Flink/Spark)│ │  (Airflow)   │ │  (手动/定时) │
└──────┬───────┘ └──────┬───────┘ └──────┬───────┘
       │                │                │
       └────────────────┼────────────────┘
                        │
                        ▼
        ┌───────────────────────────────┐
        │         数据存储层              │
        │  ┌─────────┐  ┌─────────────┐ │
        │  │Timescale│  │   Neo4j     │ │
        │  │  (时序)  │  │  (知识图谱)  │ │
        │  └─────────┘  └─────────────┘ │
        │  ┌─────────┐  ┌─────────────┐ │
        │  │PostgreSQL│  │   Redis     │ │
        │  │ (业务数据)│  │   (缓存)    │ │
        │  └─────────┘  └─────────────┘ │
        └───────────────────────────────┘
                        │
                        ▼
        ┌───────────────────────────────┐
        │      Hermes + MfgBrain 服务层    │
        │    ┌─────────────────────┐    │
        │    │   MCP Server        │    │
        │    │   (工具抽象层)       │    │
        │    └─────────────────────┘    │
        │    ┌─────────────────────┐    │
        │    │   MfgBrain Engine     │    │
        │    │   (图谱查询/推理)    │    │
        │    └─────────────────────┘    │
        │    ┌─────────────────────┐    │
        │    │   Hermes Agent      │    │
        │    │   (决策与生成)       │    │
        │    └─────────────────────┘    │
        └───────────────────────────────┘
```

### 2.3 数据Schema定义

#### 2.3.1 SCADA 时序数据 (TimescaleDB)

```sql
-- 设备传感器数据表
CREATE TABLE scada_sensor_data (
    time TIMESTAMPTZ NOT NULL,
    equipment_id VARCHAR(50) NOT NULL,
    sensor_type VARCHAR(30) NOT NULL,  -- temperature, vibration, pressure, current
    sensor_id VARCHAR(50) NOT NULL,
    value DOUBLE PRECISION NOT NULL,
    unit VARCHAR(10),
    quality_code INT DEFAULT 0,  -- 0=good, 1=uncertain, 2=bad
    PRIMARY KEY (time, equipment_id, sensor_id)
);

-- 转换为超表
SELECT create_hypertable('scada_sensor_data', 'time', chunk_time_interval => INTERVAL '1 day');

-- 设备报警事件表
CREATE TABLE scada_alarms (
    alarm_id SERIAL PRIMARY KEY,
    time TIMESTAMPTZ NOT NULL,
    equipment_id VARCHAR(50) NOT NULL,
    alarm_code VARCHAR(30) NOT NULL,
    alarm_level INT NOT NULL,  -- 1=info, 2=warning, 3=critical
    description TEXT,
    status VARCHAR(20) DEFAULT 'active',  -- active, acknowledged, cleared
    acknowledged_by VARCHAR(50),
    cleared_time TIMESTAMPTZ,
    duration_seconds INT
);

-- 索引
CREATE INDEX idx_alarms_equipment ON scada_alarms(equipment_id, time DESC);
CREATE INDEX idx_alarms_status ON scada_alarms(status, alarm_level);
```

#### 2.3.2 MES 工单数据 (PostgreSQL)

```sql
-- 工单主表
CREATE TABLE mes_workorders (
    workorder_id VARCHAR(50) PRIMARY KEY,
    equipment_id VARCHAR(50) NOT NULL,
    product_code VARCHAR(50) NOT NULL,
    planned_start_time TIMESTAMPTZ,
    planned_end_time TIMESTAMPTZ,
    actual_start_time TIMESTAMPTZ,
    actual_end_time TIMESTAMPTZ,
    status VARCHAR(20) NOT NULL,  -- planned, in_progress, completed, delayed, cancelled
    priority INT DEFAULT 3,  -- 1=highest, 5=lowest
    assigned_to VARCHAR(50),
    description TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- 生产记录表
CREATE TABLE mes_production_records (
    record_id SERIAL PRIMARY KEY,
    workorder_id VARCHAR(50) REFERENCES mes_workorders(workorder_id),
    equipment_id VARCHAR(50) NOT NULL,
    shift_id VARCHAR(20) NOT NULL,
    planned_quantity INT NOT NULL,
    actual_quantity INT DEFAULT 0,
    defect_quantity INT DEFAULT 0,
    oee_percent DECIMAL(5,2),
    record_time TIMESTAMPTZ DEFAULT NOW()
);

-- 索引
CREATE INDEX idx_wo_equipment ON mes_workorders(equipment_id, status);
CREATE INDEX idx_wo_status ON mes_workorders(status, planned_start_time);
```

#### 2.3.3 MfgBrain 知识图谱 (Neo4j)

```cypher
// 设备节点
CREATE CONSTRAINT equipment_id FOR (e:Equipment) REQUIRE e.equipment_id IS UNIQUE;

// 报警代码节点
CREATE CONSTRAINT alarm_code_unique FOR (a:AlarmCode) REQUIRE a.code IS UNIQUE;

// 故障模式节点
CREATE CONSTRAINT fault_pattern_id FOR (fp:FaultPattern) REQUIRE fp.pattern_id IS UNIQUE;

// 工单节点
CREATE CONSTRAINT workorder_id_unique FOR (w:WorkOrder) REQUIRE w.workorder_id IS UNIQUE;

// 备件节点
CREATE CONSTRAINT spare_part_id FOR (sp:SparePart) REQUIRE sp.part_id IS UNIQUE;

// 关系类型定义
// (Equipment)-[:HAS_ALARM]->(AlarmCode)
// (AlarmCode)-[:MATCHES_PATTERN {confidence: 0.85}]->(FaultPattern)
// (FaultPattern)-[:REQUIRES_ACTION]->(WorkOrder)
// (FaultPattern)-[:NEEDS_PART {quantity: 2}]->(SparePart)
// (Equipment)-[:HAS_PART]->(SparePart)
// (WorkOrder)-[:SOLVED_BY {actual_root_cause: "..."}]->(FaultPattern)
// (Equipment)-[:LOCATED_AT]->(Workshop)
// (Equipment)-[:BELONGS_TO_LINE]->(ProductionLine)
```

#### 2.3.4 Neo4j 节点属性详细定义

**Equipment 节点**
```cypher
{
  equipment_id: "A-03-001",           // 全局唯一编码
  name: "3号数控机床",                 // 设备名称
  model: "VMC-850",                   // 设备型号
  manufacturer: "DMG MORI",           // 制造商
  install_date: "2022-03-15",         // 安装日期
  location: "A车间-3号产线",           // 物理位置
  line_code: "A-03",                  // 产线编码
  status: "running",                  // running, standby, maintenance, alarm, offline
  health_score: 87.5,                 // 健康度评分 0-100
  runtime_hours: 12480,               // 累计运行小时
  last_maintenance_date: "2026-06-01",// 上次保养日期
  next_planned_maintenance: "2026-07-01", // 下次计划保养
  critical_level: 1,                  // 1=A级关键设备, 2=B级, 3=C级
  sensors: ["temperature", "vibration", "spindle_load"] // 传感器类型列表
}
```

**AlarmCode 节点**
```cypher
{
  code: "TEMP_HIGH_01",               // 报警代码
  category: "temperature",            // 温度/振动/压力等
  level: 3,                           // 1=提示, 2=警告, 3=严重
  description: "主轴温度超过80°C",    // 报警描述
  threshold_value: 80.0,              // 报警阈值
  unit: "°C",                         // 单位
  possible_causes: ["冷却液不足", "轴承磨损", "环境温度过高"], // 可能原因列表
  standard_response: "立即停机检查冷却系统" // 标准响应动作
}
```

**FaultPattern 节点**
```cypher
{
  pattern_id: "FP-2024-001",          // 故障模式ID
  name: "主轴高温导致精度下降",        // 故障模式名称
  symptoms: ["温度异常升高", "加工精度超差", "异响"], // 典型症状
  root_causes: ["冷却液泵故障", "主轴轴承磨损"], // 根因列表
  solutions: ["更换冷却液泵", "更换主轴轴承", "清洗冷却管路"], // 解决方案
  estimated_repair_time_minutes: 120, // 预计修复时间
  required_skills: ["机械维修", "电气维修"], // 所需技能
  frequency_30d: 3,                   // 近30天发生次数
  success_rate: 0.92,                 // 历史修复成功率
  last_occurrence: "2026-05-20",      // 上次发生时间
  source: "historical_data"           // 来源: historical_data / expert_input / manual
}
```

**SparePart 节点**
```cypher
{
  part_id: "SP-BEARING-001",          // 备件编码
  name: "主轴轴承 7208AC",             // 备件名称
  category: "轴承",                    // 分类
  specification: "40×80×18mm",        // 规格
  manufacturer: "SKF",                // 制造商
  unit_price: 450.00,                 // 单价
  stock_quantity: 12,                 // 库存数量
  safety_stock: 5,                    // 安全库存
  warehouse_location: "A库-B区-03架",  // 库位
  lead_time_days: 7,                  // 采购提前期
  compatible_equipments: ["A-03-001", "A-03-002"] // 适用设备
}
```

### 2.4 数据质量要求

| 数据类型 | 质量规则 | 验证方式 | 异常处理 |
|----------|----------|----------|----------|
| **时序数据** | 时间戳连续、数值在合理范围 | 范围检查 + 变化率检查 | 标记quality_code=2，触发告警 |
| **工单数据** | 必填字段完整、时间逻辑正确 | 非空检查 + 时间顺序检查 | 拒绝入库，返回错误 |
| **图谱数据** | 实体ID唯一、关系两端存在 | 约束检查 + 引用完整性 | 事务回滚，记录日志 |
| **报警数据** | 代码标准化、级别有效 | 枚举值检查 | 映射到标准代码或标记为未知 |

### 2.5 数据安全与访问控制

#### 2.5.1 数据分级

| 级别 | 数据类型 | 访问控制 |
|------|----------|----------|
| **L1 公开** | 设备名称、位置 | 所有用户可读 |
| **L2 内部** | 生产数量、OEE | 认证用户可读 |
| **L3 敏感** | 工艺参数、质量数据 | 角色授权读写 |
| **L4 机密** | 成本数据、供应商信息 | 最小权限原则 |

#### 2.5.2 安全措施

- **传输加密**: 所有API使用TLS 1.3，MQTT over TLS
- **存储加密**: 数据库启用TDE（透明数据加密）
- **访问控制**: RBAC模型，基于角色的权限管理
- **审计日志**: 所有数据访问记录审计日志，保留180天
- **数据脱敏**: 对外接口脱敏处理，隐藏敏感字段

---

## 3. 系统设计组件

### 3.1 总体系统架构

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              用户接入层                                       │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐  ┌──────────────────┐ │
│  │   Web 控制台  │  │  移动端 H5    │  │  钉钉/企微机器人│  │   语音交互终端   │ │
│  │  (React+TS)  │  │   (响应式)    │  │   (Webhook)   │  │   (语音→文字)   │ │
│  └──────┬───────┘  └──────┬───────┘  └──────┬───────┘  └────────┬─────────┘ │
└─────────┼─────────────────┼─────────────────┼───────────────────┼───────────┘
          │                 │                 │                   │
          └─────────────────┴─────────────────┴───────────────────┘
                                    │
                                    ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                            API 网关层 (Nginx/Kong)                           │
│  • 负载均衡  • 限流熔断  • 认证鉴权  • 请求路由  • SSL终结                    │
└─────────────────────────────────┬───────────────────────────────────────────┘
                                  │
          ┌───────────────────────┼───────────────────────┐
          │                       │                       │
          ▼                       ▼                       ▼
┌─────────────────┐    ┌─────────────────┐    ┌─────────────────┐
│   Hermes Agent  │    │   MfgBrain API    │    │   MCP Server    │
│    Gateway      │    │    Service      │    │    Cluster      │
│   (:8642)       │    │   (:8080)       │    │   (:8001)       │
│                 │    │                 │    │                 │
│ • 对话管理       │    │ • 图谱查询(Cypher)│   │ • 工具注册      │
│ • 流式输出(SSE) │    │ • 实体链接       │    │ • 协议转换      │
│ • 上下文管理    │    │ • 相似度搜索     │    │ • 数据聚合      │
│ • Skills加载   │    │ • 子图推理       │    │ • 缓存层        │
└────────┬────────┘    └────────┬────────┘    └────────┬────────┘
         │                      │                      │
         │         ┌────────────┴────────────┐         │
         │         │                         │         │
         │         ▼                         ▼         │
         │  ┌─────────────┐           ┌─────────────┐  │
         │  │   Neo4j     │◄─────────►│   Redis     │  │
         │  │  (主图谱库)  │  缓存热点  │   (缓存层)   │  │
         │  └─────────────┘           └─────────────┘  │
         │                                             │
         └─────────────────────┬───────────────────────┘
                               │
         ┌─────────────────────┼─────────────────────┐
         │                     │                     │
         ▼                     ▼                     ▼
┌─────────────┐      ┌─────────────┐      ┌─────────────┐
│  Data Source│      │  Data Source│      │  Data Source│
│  Adapter    │      │  Adapter    │      │  Adapter    │
│             │      │             │      │             │
│ • SCADA     │      │ • MES       │      │ • ERP       │
│ • MQTT Sub  │      │ • REST API  │      │ • REST API  │
│ • OPC UA    │      │ • SQL Query │      │ • SQL Query │
└──────┬──────┘      └──────┬──────┘      └──────┬──────┘
       │                    │                    │
       ▼                    ▼                    ▼
┌─────────────┐      ┌─────────────┐      ┌─────────────┐
│   SCADA     │      │    MES      │      │    ERP      │
│   系统       │      │   系统       │      │   系统       │
└─────────────┘      └─────────────┘      └─────────────┘
```

### 3.2 组件级设计规格

#### 3.2.1 Hermes Agent Gateway

**职责**:
- 接收用户自然语言输入
- 加载并解析 Skills (SKILL.md)
- 决策工具调用策略
- 管理对话上下文
- 流式输出响应

**接口**:
```
POST /v1/chat/completions
Headers: Authorization: Bearer <token>
Body: {
  "model": "hermes-agent",
  "messages": [{"role": "user", "content": "A产线3号机温度异常"}],
  "stream": true
}
Response: SSE stream
```

**配置**:
```yaml
# ~/.hermes/config.yaml
mcp_servers:
  manufacturing:
    url: "http://mcp-server:8001/mcp"
    enabled: true
    timeout: 30

  mfgbrain:
    url: "http://mfgbrain:8080/mcp"
    enabled: true

streaming:
  enabled: true
  keep_alive: true

skills:
  path: "~/.hermes/skills/"
  auto_reload: true
```

#### 3.2.2 MfgBrain Service

**职责**:
- 知识图谱的CRUD操作
- Cypher查询执行与优化
- 实体相似度计算（向量检索）
- 子图抽取与可视化
- 图谱版本管理

**核心API**:
```python
# FastAPI 接口定义

@app.post("/graph/query")
async def query_graph(cypher: str, params: dict = {}):
    """执行Cypher查询"""
    pass

@app.post("/graph/match_pattern")
async def match_fault_pattern(
    equipment_id: str,
    alarm_codes: List[str],
    symptoms: List[str],
    top_k: int = 5
):
    """基于报警和症状匹配故障模式"""
    pass

@app.post("/graph/upsert_entity")
async def upsert_entity(entity_type: str, properties: dict):
    """插入或更新实体"""
    pass

@app.post("/graph/create_relationship")
async def create_relationship(
    from_node: NodeRef,
    to_node: NodeRef,
    rel_type: str,
    properties: dict = {}
):
    """创建关系"""
    pass

@app.get("/graph/subgraph/{equipment_id}")
async def get_equipment_subgraph(equipment_id: str, depth: int = 2):
    """获取设备关联子图"""
    pass

@app.post("/graph/feedback")
async def feedback_loop(
    workorder_id: str,
    actual_pattern_id: str,
    confirmed: bool
):
    """维修反馈，更新图谱置信度"""
    pass
```

#### 3.2.3 MCP Server Cluster

**职责**:
- 抽象底层数据源为标准化工具
- 协议转换（MCP ↔ HTTP/SQL/OPC）
- 数据聚合与缓存
- 错误降级处理

**工具清单**:

| 工具名 | 功能 | 数据源 | 超时 |
|--------|------|--------|------|
| `query_equipment_status` | 查询设备实时状态 | SCADA | 2s |
| `query_sensor_trend` | 查询传感器历史趋势 | TimescaleDB | 3s |
| `query_workorders` | 查询工单列表 | MES | 2s |
| `query_alarm_history` | 查询报警历史 | SCADA | 2s |
| `query_fault_patterns` | 查询故障模式 | MfgBrain | 1s |
| `query_spare_parts` | 查询备件库存 | ERP | 2s |
| `create_workorder` | 创建维修工单 | MES | 3s |
| `get_equipment_subgraph` | 获取设备知识子图 | MfgBrain | 2s |

#### 3.2.4 Data Source Adapters

**SCADA Adapter**:
```python
class SCADAAdapter:
    def __init__(self, opc_config: dict, mqtt_config: dict):
        self.opc_client = OPCUAClient(opc_config)
        self.mqtt_client = MQTTClient(mqtt_config)
        self.cache = RedisCache()
    
    async def read_realtime(self, equipment_id: str, sensor_types: List[str]) -> dict:
        """读取设备实时数据"""
        pass
    
    async def read_trend(self, equipment_id: str, 
                        sensor_type: str, 
                        start: datetime, 
                        end: datetime) -> List[DataPoint]:
        """读取历史趋势"""
        pass
    
    async def subscribe_alarms(self, callback: Callable):
        """订阅报警事件"""
        pass
```

**MES Adapter**:
```python
class MESAdapter:
    def __init__(self, api_base: str, db_conn: str):
        self.api = RESTClient(api_base)
        self.db = PostgreSQLPool(db_conn)
    
    async def query_workorders(
        self, 
        equipment_id: Optional[str] = None,
        status: Optional[str] = None,
        date_from: Optional[datetime] = None
    ) -> List[WorkOrder]:
        pass
    
    async def create_workorder(self, workorder: WorkOrderCreate) -> str:
        pass
    
    async def get_production_summary(self, line_code: str, shift: str) -> ProductionSummary:
        pass
```

### 3.3 技术栈选型与理由

| 组件 | 技术选型 | 理由 |
|------|----------|------|
| **Agent Runtime** | Hermes v0.12+ | 原生MCP支持、Skills系统、流式输出 |
| **知识图谱** | Neo4j Community/Enterprise | 成熟图数据库、Cypher查询、可视化工具 |
| **时序数据库** | TimescaleDB | PostgreSQL兼容、自动分区、高效时序查询 |
| **消息队列** | Apache Kafka | 高吞吐、持久化、多消费者 |
| **缓存** | Redis Cluster | 热点数据缓存、会话管理、分布式锁 |
| **API框架** | FastAPI (Python) | 异步支持、自动文档、类型检查 |
| **前端** | React 18 + TypeScript + Vite | 组件化、类型安全、快速构建 |
| **可视化** | ECharts + D3.js | 丰富图表、图谱可视化 |
| **部署** | Docker + Docker Compose | 环境一致、快速部署 |
| **监控** | Prometheus + Grafana | 指标采集、可视化监控 |
| **日志** | ELK Stack (Elasticsearch+Logstash+Kibana) | 集中日志、全文检索 |

### 3.4 可扩展性与性能考虑

#### 3.4.1 水平扩展策略

```
┌─────────────────────────────────────────┐
│           Load Balancer (Nginx)          │
└─────────────────┬───────────────────────┘
                  │
    ┌─────────────┼─────────────┐
    │             │             │
    ▼             ▼             ▼
┌───────┐   ┌───────┐   ┌───────┐
│Hermes │   │Hermes │   │Hermes │
│GW-1   │   │GW-2   │   │GW-N   │
└───┬───┘   └───┬───┘   └───┬───┘
    │           │           │
    └───────────┼───────────┘
                │
    ┌───────────┼───────────┐
    │           │           │
    ▼           ▼           ▼
┌───────┐   ┌───────┐   ┌───────┐
│ MCP   │   │ MCP   │   │ MCP   │
│Svr-1  │   │Svr-2  │   │Svr-N  │
└───┬───┘   └───┬───┘   └───┬───┘
    │           │           │
    └───────────┼───────────┘
                │
                ▼
        ┌───────────────┐
        │  Neo4j Cluster │
        │  (因果集群)     │
        └───────────────┘
```

#### 3.4.2 性能指标

| 指标 | 目标值 | 优化策略 |
|------|--------|----------|
| API响应时间(P99) | < 500ms | 缓存、连接池、异步 |
| 图谱查询时间 | < 200ms | 索引优化、子图预计算 |
| 流式首字节时间 | < 1s | 预加载、连接预热 |
| 并发用户数 | 500+ | 水平扩展、负载均衡 |
| 数据 ingestion | 10万点/秒 | 批量写入、分区 |

### 3.5 集成点设计

#### 3.5.1 与SCADA集成

```
SCADA系统 ──OPC UA──► OPC Gateway ──MQTT──► Kafka ──► Flink ──► TimescaleDB
                              │
                              └──► 实时报警推送 ──► Hermes Agent
```

#### 3.5.2 与MES集成

```
MES系统 ──REST API──► API Gateway ──► MCP Server ──► Hermes Agent
              │
              └──► 工单状态变更Webhook ──► MfgBrain更新
```

#### 3.5.3 与钉钉/企微集成

```
用户消息 ──► 钉钉机器人 ──► Webhook ──► API Gateway ──► Hermes Agent
                                              │
                                              └──► 回复消息推送
```

### 3.6 错误处理与恢复机制

#### 3.6.1 错误分级

| 级别 | 场景 | 处理策略 |
|------|------|----------|
| **L1 警告** | 数据源响应慢 | 降级到缓存数据，提示用户 |
| **L2 错误** | 单个数据源不可用 | 使用其他数据源，标记数据缺失 |
| **L3 严重** | 核心服务不可用 | 返回友好错误，触发告警通知 |
| **L4 灾难** | 全系统不可用 | 切换到降级模式，只读查询 |

#### 3.6.2 重试策略

```python
from tenacity import retry, stop_after_attempt, wait_exponential

@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception_type((ConnectionError, TimeoutError))
)
async def call_external_api():
    pass
```

#### 3.6.3 熔断器配置

```python
from circuitbreaker import circuit

@circuit(failure_threshold=5, recovery_timeout=30, expected_exception=Exception)
async def query_scada():
    pass
```

### 3.7 部署架构

#### 3.7.1 开发环境

```yaml
# docker-compose.dev.yml
version: '3.8'
services:
  neo4j:
    image: neo4j:5.15-community
    ports:
      - "7474:7474"  # Browser
      - "7687:7687"  # Bolt
    environment:
      - NEO4J_AUTH=neo4j/devpassword
    volumes:
      - neo4j_data:/data

  timescaledb:
    image: timescale/timescaledb:latest-pg15
    ports:
      - "5432:5432"
    environment:
      - POSTGRES_PASSWORD=devpassword
    volumes:
      - timescale_data:/var/lib/postgresql/data

  redis:
    image: redis:7-alpine
    ports:
      - "6379:6379"

  mfgbrain:
    build: ./mfgbrain
    ports:
      - "8080:8080"
    depends_on:
      - neo4j
      - redis

  mcp-server:
    build: ./mcp-server
    ports:
      - "8001:8001"
    depends_on:
      - timescaledb
      - redis

  frontend:
    build: ./frontend
    ports:
      - "3000:3000"
```

#### 3.7.2 生产环境

```
┌─────────────────────────────────────────────────────────┐
│                    Kubernetes Cluster                    │
│  ┌─────────────────────────────────────────────────┐   │
│  │              Ingress Controller (Nginx)          │   │
│  └─────────────────────────────────────────────────┘   │
│                         │                               │
│  ┌──────────────────────┼──────────────────────┐      │
│  │                      │                      │      │
│  ▼                      ▼                      ▼      │
│  ┌─────────┐      ┌─────────┐      ┌─────────┐      │
│  │Hermes   │      │MfgBrain │      │MCP      │      │
│  │Deployment│     │Deployment│     │Deployment│     │
│  │(3 replicas)│   │(2 replicas)│   │(3 replicas)│   │
│  └─────────┘      └─────────┘      └─────────┘      │
│                                                         │
│  ┌─────────┐      ┌─────────┐      ┌─────────┐      │
│  │Neo4j    │      │Timescale│      │Redis    │      │
│  │StatefulSet│    │DB       │      │Cluster  │      │
│  │(3 nodes) │     │(Primary+Replica)│ (6 nodes)│    │
│  └─────────┘      └─────────┘      └─────────┘      │
│                                                         │
│  ┌─────────┐      ┌─────────┐      ┌─────────┐      │
│  │Prometheus│     │Grafana  │      │ELK      │      │
│  │         │      │         │      │         │      │
│  └─────────┘      └─────────┘      └─────────┘      │
└─────────────────────────────────────────────────────────┘
```

#### 3.7.3 环境要求

| 环境 | 规格 | 说明 |
|------|------|------|
| **开发** | 8C16G | Docker Compose本地运行 |
| **测试** | 16C32G | K8s最小集群 |
| **生产** | 32C64G+ | K8s高可用集群，存储SSD |

---

## 4. 实现考虑

### 4.1 开发里程碑

```
Week 1-2: 基础设施搭建
├── Neo4j + TimescaleDB + Redis 部署
├── 数据采集管道搭建
└── 开发环境配置

Week 3-4: 核心数据层
├── Data Source Adapters 开发
├── 数据Schema实现
├── ETL Pipeline开发
└── 数据质量校验

Week 5-6: GBrain 知识图谱
├── 图谱模型实现
├── 实体抽取与导入
├── Cypher查询优化
└── 相似度搜索

Week 7-8: MCP Server
├── 工具注册与实现
├── 协议转换层
├── 缓存策略
└── 错误处理

Week 9-10: Hermes 集成
├── Skills开发
├── Agent工作流设计
├── 流式输出适配
└── 上下文管理

Week 11-12: 前端开发
├── Web控制台UI
├── 图谱可视化
├── 实时数据面板
└── 移动端适配

Week 13-14: 集成测试
├── 端到端测试
├── 性能压测
├── 安全审计
└── 用户验收测试

Week 15: 部署上线
├── 生产环境部署
├── 数据迁移
├── 监控配置
└── 用户培训
```

### 4.2 资源需求

| 资源 | 开发 | 测试 | 生产 |
|------|------|------|------|
| **服务器** | 1台 (8C16G) | 3台 (16C32G) | 6台+ (32C64G) |
| **存储** | 200GB SSD | 1TB SSD | 5TB+ SSD |
| **网络** | 100Mbps | 1Gbps | 10Gbps |
| **K8s集群** | - | 1个 | 1个(多可用区) |

### 4.3 测试策略

#### 4.3.1 测试金字塔

```
         ┌─────────┐
         │  E2E    │  ← 用户场景测试 (10%)
         │  Tests  │     Cypress / Playwright
        ┌┴─────────┴┐
        │ Integration│  ← 接口集成测试 (20%)
        │   Tests   │     pytest + TestContainers
       ┌┴───────────┴┐
       │    Unit      │  ← 单元测试 (70%)
       │   Tests      │     pytest + mock
       └─────────────┘
```

#### 4.3.2 关键测试场景

| 测试类型 | 场景 | 工具 |
|----------|------|------|
| **单元测试** | Adapter数据转换、Cypher生成 | pytest |
| **集成测试** | MCP工具调用链、图谱查询 | TestContainers |
| **性能测试** | 100并发查询、时序数据写入 | Locust |
| **混沌测试** | 数据库故障、网络分区 | Chaos Mesh |
| **安全测试** | SQL注入、权限绕过 | OWASP ZAP |

### 4.4 监控与日志

#### 4.4.1 监控指标

| 层级 | 指标 | 告警阈值 |
|------|------|----------|
| **基础设施** | CPU、内存、磁盘、网络 | CPU>80%, 内存>85% |
| **应用** | QPS、延迟(P50/P99)、错误率 | P99>500ms, 错误率>1% |
| **业务** | 诊断准确率、用户满意度 | 准确率<85% |
| **数据** | 数据延迟、丢失率 | 延迟>5min |

#### 4.4.2 日志规范

```json
{
  "timestamp": "2026-06-16T10:30:00Z",
  "level": "INFO",
  "service": "mfgbrain-service",
  "trace_id": "abc-123-def",
  "span_id": "span-456",
  "message": "Fault pattern matched",
  "context": {
    "equipment_id": "A-03-001",
    "alarm_codes": ["TEMP_HIGH_01"],
    "matched_pattern": "FP-2024-001",
    "confidence": 0.92,
    "query_time_ms": 45
  }
}
```

### 4.5 文档要求

| 文档 | 受众 | 内容 |
|------|------|------|
| **架构设计文档** | 技术团队 | 本文档 |
| **API文档** | 前后端/集成方 | OpenAPI/Swagger自动生成 |
| **部署手册** | DevOps | 环境配置、部署步骤、回滚方案 |
| **用户手册** | 最终用户 | 功能说明、操作指南、FAQ |
| **运维手册** | 运维团队 | 监控项、告警响应、故障处理 |
| **数据字典** | 数据团队 | Schema定义、字段说明、血缘关系 |

---

## 5. 成功标准

### 5.1 功能需求

| ID | 需求描述 | 优先级 | 验收标准 |
|----|----------|--------|----------|
| FR-01 | 自然语言查询设备状态 | P0 | 支持20+种问法，准确率>90% |
| FR-02 | 故障根因推荐 | P0 | Top3推荐包含真实根因>85% |
| FR-03 | 一键生成维修工单 | P0 | 工单字段完整，推送成功 |
| FR-04 | 知识图谱可视化 | P1 | 支持2层关系展开，响应<2s |
| FR-05 | 维修反馈闭环 | P1 | 反馈后图谱置信度更新 |
| FR-06 | 多设备批量诊断 | P2 | 支持10台设备同时分析 |
| FR-07 | 预防性维护建议 | P2 | 基于运行数据生成维护计划 |

### 5.2 非功能需求

| 类别 | 需求 | 目标 |
|------|------|------|
| **性能** | API响应时间(P99) | < 500ms |
| **性能** | 流式首字节时间 | < 1s |
| **性能** | 并发用户数 | ≥ 500 |
| **可用性** | 系统可用性 | ≥ 99.9% |
| **可用性** | 计划外停机 | < 4小时/月 |
| **安全** | 数据加密 | 传输TLS1.3，存储TDE |
| **安全** | 访问控制 | RBAC，审计日志 |
| **可维护** | 代码覆盖率 | ≥ 80% |
| **可维护** | 文档完整度 | 100%核心模块 |

### 5.3 验收测试标准

#### 5.3.1 场景测试：设备故障诊断

```gherkin
Feature: 设备故障智能诊断

  Scenario: 温度异常报警根因分析
    Given 设备 "A-03-001" 产生报警 "TEMP_HIGH_01"
    And 近2小时温度从65°C上升至85°C
    And 该机台当前运行工单 "WO-2024-0616-001"
    When 用户输入 "A产线3号机温度异常，怎么回事？"
    Then 系统应在3秒内响应
    And 响应应包含根因 "冷却液泵故障"（置信度>80%）
    And 响应应包含建议动作 "检查冷却液流量"
    And 响应应显示当前工单信息
    And 响应应提供 "一键开单" 按钮
```

#### 5.3.2 性能测试基准

```python
# Locust 性能测试脚本示例
from locust import HttpUser, task, between

class ManufacturingUser(HttpUser):
    wait_time = between(1, 3)
    
    @task(3)
    def query_equipment_status(self):
        self.client.post("/v1/chat/completions", json={
            "messages": [{"role": "user", "content": "A产线3号机状态"}]
        })
    
    @task(1)
    def fault_diagnosis(self):
        self.client.post("/v1/chat/completions", json={
            "messages": [{"role": "user", "content": "A产线3号机温度异常报警"}]
        })
    
    @task(1)
    def create_workorder(self):
        self.client.post("/api/workorders", json={
            "equipment_id": "A-03-001",
            "type": "emergency_repair",
            "description": "主轴温度异常"
        })
```

---

## 6. 风险与缓解

| 风险 | 概率 | 影响 | 缓解措施 |
|------|------|------|----------|
| 工厂数据接口不开放 | 中 | 高 | 提前对接IT部门，准备文件导入备选方案 |
| 历史故障数据不足 | 高 | 高 | 导入设备手册作为冷启动数据，专家标注种子集 |
| 图谱查询性能瓶颈 | 中 | 中 | 预计算热点子图，Redis缓存，Neo4j索引优化 |
| 用户接受度低 | 中 | 高 | 设计可解释性，展示推理路径，逐步推广 |
| 数据源变更 | 低 | 中 | Adapter层抽象，配置化对接 |
| 安全合规要求 | 中 | 高 | 数据分级，加密传输，审计日志 |

---

## 附录

### A. 术语表

| 术语 | 说明 |
|------|------|
| **Hermes** | NousResearch开源的AI Agent运行时框架 |
| **GBrain** | 知识图谱引擎，负责实体关系存储与推理 |
| **MCP** | Model Context Protocol，模型上下文协议 |
| **SCADA** | 数据采集与监控系统 |
| **MES** | 制造执行系统 |
| **OEE** | 设备综合效率 |

### B. 参考文档

- [Hermes Agent 官方文档](https://hermes-agent.nousresearch.com/)
- [Neo4j Cypher 参考手册](https://neo4j.com/docs/cypher-manual/)
- [TimescaleDB 文档](https://docs.timescale.com/)
- [MCP Protocol 规范](https://modelcontextprotocol.io/)

---

*文档结束*
