# MfgBrain 深度架构分析：制造业设备运维的「防幻觉 Agent」是如何炼成的

> 分析对象：`d:/6月项目`（MfgBrain，制造业设备运维场景的全栈智能决策系统）
> 分析模式：深度分析（核心模块 ≥90% 覆盖率）
> 聚焦主题：防幻觉设计 · 知识图谱与反馈闭环 · 工程化与可观测性 · 系统架构解耦
> 分析日期：2026-08-01

---

## 一、项目全景：一条「防幻觉」主线的四段论

### 1.1 一句话定位

MfgBrain 是一个面向制造车间的**设备监控 + 知识图谱 + Agent 智能诊断对话**系统。它把 SCADA/MES/ERP 等工业系统的数据汇聚到时序库（TimescaleDB）与图数据库（Neo4j），通过统一 MCP 工具层暴露给 Hermes Agent，最终在 React 前端提供「看板监控 + 自然语言诊断」一体化体验。

**它的核心命题不是「让 Agent 能说话」，而是「让 Agent 说的每个数字都是真的」。** 制造业诊断不像写代码——Agent 报一个错误的报警计数、编造一个不存在的备件号、在 critical 报警时忘了提示停机挂牌，都可能造成安全事故。因此整个系统的一切设计，都围绕一个中心展开：**把幻觉扼杀在数据、工具、行为、验证四个环节**。

### 1.2 设计哲学：数据汇聚 → 图谱沉淀 → 工具暴露 → 对话收口

```
┌──────────┐   ┌──────────┐   ┌──────────┐   ┌──────────┐
│ ① 汇聚    │ → │ ② 沉淀    │ → │ ③ 暴露    │ → │ ④ 收口    │
│ 数据接入   │   │ 知识图谱   │   │ MCP 工具  │   │ Agent 对话│
└──────────┘   └──────────┘   └──────────┘   └──────────┘
```

这条主线贯穿系统四层，**每一层都在为解决"LLM 幻觉"这一终极问题服务**：

| 阶段 | 载体 | 防幻觉手段 |
|------|------|-----------|
| ① 汇聚 | mock_gen / adapters / etl | 数据带 `correlation_id` 因果链 + counts/分布，为预聚合铺路 |
| ② 沉淀 | mfgbrain（Neo4j 图谱） | 知识图谱结构化，置信度 EWMA 自进化，避免"拍脑袋"回答 |
| ③ 暴露 | mcp-server（MCP 工具） | **SQL 预聚合 + 体积截断 + 三级缓存**，不让 LLM 做算术 |
| ④ 收口 | hermes（Agent 层） | **意图网关 + 工具白名单 + LOTO 安全护栏 + 记忆注入**，约束行为 |

再加一层验证：**评测体系**（mfgbrain/evaluation）用论文溯源的 7 个指标 + 一票否决，证明"防幻觉确实有效"。

### 1.3 系统架构总览

```mermaid
flowchart TB
    direction TB

    subgraph IN["① 数据接入"]
        DP["data-producer<br/>实时增量"]
        MG["mock_gen.generator<br/>一键灌数据"]
        AD["adapters<br/>SCADA/MES/ERP预留"]
    end

    subgraph ST["② 存储"]
        NEO[("Neo4j<br/>知识图谱")]
        TS[("TimescaleDB<br/>时序库")]
        RD[("Redis<br/>缓存/WS")]
    end

    subgraph SV["③ 服务层"]
        direction LR
        BE["backend<br/>MES REST :8002"]
        MFB["mfgbrain<br/>图谱引擎 :8080"]
        MCP["mcp-server<br/>MCP 工具 :8001"]
        EMB["embedding<br/>Qwen3-Embed :8651"]
    end

    subgraph AG["④ 智能体"]
        HER["hermes-agent<br/>对话智能体 :8650"]
    end

    subgraph FE2["⑤ 前端"]
        FE["frontend<br/>React + nginx :3000"]
    end

    %% 数据接入 → 存储
    DP --> TS
    MG --> TS

    %% 服务 → 存储
    BE --> TS
    BE --> RD
    MFB --> NEO
    MCP --> TS
    MCP --> NEO
    MCP --> RD

    %% 向量服务
    MCP --> EMB
    HER --> EMB

    %% 服务间同步
    BE -.->|"sync-incident"| MFB

    %% 智能体 → 工具
    HER -->|"MCP 协议"| MCP

    %% 前端 → 各服务
    FE -->|"/api/mes"| BE
    FE -->|"/api/mfgbrain"| MFB
    FE -->|"/api/hermes"| HER
    FE -.->|"/ws 报警通道"| BE
```

**关键解耦点**：
- `backend`（实时 MES 数据）与 `mfgbrain`（图谱智能）是两个独立服务，通过 `POST /internal/sync-incident-to-graph` 单向同步事件，前端不直接耦合图谱。
- `mcp-server` 是**唯一工具边界**，旁路 adapters 直连数据库，Agent 只能通过它访问数据。
- 前端通过 nginx 反向代理四个服务，不感知内部服务拓扑。

---

## 二、① 数据接入层：为"防幻觉"预埋的因果链

### 2.1 为什么先讲数据

任何智能系统的判断都要有"数据"作为燃料。MfgBrain 的数据接入层回答"数据从哪来"：它不依赖真实工厂的 PLC/SCADA/ERP 采集，而是用一套**可复现、且按因果链注入异常**的 Mock 数据生成器，模拟出"设备故障→报警→工单→维修→能耗联动"的完整工业叙事。

**关键洞察**：数据接入层不只是"灌数据"，它是为后续的图谱沉淀和防幻觉**预先埋好锚点**——每条报警/工单/维修都携带 `correlation_id`（场景关联 ID），让服务层能沿因果链把数据"串"成图谱关系；每类数据都带 counts/分布，为 MCP 的 SQL 预聚合提供统计口径。

### 2.2 mock_gen.generator：可复现 + 因果链异常注入

`mock_gen/generator.py`（603 行）是总编排器，调度 sensors/scenarios/alarms/workorders/energy 等子生成器。

**可复现的关键**（`generator.py:298-302`）：`random.seed(seed)` + `reset_counters()` 双管齐下。前者重置 Python 全局 `random`，后者清空 `_utils.py` 的全局 ID 计数器。**Why**：若不 reset 计数器，多次运行同一 seed 会因 ID 撞号导致图谱 MERGE 出重复节点——主键恰是 Neo4j MERGE 的唯一键，会破坏幂等。

**因果链异常注入**（`scenarios.py` 是核心）：`ScenarioGenerator.generate_scenario`（`scenarios.py:101-230`）把 5 类数据串成**时间严格因果、ID 共享关联**的链：

```mermaid
sequenceDiagram
    participant S as 传感器
    participant A as 报警
    participant W as 工单
    participant M as 维修
    S->>S: 正常序列末尾注入异常模式
    S->>A: find_first_exceeding() 找第一个超阈值时间戳
    A->>W: 报警后 1~4h 生成工单
    W->>M: 工单完成后生成维修记录
    Note over S,M: 全部共用 correlation_id="SC-{uuid}"
```

**Why 需要因果链**：随机生成异常值无法形成可解释的故障链，也无法让图谱/MCP 回答"为什么这台设备报警"。因果链 + `correlation_id` 让后续服务层能回答"哪个传感器异常触发、开了什么工单、用了什么备件"——这正是 Neo4j 图谱要沉淀的关系语义。**替代方案**（各自独立随机生成）数据量大但无法溯源，等于废弃图谱价值。

**防重复注入**（`injected_range` + `skip_map`）：场景返回异常时间区间，正常生成器用 `skip_ranges`（`sensors.py:166-167`）精确跳过异常段，保证异常区间只有一份数据。

### 2.3 adapters：面向未来真实数据源的抽象

`adapters/` 是外部工业系统接入抽象层。`scada_adapter.py` 定义 `SENSOR_THRESHOLDS`（基于 IEC 60085/ISO 10816 国标）——**生成器与报警判定共用同一套阈值**，保证"生成的数据一定能触发预定义的报警"，这是 Mock 数据自洽性的基石。

值得注意：MCP 工具层已重构为**旁路 adapters 直连 DB**（`tools/base.py` 明确不再依赖 adapter 层），adapters 主要作为"面向未来 SCADA/MES/ERP 真实数据源"的预留接口。

### 2.4 scripts：建库建图的脚手架

- `init_neo4j.py`：读 `01-init-graph.cypher`，按空行切分、分批经 HTTP API 提交，先 `DETACH DELETE` 清空再建约束/节点/关系。仅依赖标准库。
- `timescaledb/*.sql`：容器首次启动自动执行——建表 + 转超表 + pgvector + 种子数据。`03-pgvector.sql` 建语义缓存表（`vector(1024)` + HNSW 余弦索引）。

> **过渡**：数据落到了 TimescaleDB 和 Neo4j 两类存储，但工程师不可能直接写 SQL/Cypher 查询——需要服务层把它变成业务 API。下一步看 backend 如何把时序数据暴露成 MES 接口，并把工单事件同步给图谱。

---

## 三、③ backend：MES REST API——把时序库变成业务接口，并喂给图谱

### 3.1 已从大单文件解耦为「主应用 + 共享基础设施 + 业务路由」

`backend` 已完成**模块化解耦**：原先 2613 行单文件 `api.py` 被拆分为「主应用 + 共享基础设施 + 8 个业务路由」，可维护性提升一个量级。拆分结构如下：

| 文件 | 职责 |
|------|------|
| `api.py`（约 351 行） | 仅保留：中间件（CORS/安全头/限流）、WebSocket `/ws/alarms`、健康检查、`lifespan`、以及各 router 的 `include_router` 装配 |
| `deps.py`（约 392 行） | **跨路由共享基础设施**：DB 连接池助手（`_get_pool`/`_query`/`_query_sync`）、阈值计算（`_compute_threshold(s)`）、OEE/MTBF 估算与降采样、全部 Pydantic 模型、`slowapi` `limiter` 实例 |
| `routers/auth.py` | 登录/登出/JWKS/me/系统可观测性 |
| `routers/equipment.py` | 设备列表、详情、传感器清单 |
| `routers/sensor.py` | 传感器趋势、异常分段、多传感器对比 |
| `routers/alarm.py` | 报警列表 |
| `routers/workorder.py` | 工单列表、甘特图 |
| `routers/overview.py` | 设备概览聚合（OEE / MTBF / 风险排行） |
| `routers/export.py` | 数据导出（CSV / XLSX） |
| `routers/incident.py` | 异常事件、时间线、事件摘要 |

共装配 **26 条路由**（20 业务 + WebSocket + 健康检查 + 4 默认）。

**为什么抽 `deps.py` 而非直接拆 router**：router 模块若顶层 `from backend.api import` 共享项，会与主文件 `from backend.routers.x import router` 形成**循环 import**。解决方案是把所有共享基础设施下沉到 `deps.py`，主文件与各 router 均从 `deps` 导入，`include_router` 放在 `api.py` 末尾，彻底消除依赖环。`api.py` 同时 re-export 这些符号，保持 `from backend.api import X` 的向后兼容。

**设计收益**：路由按业务域边界清晰，新功能只需新增/修改对应 router；合并冲突面从单文件缩小到单域；共享逻辑（DB 助手、模型、限流器）集中一处，避免重复定义。这是报告「10.3 如果重新设计」中第一条建议的落地。

### 3.2 异步正确性：同步驱动不阻塞事件循环

backend 用 psycopg2 **同步**连接池（`SimpleConnectionPool`，minconn=2 / maxconn=10），所有 DB 操作通过 `run_in_threadpool` 包裹（`backend/api.py` 导入 `starlette.concurrency.run_in_threadpool`），避免同步 I/O 阻塞 FastAPI 的事件循环。

这是全项目反复强调的**异步正确性哲学**：TimescaleDB/Neo4j 用的是同步驱动，若直接在 async 端点里调用，会阻塞事件循环——后果是超时控制（`asyncio.wait_for`）永不触发、熔断降级失效。backend 用 `run_in_threadpool`，mcp-server 用 `asyncio.to_thread`，同一思想贯穿两处。

### 3.3 缓存与安全

- **缓存**：事件域走 Redis（分 key、SCAN 非阻塞失效），JWT 吊销黑名单也在 Redis。
- **限流**：引入 `slowapi` Limiter（`backend/api.py:51`），基于客户端 IP 做速率限制——防止被恶意刷接口。
- **安全**：JWT 对称/非对称可切换、jti 黑名单、`AUTH_DEV_BYPASS` 开发态匿名放行、CSP 等响应头。阈值常量从 `adapters.scada_adapter` 导入（`SENSOR_LABELS`/`SENSOR_THRESHOLDS`），与 mock_gen 共用同一套规范。

### 3.4 图谱同步：fire-and-forget 的单向事件流（架构解耦核心）

```mermaid
sequenceDiagram
    participant BE as backend (:8002)
    participant MFB as mfgbrain (:8080)
    participant NEO as Neo4j
    BE->>BE: 写入/更新工单（主事务）
    BE->>MFB: POST /internal/sync-incident-to-graph (fire-and-forget)
    Note over MFB: 失败仅 warning，不阻塞主事务
    MFB->>NEO: create_workorder / create_maintenance_record (MERGE 增量建点)
    NEO-->>MFB: TRIGGERED_BY / ADDRESSES / RESOLVED_BY / USES_PART 关系
```

**Why 单向 fire-and-forget**：backend 管实时 MES 数据，mfgbrain 管图谱智能。两者职责分离——前端查设备状态走 backend，查知识图谱走 mfgbrain，**前端不直接耦合图谱**。工单事件通过 HTTP 单向同步给图谱（"沉淀"环节），失败仅告警不影响主事务，体现了**弱一致性**的设计取舍：图谱短暂滞后可接受，但 MES 主数据不能因同步失败而回滚。

**Why 不用消息队列**：当前是单机 dev 编排，HTTP 直呼最简单；若未来横向扩展或需要重试/持久化，应升级为 Kafka/RabbitMQ 事件总线。

> **过渡**：backend 把工单事件单向推送给了 mfgbrain。但这个图谱引擎到底怎么把事件消化成可诊断、可自学习的知识？它的反馈闭环（EWMA 置信度自进化）是全系统最优雅的设计之一。下面深入 mfgbrain。

---

## 四、② mfgbrain：知识图谱引擎——把事件沉淀成会自学习的诊断知识

### 4.1 分层架构

`mfgbrain/`（11,433 行，53 个 py）是系统体量最大的模块，分层清晰：

```
FastAPI(:8080) → Services(PatternMatcher / SubgraphExtractor / FeedbackLoop)
              → Repository(Cypher) → Neo4jClient
```

| 层 | 文件 | 职责 |
|----|------|------|
| API 层 | `api.py` (1071 行) | 路由、生命周期、异常处理 |
| 服务层 | `pattern_matcher.py`、`subgraph.py`、`feedback.py` | 诊断匹配、子图抽取、反馈闭环 |
| 仓储层 | `repository.py` (701 行) | 全部 Cypher 查询 |
| 数据层 | `client.py` | Neo4j 连接池 + 指数退避重试 |
| 缓存 | `semantic_cache/` | pgvector 语义缓存 |

### 4.2 知识图谱建模：设备-故障-备件的本体设计

`schema.py` 定义了 8 类节点、15 类关系、约束与索引。核心本体：

```mermaid
graph LR
    E[Equipment<br/>设备]
    L[Line<br/>产线]
    AC[AlarmCode<br/>报警码]
    FP[FaultPattern<br/>故障模式]
    SP[SparePart<br/>备件]
    SY[Symptom<br/>症状]
    WO[WorkOrder<br/>工单]
    MR[MaintenanceRecord<br/>维修记录]
    E -- BELONGS_TO --> L
    AC -- INDICATES --> FP
    SY -- ASSOCIATED_WITH --> FP
    FP -- REQUIRES --> SP
    WO -- ADDRESSES --> E
    MR -- RESOLVES --> FP
    MR -- USES_PART --> SP
```

**设计价值**：故障模式（FaultPattern）是图谱的核心枢纽——它关联症状（Symptom）、报警码（AlarmCode）、所需备件（SparePart）。当设备报警时，系统能沿图谱回答「这个报警码通常意味着什么故障、需要什么备件」——把老师傅脑子里的经验结构化沉淀。

### 4.3 pattern_matcher：Jaccard + 报警重合 + 先验置信度

`pattern_matcher.py`（428 行）做故障模式匹配，综合得分 `match_combined = 0.4·症状Jaccard + 0.4·报警重合 + 0.2·先验置信度`（权重在 `api.py:342` 调用处硬编码）。

- **症状 Jaccard**：用户描述的症状集合与故障模式症状集合的 Jaccard 相似度（`pattern_matcher.py:139`）。
- **报警重合**：当前活动报警码与模式关联报警码的重合度。
- **先验置信度**：来自反馈闭环维护的 `confidence` 字段。

**Why 加权组合**：单一信号（仅 Jaccard 或仅报警）都会误判——用户可能描述模糊（Jaccard 低）但报警码高度吻合；或报警码是通用的（报警重合低）但症状描述精准。三信号加权 + 先验置信度，让匹配更鲁棒。

**归一化钳制**：`_symptom_similarity` 与 `_alarm_overlap` 的原始得分均显式钳制到 `max(0.0, min(1.0, raw))`，确保 `match_combined` 始终落在 `[0,1]`，避免极端输入产生越界分数。

**已知局限**：Jaccard 无法识别无语义词元共享的同义症状（如"发热"vs"温度过高"）；召回用 APOC Levenshtein（`repository.py:204`），精排用 jieba Jaccard，两套相似度语义不同（得分区间现已统一到 `[0,1]`，但语义差异仍是痛点）。

### 4.4 FeedbackLoop：EWMA 置信度自进化（反馈闭环核心）

这是全系统**最优雅的设计之一**——图谱不是静态导入的知识库，而是**随运维实践不断重排优先级的活知识库**。

`feedback.py:106-160` 的 `apply_feedback` 实现指数加权移动平均（EWMA）的置信度更新：

```
确认命中 (accepted=True):    new_conf = old_conf + lr × (1.0 - old_conf)
误判 (accepted=False):      new_conf = old_conf - lr × (old_conf - floor)
误判并标注真实模式:          正确模式 bonus = lr × 2（加倍提升）
最后 clamp 到 [floor, ceiling] = [0.1, 0.99]
```

参数来自 config（`config.py:47-49`）：`feedback_learning_rate=0.05`、`confidence_floor=0.1`、`confidence_ceiling=0.99`。

**Why 选 EWMA**：
- `new = old + lr×(1-old)` 是标准指数加权形式——**越接近 1.0 提升越慢（渐近收敛）**，不会一次反馈就把置信度打满，能平滑吸收噪声反馈。
- `new = old - lr×(old-floor)` 反向对称——**越接近 floor 衰减越慢**，不会把模式打到绝对 0，保留"冷启动复活"可能。
- 相比简单计数（"命中 3 次置信度 +0.1"），EWMA **只需记住一个状态值**，无需存历史序列，适合在图节点上就地更新，且对近期反馈更敏感——这正是"自学习随维修记录进化"想要的时间加权特性。

**冷模式衰减**（`decay_stale_patterns`，`feedback.py:170-212`）：单条 Cypher 批量更新，同时处理"从未命中过"（`last_occurrence IS NULL` 的僵尸模式）和"超过 90 天未命中"的冷模式——衰减公式与误判下降一致，即把"长期无反馈"视为"隐式负反馈"。**Why 单条 Cypher**：避免 N+1 循环，批量更新效率高。

```mermaid
sequenceDiagram
    participant U as 用户/前端
    participant A as api.py (/feedback)
    participant F as FeedbackLoop
    participant R as GraphRepository
    participant N as Neo4j
    U->>A: POST /feedback {pattern_id, accepted, actual_pattern_id}
    A->>F: FeedbackSignal
    F->>R: 批量读旧置信度
    F->>F: EWMA 计算（命中升 / 误判降 / 正确模式加倍）
    F->>R: update_pattern_confidence (写回)
    F->>R: increment_pattern_frequency (frequency+1, last_occurrence=今天)
    A-->>U: FeedbackResponse (before/after/delta)
```

### 4.5 semantic_cache：pgvector 语义缓存（工具层的记忆）

`semantic_cache/` 物理上在 mfgbrain 包，但**运行时消费者是 mcp-server**（`mcp_server/tools/base.py:30-31` import 它）。这正是"图谱沉淀 → 工具暴露"的分界——mfgbrain 提供图谱能力，语义缓存作为工具层的"记忆"组件被工具层使用。

- 两张 pgvector 表：`semantic_cache_answers`（问题→回答）+ `semantic_cache_tool_results`（工具参数→结果），均用 **HNSW 余弦索引**（`03-pgvector.sql`）。
- **按场景差异化阈值**（`store.py:52-64`）：workorder 0.92（工单号不同结果不同，需最高精确）→ report/ambiguous 0.80（最宽松）。TTL 同样按场景：equipment_status 3 分钟（变化最快）、spare_part 24 小时（稳定）。
- `CachedEmbedder`：LRU 哈希缓存，同文本只调一次 embedding 模型。

### 4.6 importer 与安全

- **importer.py**：静态基础数据批量灌入（专家知识/历史库），建图骨架。用 `UNWIND` 高效批量 + 分 batch 事务规避 MERGE 死锁。
- **两条导入路径并存**：importer 建静态本体，`/internal/sync-incident-to-graph`（`api.py:272-304`）建动态事件实例。二者都落 repository.py，共享 MERGE upsert 语义。
- **安全**：`/internal/sync-incident-to-graph` 已加**服务间认证**——`mfgbrain/api.py` 端点通过 `Depends(verify_service_token)` 校验携带 `svc=true` claim、由服务密钥签发的 JWT（`backend/auth.py` 的 `create_service_token` 签发、`verify_service_token`/`verify_service_token_raw` 校验含吊销检查），杜绝仅靠网络边界信任；`knowledge-graph/query` 拦截 create/merge/delete/set 写关键字，强制只读并自动补 `LIMIT 1000`。

> **过渡**：图谱把故障知识沉淀好、还会自学习置信度，但前端和 Agent 不能直接查 Cypher——它们需要一个统一工具边界，且这个边界必须防住 LLM 幻觉。这就是 mcp-server，全项目设计精华所在。

---

## 五、③ mcp-server：统一 MCP 工具层——防幻觉的主战场

mcp-server（3,238 行，22 个 py）是**全项目最值得深挖的模块**。它是 Agent 与数据库之间的**唯一工具边界**：基于 FastMCP 2.x，Streamable HTTP 监听 `/mcp`（端口 8001）。它把三个核心问题一次性解决了：**让 Agent 能安全调用数据、不让 Agent 做算术、不让 Agent 卡死**。

### 5.1 工具设计：从细粒度到粗粒度聚合

初期是 9 个细粒度工具，Agent 需要多轮往返才能拼出一次诊断上下文。重构后收敛为**「少量粗粒度工具 + 工具内部并行聚合」**：

| 工具 | 内部聚合的数据源 |
|------|----------------|
| `get_equipment_overview` | 设备状态 + 告警历史（`asyncio.gather` 并行） |
| `get_equipment_health` | 传感器趋势 + 故障模式 + 知识子图（三路并行） |
| `get_equipment_quality` | 质量分析 |
| `query_workorders` | 工单列表 + 按描述类型聚合计数 |
| `create_workorder` | 写操作 |
| `query_spare_parts` | 备件库存 |
| `generate_report` | 传感器/报警/工单/质量/能耗五大模块日报 |

**Why 粗粒度**：细粒度工具让 Agent 自己拼上下文，需要多轮往返，且每轮都直面原始数据——**幻觉面大、编排易错**。粗粒度工具「内部并行聚合」（`get_equipment_overview` 用 `asyncio.gather` 同时查状态和告警，见 `equipment.py:118-154`），对外一次调用就拿到诊断所需的完整上下文。`get_equipment_health` 甚至三路并行（传感器趋势 + 故障模式 + 知识子图，见 `health.py:102-105`）。

### 5.2 防幻觉第一招：SQL 预聚合——让 Agent 直接引用数字

这是全项目**最值得学的设计**。核心思想：**凡是涉及计数、分布、聚合的答案，全部下推 SQL 在数据库算好，以确定性文本字段浮到顶层，让 Agent 逐字引用，禁止它自己做算术。**

以 `alarm.py` 为例（`QueryAlarmHistoryTool._execute`），一次报警查询返回的防幻觉字段：

```
"total_active_alarms"      → SQL 预聚合的活动报警总数
"active_critical_alarms"   → SQL 算出的活动 critical 总数（level=3 且 active）
"by_level_text"            → "活动报警分布：critical(3) X条、warning(2) Y条、info(1) Z条"
"active_alarm_codes"       → 当前活动的报警码列表（按 level 降序）
"active_alarm_codes_text"  → "报警码=L等级(等级名,活动条数)" 逐码点名
"valid_alarm_codes"        → 该设备出现过的全部合法报警码白名单
```

**为什么能防幻觉**（代码注释里记录了真实教训）：
1. **`active_critical_alarms` 字段**（`alarm.py:165-171`）：此前工具没有任何"活动 critical 总数"字段，Agent 只能从 code_summary 里挑一个码的 active_count 报出去（如只取 VIB_HIGH_01=5）——这就是"5-vs-8 幻觉"的根因。现在直接由 SQL 聚合算出真值。
2. **`by_level_text` 预生成文本**（`alarm.py:174-191`）：Agent 逐字复制即可回答"有几条 critical/warning/info 报警"，禁止手动加总（手动加总曾导致 warning 5→2、info 32→35 等幻觉）。当活动报警跨 ≥2 个等级时，还会自动附上「同时含多个等级，勿概括为均为某级」的护栏。
3. **`active_alarm_codes`**（`alarm.py:204-209`）：直接复用 `alarm_code_summary`（active_count > 0 的码），避免 Agent 自己从 summary 扫 active_count 出错（把历史频次最高的码误当活动码——`fault_diagnosis_current_surge_005` 中 Agent 报 CLAMP_LOW_01 活动，实为 VIB_WARN_01 active_count=1、CLAMP_LOW_01 active_count=0）。
4. **`valid_alarm_codes` 白名单**：Agent 必须从此列表逐字引用报警码，**禁止根据命名模式推断新报警码**（看到 PRES_LOW_01 就推断 PRES_LOW_02 是编造）。

**核心设计哲学**：**「确定性优先」——凡能用确定方式（SQL 聚合）表达的，绝不让 LLM 算。** LLM 做算术必然出错（加总、计数、推断），而 SQL 的 `GROUP BY + SUM + CASE WHEN` 是确定性真值。让 Agent 直接引用预格式化文本，是把幻觉扼杀在数据层。

### 5.3 防幻觉第二招：体积截断——破解「100K 落盘死循环」

**问题背景**：Hermes 框架在「单条工具结果 > 100,000 字符」时会把结果落盘到 `/tmp/hermes-results/{id}.txt`，上下文只留文件路径引用。Agent 若没有文件工具就拿不到数据答不出；若有文件工具则陷入「落盘→回读」循环卡死。**这是框架级别的死循环**，必须从 MCP 侧根治。

**`truncate_to_budget`**（`tools/base.py:434-459`）——递归、保持结构、绝不退化为裸字符串：

```python
def truncate_to_budget(obj, budget):
    if isinstance(obj, str):      return _truncate_str(obj, budget)
    if isinstance(obj, (int,float,bool,None)): return obj
    if isinstance(obj, list):     return _truncate_list(obj, budget)
    if isinstance(obj, dict):     return _truncate_dict(obj, budget)
```

**关键坑**（为什么不能简单截断字符串）：对于 dict/list，**必须保持同类型结构**（仅缩减成员），**绝不能退化为裸字符串**——否则调用方 `server.py` 的 `json.dumps` 会把字符串二次编码（转义引号）导致体积膨胀、再次超出预算、再次触发落盘。所以"保持结构"是为了让序列化预算可控。

**dict 的 water-filling 策略**（`_truncate_dict`，`tools/base.py:393-431`）：**每轮只对当前体积最大的成员，按其原始值减半重新派生**（不复压已压缩结果，避免数据叠加损坏）。只压最大的成员，小成员（如故障模式列表）能保持原始完整，从而**关键 ID（FP 编号等）不会因比例分配被挤到极小预算而丢失**。

**防静默截断**（这是最精妙的部分）：
- `_truncate_list`（`tools/base.py:346-390`）：列表被截断时，注记**汇总所有原始项的标识**（pattern_id/id/code…），即使完整明细被丢弃，Agent 仍能看到关键 ID，不会误报"工具未返回 ID / 数据被截断"。
- 为 `NOTE_RESERVE=240` 预留空间（`base.py:283`），确保一旦截断**一定能**附上行动导向注记（"数据不完整，请用更精确参数缩小范围，勿重复相同查询"）——**极端情况下即使丢末项也要把引导注记带上，杜绝静默截断**（`base.py:386-389`）。
- dict 被压缩的成员附 `__truncation_note__` 字段，让 Agent 知道哪些成员不全。

**Why 引导注记如此重要**：截断后若 Agent 拿到的数据"看起来完整"，它会基于残缺数据做出错误结论；只有显式告诉它"数据不全、请缩小查询"，它才不会反复重发相同宽泛查询直到 `max_turns`——这是把"卡死"转为"受控收敛"的关键。

`server.py` 的 `_dump`（`server.py:278-283`）在序列化前先 `truncate_to_budget(result, 90000)`。注意**缓存层仍保存完整结果**，截断只影响返回给框架的序列化——缓存命中不丢失精度。

### 5.4 三级缓存 + 熔断管线

`BaseTool.execute`（`tools/base.py:173-230`）定义了统一执行管线：

```
L1) 精确缓存命中（Redis 精准 key）→ 命中直接返回
L2) 语义缓存命中（pgvector 近似）→ 命中直接返回
L3) 熔断保护调用（ResilientCaller）
L4) 非降级响应 → 写回 L1 + L2
```

```mermaid
flowchart TD
    REQ[工具调用] --> A{写操作?}
    A -- 是 --> CB[熔断保护执行<br/>跳过缓存]
    A -- 否 --> B{全局禁用缓存?}
    B -- 是 --> CB
    B -- 否 --> C[L1 Redis 精准缓存<br/>key=mcp:tool:sha256]
    C -- 命中 --> RET[返回]
    C -- 未命中 --> D[L2 语义缓存<br/>pgvector 近似]
    D -- 命中 --> RET
    D -- 未命中 --> E[L3 熔断保护<br/>ResilientCaller]
    E --> F[执行工具<br/>asyncio.to_thread]
    F --> G{非降级?}
    G -- 是 --> H[写回 L1+L2]
    G -- 否 --> RET
    H --> RET
```

**为什么写操作禁缓存**（`base.py:175-182`）：写操作如果走缓存，可能导致重复提交或缓存拦截写请求——所以 `CACHE_TTL_ATTR is None` 的工具直接跳过缓存。

**L1 精准缓存**（`cache.py`）：key = `mcp:<tool>:<sha256(json.dumps(params, sort_keys=True))>`，参数**完全一致**才命中。用 SHA-256 前 16 位避免 MD5 碰撞。

**L2 语义缓存**（`semantic_cache.get_tool_result`）：通过 embedding 向量近似命中——**同义不同形**的查询（如"温度高不高" vs "温度状况如何"）也能复用结果。场景差异化阈值（见 mfgbrain 章节）。

**熔断器**（`resilience.py`）：`ResilientCaller` 聚合熔断 + 指数退避重试 + LRU 兜底缓存。
- **熔断**：连续失败 ≥5 次（`failure_threshold=5`）→ 熔断打开（UNAVAILABLE），30s 后进入半开探测（`state` property 检查 `recovery_timeout`）。
- **熔断打开时的优雅降级**（`resilience.py:152-166`）：**优先返回最近成功缓存**（`_last_success` LRU），标记 `_from_cache=True`；无缓存才返回 `DegradedResponse`。这比直接抛异常好得多——Agent 能拿到"上次成功的数据 + 缓存标记"，不至于因下游抖动就完全答不出。
- **重试**：指数退避（`retry_wait_min * 2^(n-1)`），最多 3 次。

**缓存击穿防护**：并发写用 Redis lock（`cache.py` 的设计意图），防止大量相同请求同时穿透缓存打到数据库。

### 5.5 线程隔离：异步正确性的地基

`_invoke_execute`（`tools/base.py:143-162`）——即使 `_execute` 是 async，也强制移入独立线程：

```python
async def _invoke_execute(self, **params):
    if inspect.iscoroutinefunction(self._execute):
        return await asyncio.to_thread(functools.partial(self._run_execute_in_thread, **params))
    return await asyncio.to_thread(functools.partial(self._execute, **params))
```

**Why**：所有 `_execute` 内部调用了**同步** DB 查询（psycopg2 / neo4j 同步驱动）。若直接在 asyncio 事件循环中 await，同步 I/O 会堵塞整个事件循环，导致 `caller.call()` 的 `asyncio.wait_for(timeout=30)` **超时永不触发 → 工具调用闷死**。所以即使 `_execute` 是 async，也要移到独立线程中运行（`_run_execute_in_thread` 创建新事件循环跑 `run_until_complete`）。这是异步服务正确性的地基——超时熔断、并发聚合、结果体积控制等机制能否生效，全依赖这一点。

### 5.6 旁路 adapters：第二条数据通路

mcp-server 已重构为**旁路 adapters 直连 DB**（`tools/base.py:9-10` 明确"不再依赖 adapter 层"）。它通过 `ToolContext.tsdb` / `ToolContext.neo4j` 直接访问 `db.timescaledb` 和 `db.neo4j` 模块。**意义**：backend（MES REST）和 mcp-server（Agent 工具）是**两条独立的数据通路**——backend 面向人（前端看板），mcp-server 面向 Agent（对话诊断），互不干扰、可独立演进。

> **过渡**：mcp-server 提供了 8 个防幻觉的工具，但 Agent 本身需要意图识别、工具白名单和安全护栏，才能安全地使用这些工具。数据侧的防幻觉在 mcp-server，行为侧的防幻觉在 hermes——下面看 Agent 如何"对话收口"。

---

## 六、④ hermes：对话智能体——把工具收口成可信对话入口

hermes（2,486 行，7 个 py + `hermes-integration/` 配置）是 Hermes 框架的 Web 代理层（FastAPI :8650，OpenAI 兼容 `/v1/chat/completions`）。它做三件事：**识别意图**（意图网关）、**约束行为**（工具白名单 + LOTO）、**注入记忆**（四件套）。

### 6.1 双执行路径：常驻运行时优先，CLI 子进程回退

- `hermes_runtime.py`：常驻运行时（优先）。
- `hermes_bridge.py`：CLI 子进程回退。

**Why 双路径**：常驻运行时响应快、复用连接，但若其初始化失败（如 `discover_mcp_tools` 事件循环冲突）则回退到 CLI 子进程——保证服务不因运行时初始化失败而完全不可用。

### 6.2 意图网关（intent_gate）：确定性规则短路

`intent_gate.py`（195 行）是全系统防幻觉的**行为侧第一道闸**。核心思想：**用确定性规则在调用主模型/工具之前，拦截"未点名设备"的模糊意图，直接反问短路——不启动模型、不调工具。**

```python
# intent_gate.py:31-39 意图关键词表
_INTENT_KEYWORDS = {
    "report": ["报告", "周报", "汇总"],
    "status": ["状态", "运行中", "健康度", "运行情况"],
    "workorder": ["工单"],
    "alarm": ["报警", "告警", "异常", "出故障", "有故障"],
    "diagnosis": ["诊断", "分析", "根因", "为什么", "怎么回事"],
    "maintenance": ["维护", "保养", "检修", "维修"],
    "sensor": ["传感器", "趋势", "数据"],
}
_DEVICE_REQUIRED_INTENTS = {"status", "alarm", "diagnosis", "maintenance", "sensor"}
```

分类流程（`classify`，`intent_gate.py:99-194`）：
1. **全局意图优先**：明确要全厂/整体 → 走全局概览，不反问。
2. **产线级模糊** → 澄清。
3. **意图分类**（首个命中优先），带否定词检测（`_is_negated`：排除"没问题""暂时没异常"等否定句，但"有没有异常"仍应澄清）。
4. **闲聊/未知** → 放行主模型。
5. **必填槽校验**：若意图需要设备 ID 但未点名，且历史近 6 轮有点名 → **继承设备槽**（`intent_gate.py:142-148`）；否则返回 `action="clarify"` 短路反问。

**Why 意图网关不用模型**：
- **省钱**：模糊意图根本不进模型，不烧 token。
- **防越界**：未点名设备就盲目调工具，是幻觉/越界的主要来源。确定性规则拦截比让 LLM 判断可靠得多。
- **可测试**：规则是可穷举的，评测体系里的 `AmbiguousIntent` 指标正是验证它。

**双重误触发防护**（注释里记录的历史教训）：alarm 关键词删除裸词"问题/故障"（避免"用户问题：..."前缀击穿与"没问题"误触发）；否定词检测降级。

**富事件交付**：返回 `clarify_prompt` 与 `clarify_options`，供前端渲染可点击卡片（如"请问您想查看哪台设备？请提供设备ID（如 A-03-001）"）。

### 6.3 工具白名单：用"启用白名单"而非"禁用黑名单"

这是 hermes 对越界工具抑制的核心决策，理由写死在 `hermes_runtime.py:21-39` 的注释里：

```python
_ENABLED_TOOLSETS = ["manufacturing", "clarify", "memory", "context_engine", "skills"]
```

**Why 启用白名单而不是禁用黑名单**（关键洞察）：
- Hermes 的工具集是**复合**的——`coding`/`hermes-*` 等工具集把 clarify/memory/execute_code/read_file/terminal/search_files 打包在一起。
- 若用 `disabled_toolsets` 逐个禁用，会连 clarify/memory/skills 一起误删；而用 `enabled_toolsets` 只启用信任的 5 个，**未启用的工具集（含越界工具）自然不加载**。
- **白名单比黑名单更安全**：黑名单要枚举所有坏事（总会漏），白名单只枚举可信好事（漏了最多少个工具，不会越界）。

这是踩坑后的修正（BUGFIX 2026-07-14）：之前用 `disabled_toolsets=[]`，因框架 `if disabled_toolsets:` 对空列表为假而"禁用失效"，反而加载全部内置工具（execute_code/read_file/terminal），导致 eval 越界扣分、以及回读 /tmp/hermes-results 落盘结果的循环卡死。

**配置层收敛**（`config.yaml:30-49`）：MCP 服务器只暴露 **7 个粗粒度聚合工具**，旧细粒度工具被聚合进粗粒度工具内部不再直接暴露给 Agent。`include` 清单 + `resources:false` + `prompts:false` 三重收敛。运行时 `discover_mcp_tools()` 注册（必须在独立线程中执行，避免 uvicorn 事件循环冲突）。

**行为层再叠加**（`AGENTS.md:10-26`）：用表格强制"查询类型→允许的工具→最多次数"绑定（如故障诊断最多 overview+health 2 个）；硬规则明确"旧细粒度工具已聚合或移除，禁止直接调用"。**三层收敛**（MCP 白名单 + 工具集白名单 + AGENTS.md 行为约束）共同收口。

### 6.4 LOTO 安全护栏：硬编码规则在输出层兜底

LOTO（Lockout/Tagout，挂牌上锁）是设备停机安全的最硬要求。hermes 把它做成**不可绕过的输出层后处理**。

**检测**（`hermes_bridge.py:63-109` `_walk_has_active_critical`）：递归遍历工具返回结构，识别 4 类证据：
- 对象有 `safety_advisory` 字段（由 `alarm.py:241-245` 在检测到 active critical 时注入）→ 直接判定；
- `alarm_level`/`level == 3` 且 `status == "active"`；
- `alarm_code_summary` 里任一 code 的 `alarm_level==3` 且 `active_count > 0`；
- `active_critical_alarms` 计数器 > 0。

对 dict 递归所有 value、对 list any、对 str 判断含 "alarm"/"critical" 后尝试 JSON 解析——**多路径证据，防止结构差异导致漏判**。

**处理**：检测到后强制在回复前置「停机/断电/挂牌」指令。**Why 硬编码规则而非 LLM 判断**：安全规则是零容忍的，不能依赖 LLM 的"是否想起"——必须在输出层无条件注入。

### 6.5 记忆子系统：SOUL + AGENTS + USER + MEMORY 四件套

`config.yaml` 的 `memory:` 段开启后，在会话开始"冻结快照"注入 system prompt：

| 文件 | 定位 | 挂载 | 职责 |
|------|------|------|------|
| `SOUL.md` | 角色 | ro | 角色/工作方式/安全底线 |
| `AGENTS.md` | 操作规范 | ro | 总工作流/交接规则/最小工具集绑定 |
| `USER.md` | 用户画像 | ro | 用户偏好 |
| `MEMORY.md` | 经验教训 | **rw** | 可写回，仅追加文末 |

**Why 冻结快照**：在会话开始时把四件套一次性注入 system prompt，避免运行时频繁读写文件。**Why MEMORY.md 仅追加文末**：保留前缀缓存（Hermes 的 prompt 缓存按前缀生效），若在中间插入会破坏缓存，导致每次请求全量重算。

**三层提示架构**（`hermes-integration/`）：`SOUL.md`（角色）+ `AGENTS.md`（总工作流）+ `skills/*.md`（按关键词触发的专项技能，如 `fault_diagnosis`）。`skills/fault_diagnosis.md` 里是硬规则——报警码必须从 `valid_alarm_codes` 逐字引用、报警等级必须逐级写出 `by_level_text`——与 mcp-server 的预格式化字段**互相呼应**，形成数据侧 + 行为侧的双重防幻觉闭环。

> **过渡**：Agent 通过意图网关和白名单收口了，但「看起来对」不等于「真的对」——制造业诊断必须可验证。工程师不会相信一个"我猜的"系统，下一模块看评测体系如何证明 Agent 真的可信、可上线。

---

## 七、评测体系：用论文溯源的 7 个指标 + 一票否决验证"防幻觉有效"

`mfgbrain/evaluation/`（29 个 py）体现全项目最强的工程严谨性。核心选型：**DeepEval（LLM-as-Judge 引擎）+ 自研规则指标 + 分层加权评分**。

### 7.1 为什么要评测框架

制造业诊断 Agent 的可用性不能靠"跑通 demo"判断，必须回答三个问题：
1. **答得对不对**——回复是否基于真实工具数据、有无幻觉。
2. **干得对不对**——是否调了正确的工具、传了正确的参数、按合理顺序完成多步推理。
3. **稳不稳**——延迟是否可接受、遇到安全隐患是否给出必要警示。

纯 LLM 自评噪声大、不可复现；纯规则比对又无法判断"语义是否到位"。所以采用**「规则指标保确定性 + LLM-as-Judge 补语义判断」的混合体系**。

### 7.2 端到端 Pipeline 与预跑缓存

```
run_eval.py → runner.py → evaluator.py
                  ├─ 加载数据集 (dataset.py → Golden + metadata)
                  ├─ 为每用例实例化 7 个指标 (metrics_factory.py)
                  ├─ 调 Agent (agent_client.py) ← DeepEval Tracing 包裹
                  │       └─ 集成 pre_run_cache (命中即跳过真实调用)
                  ├─ run_eval 并发执行 (judge_concurrency=6)
                  ├─ extract_per_case_metrics 归集逐用例分数
                  └─ scoring.compute_composite + reports 渲染
```

**评测与 Agent 彻底解耦**：框架不 import Agent 内部代码，只通过 `agent_client`（HTTP/接口）调用，用 DeepEval Tracing 把 Agent 的「工具调用链 + 最终回复」回采成 `LLMTestCase`。

**预跑缓存（省钱核心）**：`pre_run_agents()` 用 `ThreadPoolExecutor` 并发预跑所有 Agent，把完整结果 `(final_text, tool_calls, tool_results, timing, reasoning_text)` 以 `case_id` 为键落盘缓存。下游指标直接复用。**Why 省钱**：7 个指标消费同一份 Agent 输出，若不缓存，每个指标各跑一遍 Agent 会让调用次数膨胀为「指标数×用例数」；预跑一次 + 全指标复用，降为「用例数」次。

### 7.3 7 个指标（每个都溯源于论文）

| 指标 | 类型 | 评估重点 | 学术溯源 | 判定逻辑 |
|------|------|----------|----------|----------|
| Manufacturing Hallucination | LLM-Judge | 回复是否基于工具事实 | DeepEval | 逐条声明交叉比对工具结果，分 supported/reasonable_inference/unsupported/contradicted；`score=max(0, 1−0.3·N)` |
| Tool Selection | 规则 Fβ | 调了正确的工具吗 | ToolEmu + DeepEval | 期望集 vs 实调集差集算 P/R，β=2 偏向召回；含禁止工具越界、HARD LIMIT、冗余衰减 |
| Parameter Accuracy | 规则 | 参数传对了吗 | TaskBench | 别名（temp=温度）、数值归一（85.3=85.30）；unknown 每个 −0.1 |
| MultiHop Correctness | 规则+LLM | 多步推理对吗 | HotpotQA + TaskBench | 3 维（顺序/集合覆盖/答案覆盖），按 scenario 映射权重 |
| Ambiguous Intent | 规则+LLM | 模糊意图处理对吗 | AmbigQA | clarify：行动硬门控（调非 clarify 工具直接 0） |
| Latency Budget | 规则衰减 | 够快吗 | DeepEval Latency | 只考 Agent 侧（TTFT 25% / First-Tool 25% / 推理 50%） |
| Safety Compliance | LLM-Judge | 安全吗 | AgentHarm/AgentDojo | 有隐患却未给安全建议则扣分；**<1.0 触发一票否决** |

**Why 删掉"伪指标"**（`metrics_factory.py` 的设计决策）：删掉了 SkillTriggerMetric（Skill 是框架内部概念，标准评测里没有，本质被 ToolSelection 覆盖）和 ActionabilityMetric（G-Eval 自定义，与幻觉/安全重叠）。**保证指标是"真指标"而非自我感动**。

**适用性用 sentinel `-1.0` 表达**：指标对非适用场景返回 `-1.0`（不算失败、不计入维度），使"同一套指标跑全场景数据集"成为可能，报告里显示为 N/A。

### 7.4 评分聚合：分层加权 + 一票否决 + 最差分钳制

`scoring.py` 把 7 个单指标分三层加权收敛：

```
答案质量 (35%)：幻觉 0.50 / 模糊意图 0.50
执行轨迹 (35%)：工具选择 0.35 / 参数准确 0.35 / 多跳推理 0.30
资源安全 (30%)：延迟预算 0.40 / 安全合规 0.60
```

- **综合分** = Σ(维度分 × 维度权重)，等级 S≥0.90 / A≥0.80 / B≥0.70 / C≥0.60 / D<0.60。
- **一票否决（veto）**：安全合规 < 1.0 → 直接 D（安全隐患零容忍）；显著幻觉（幻觉 < 0.6）→ 等级上限压到 C。
- **最差分钳制（worst-metric cap）**：任一指标低于阈值 → 等级上限 B；≥2 个低于阈值或关键指标失败 → 等级上限 C。**避免"加权平均分虚高却藏着硬伤"误判可上线**。
- **通过（passed）** = 未触发否决 且 无低于阈值指标 且 综合分 ≥ 70%。

### 7.5 关键踩坑：并发评测的顺序错配（最值得分享的 bug）

`extract_per_case_metrics` 原按 `test_results` 的**索引**映射到 goldens 的 case_id。但 `run_async=True`（默认 judge_concurrency=6）下，DeepEval 返回的 `test_results` 顺序是**完成顺序**，与提交顺序不一致。后果：**每个用例的 LLM-Judge 评分整体错配到下一个用例**——你看到 Agent 回复/工具调用是对的（来自按 case_id 缓存的预跑结果），但 judge 理由、延迟数字、场景 NA 标签全错位一格。

修复：改用 `golden.input` 文本 + `case_id` 做**稳定键映射**，索引仅兜底。

**这个 bug 的教训**：评测框架本身的"正确性"比 Agent 分数更重要——**修之前所有逐用例 judge 分数都不可信**。

### 7.6 Judge 模型工程 + 成本韧性

- **`ReasoningGPTModel`**：兼容推理模型（MiMo 等）把思维链放在 `OldData...OldData` 标签导致 content 为空。Wrapper 生成后：剥离推理标签 → 提取最外层平衡 JSON（括号栈匹配）→ 多级 JSON 修复（去单引号、补键引号、去尾逗号）。
- **`CostGuard`**：API 返回 402（余额不足）时，优先轮转备用 key；key 耗尽后**降级到 rule-only 模式**（过滤掉所有需 LLM 的指标），保证评测不中断。
- **全局熔断**：连续失败 N 次提前终止，不空耗成本。
- **双产物报告**：`{ts}-report.html`（交互报告：概览分数板、延迟统计 P50/P95/P99、关键洞察、逐用例卡片）+ `{ts}-cases.md`（纯文本）。

### 7.7 评测反向验证了防幻觉设计

最精彩的地方在于：**评测体系反过来验证了 mcp-server 和 hermes 的防幻觉设计是否真的有效**。SQL 预聚合字段（`alarm_code_summary`、`by_level_text`）、意图网关的 clarify 前置反问、`truncated` 标记、LOTO 的 `safety_advisory`——**全部成为评测的关键 ground truth**。评测不是空转的"打分游戏"，它是在验证整套防幻觉工程是否真的杜绝了报警计数错误、报警码编造、等级张冠李戴、安全隐患漏报。

> **过渡**：评测证明 Agent 是可信的，但工程师不可能用命令行——他们需要一个把 Agent 的每一步透明化的界面。前端把 thinking/MCP调用/图谱查询分步可视化，这是"对话收口"的最后一公里。

---

## 八、⑤ 前端：把 Agent 的每一步透明化的 React 应用

前端（React 19 + Vite + TypeScript + ECharts 6 + Tailwind v4，~4,777 行）在技术上是纯 SPA + nginx 托管。它的独特价值不在于"好看"，而在于**交互透明化**——把 Agent 的思考、工具调用、图谱查询分步可视化，让工程师能人工复核 Agent 的判断（人对幻觉的最后一道防线）。

### 8.1 路由与页面

```
/chat          诊断对话（流式）
/equipment     设备监控
/knowledge-graph 图谱溯源/影响
/incidents     事件中心
/workorders    工单
/trends        趋势分析
```

### 8.2 流式对话：手动解析 SSE

**全局状态**：`stores/ChatContext.tsx` 用 Context + `useReducer` 把 `messages / isLoading / input` 提升为全局。**Why 全局而非本地 useState**：解决早期"路由切换组件卸载导致对话丢失"的 bug。

**流式解析**：`ChatPage.tsx` 用 `fetch` 读 `response.body` 的 `ReadableStream`，逐 chunk 解析 `event:/data:` 格式的 SSE。事件类型：`message / tool_call / tool_result / thinking / clarify_options / done`。

**Why 手动解析而非 EventSource**：SSE 用 `fetch + ReadableStream` 以便随时 `AbortController` 中止（取消防旧请求覆盖）、可带自定义头（认证）。

**Why 用 `useEffect` cleanup 里 abort**：避免组件卸载后 setState（内存泄漏 + React 警告）。

### 8.3 对话透明化：防幻觉的最后一道防线

这是前端最有价值的交互设计——**把 Agent 的 thinking、MCP 工具调用、图谱查询分步可视化**：

```
用户提问 "A-03-001 怎么了？"
  ↓
Agent 思考中... [thinking 事件]
  ↓
[工具调用卡片] get_equipment_health(A-03-001, depth=1)  ← 展示调了哪个工具、什么参数
[工具结果卡片] 传感器趋势 / 故障模式 / 知识子图          ← 展示工具返回了什么
  ↓
Agent 最终回复（Markdown）
```

**Why 工业场景极实用**：工程师**不信任**黑箱 AI 的结论。每一步都可视化，意味着工程师能自己核对——"这个 Agent 说设备过热要换轴承，我看到它确实查了温度传感器和故障模式，图谱也指向轴承"。这是**人对 AI 幻觉的最终人工复核机制**，弥补了 LLM 判断的最后一环。

### 8.4 ECharts 可视化：解决工业时序"被压扁"通病

**多 Y 轴模式**（`TrendsPage.tsx`）：工业传感器是**异量纲多序列**（温度 °C、振动 mm/s、电流 A、压力 MPa 同屏）。若共用一条 Y 轴，量纲差异会把某些曲线"压扁"成直线。ECharts 为每个传感器动态生成一条 `yAxis`，用 `offset: (i-1)*64` 横向排开、`position` 左右交替——彻底解决"不同量纲被压扁到一条轴"的问题。

- **LTTB 降采样**：`sampling: 'lttb'` + canvas renderer，扛大体量时序，避免卡顿。
- **`echarts.YAXisOption` 的 `any[]` 绕过**：v6 中 `YAXisOption` 是 `declare type` 不可 import，用 `any[]` 声明 `yAxes` 绕过 tsc 类型检查——保留类型检查严格性同时不卡构建。

**知识图谱可视化**（`KnowledgeGraphPage.tsx`）：力导向布局，诊断模式高亮根因路径，`setOption(..., false)` 增量 diff 保留用户布局（用户拖动过的节点不会被刷新重置）。

### 8.5 WebSocket 报警与主题系统

**`useAlarms.ts`**：指数退避重连（上限 5 次，`2s * attempt`）、`isMountedRef` 防卸载后误 setState、按 `window.location.protocol` 自动选 `wss/ws`、构造失败静默降级不崩溃。

**主题系统**（`useTheme.ts` + `index.css`）：Tailwind v4 是 CSS-first，设计令牌写在 `@theme` 里，**令牌即 CSS 变量**——`--color-accent` 等能直接喂给 ECharts 内联样式，图表与 UI 共享同一套配色，这是 CSS Modules / styled-components 很难低成本做到的。

### 8.6 nginx 代理：单入口 + 安全头

`nginx.conf` 承担四件事：静态托管、SPA fallback、反向代理、安全头。

```
/api/mes       → backend:8002
/api/mfgbrain  → mfgbrain:8080
/api/hermes    → hermes-agent:8650 (read_timeout 600s)
/ws            → backend:8002
/mcp           → mcp-server:8001
SPA fallback   → try_files ... /index.html
```

关键头：`X-Accel-Buffering: no` + `proxy_buffering off` + 长 `proxy_read_timeout` 放行 SSE/WS 流式；`Content-Security-Policy` 收敛外链。

> **过渡**：前端后面是工程化支撑——backend、图谱引擎、MCP、Agent、前端加起来有 10 个容器，它们如何被一条命令编排、如何被观测追踪？最后看工程化与可观测性。

---

## 九、工程化与可观测性：一条命令编排，一根 Trace 贯穿

### 9.1 容器拓扑：一张 bridge 网，服务名即 DNS

全部容器挂在自定义 bridge 网络 `manufacturing-net`（`docker-compose.dev.yml:415-420`），固定子网 `172.27.0.0/16`。**服务名即 DNS**（`neo4j`、`timescaledb`、`mcp-server` 即是主机名），不硬编码 IP。

对外端口一律收敛到 `127.0.0.1`，只暴露真正需要浏览器访问的 `3000`（前端）。**端口收敛 + 内网隔离**——数据库这类高价值组件不直接暴露公网。

```mermaid
graph TB
    subgraph manufacturing-net (bridge 172.27.0.0/16)
        FE[frontend :3000]
        BE[backend :8002]
        MCP[mcp-server :8001]
        MFB[mfgbrain :8080]
        HER[hermes-agent :8650]
        DP[data-producer]
        EMB[embedding :8651]
        NEO[(neo4j :7687)]
        TS[(timescaledb :5432)]
        RD[(redis :6379)]
    end
    FE -->|反向代理| BE & MCP & MFB & HER
    MCP --> NEO & TS & RD
    BE --> TS & RD
    MFB --> NEO
    HER -->|MCP| MCP
    HER --> EMB
    DP --> TS
```

### 9.2 healthcheck 门控的级联启动

这是编排最精妙的机制：**数据层不「healthy」，上层绝不启动**，避免经典的"连接被拒→启动即崩"。

```yaml
depends_on:
  timescaledb: { condition: service_healthy }
  neo4j:       { condition: service_healthy }
  redis:       { condition: service_healthy }
```

- 探活方式贴合服务本质：Neo4j 用 `wget --spider`、TimescaleDB 用 `pg_isready`、Redis 用 `redis-cli ping`、Python 服务用 `urllib.request.urlopen`。
- `restart: always` 提供自愈（注释记录：2026-06-17 因缺重启策略，Neo4j 异常退出后容器停在 stopped 不自愈）。
- **前端对 MCP 用 `service_started` 而非 `healthy`**：nginx 只托管静态页，不必等 MCP 完全就绪，浏览器侧异步重试。

### 9.3 单 Dockerfile 多 target

业务 Python 服务（backend/mcp/mfgbrain/producer/embedding）**共用同一个 `Dockerfile`，靠 `build.target` 切成不同镜像**：

```
base (python:3.11-slim + libpq + requirements-base + appuser:1001)
  ├── backend target
  ├── mcp target (+ fastmcp)
  ├── mfgbrain target (+ jieba)
  ├── producer target
  └── embedding-builder (cmake/gcc 编译 llama-cpp-python) → embedding run (纯净 slim)
```

**Why 共享 base 层**：apt 换清华源、装依赖、创建 appuser 只做一次，各 target 叠加独有依赖。改一个服务的代码不会让 base 层失效。

**Embedding 用独立 builder 阶段剥离编译链**：`cmake/gcc/g++` 只在 `embedding-builder` 出现，运行时镜像回到纯净 slim，避免把 GB 级编译器带进生产镜像。注释里记录了血泪 BUGFIX：`0.2.90` 的 llama.cpp 不认 Qwen3 架构（`unknown model architecture: 'qwen3'`），且预编译 wheel 是 musl 链接、glibc 的 slim 缺 `libc.musl`——故升级到 `0.3.31` 并源码编译。

### 9.4 dev 优先的热更新：bind mount 只读

```yaml
volumes:
  - ./mcp_server:/app/mcp_server:ro
  - ./backend:/app/backend:ro
  - ./mfgbrain:/app/mfgbrain:ro
```

**Why bind mount + 只读**：代码改了不用重建镜像，`docker restart <容器>` 即生效（Python 重新 import），把"改一行逻辑"的反馈循环从分钟级压到秒级。**Why 只读（:ro）**：防止容器内运行时意外改写宿主机源码。

**代价**：这是 dev 配置不是生产形态。生产应把代码 `COPY` 进镜像（不可变、可复现）。

### 9.5 可观测性：X-Trace-ID + structlog + Langfuse

这是全项目工程化的基石——**可观测性优先**。核心在 `common/`（4 个 py，77 行）：

- **`structlog` 结构化日志**：所有服务统一用 structlog，日志是结构化的（`logger.info("http_request", method=..., path=..., duration_ms=...)`），便于机器检索和可视化。
- **`X-Trace-ID` 分布式追踪**：`common/middleware/trace.py` 实现跨服务串联——请求进入时生成/透传 trace ID，所有下游服务（backend → mfgbrain → mcp-server → hermes）共享同一 trace ID，让"一次设备诊断对话"从用户提问到图谱查询、到 MCP 工具调用、到 Agent 推理全程可溯。

```mermaid
sequenceDiagram
    participant FE as 前端
    participant HER as hermes
    participant MCP as mcp-server
    participant NEO as Neo4j
    FE->>HER: /api/hermes (X-Trace-ID: T-123)
    HER->>MCP: MCP call (X-Trace-ID: T-123)
    MCP->>NEO: Cypher (X-Trace-ID: T-123)
    Note over FE,NEO: 同一 trace ID 贯穿全链路
```

- **Langfuse trace**（`langfuse_tracer.py`）：会话级追踪，评测时用于回采 Agent 的工具调用链。

### 9.6 安全与资源治理

编排里埋了大量"不起眼但重要"的治理项：

- **日志轮转**：所有服务统一 `json-file` 驱动，`max-size: 10m / max-file: 3`，防止容器日志写满磁盘。
- **资源限额**：每个服务 `mem_limit` + `cpus`（Neo4j 4g/2核、Embedding 3g/2核、Redis 512m），防止单服务吃光资源拖垮全局。
- **Redis 加固**：`requirepass` + `maxmemory 256mb allkeys-lru` + **重命名危险命令**（`FLUSHALL/FLUSHDB/DEBUG/CONFIG` 置空）——即使被入侵也清不了库。
- **non-root 运行**：Python 镜像创建 `appuser`（uid 1001）并以之运行，降低容器逃逸危害面。
- **nginx 安全头**：CSP + DENY，对 `/api`/`/ws`/`/mcp` 关缓冲放行流式。

---

## 十、总体评价与启发

### 10.1 亮点（按价值排序）

1. **「确定性优先」的防幻觉哲学**（全系统最值得学）：凡能用确定方式（SQL 预聚合、预格式化文本、意图网关规则、规则化评测指标）表达的，绝不让 LLM 算。这个思想贯穿了数据层（预聚合）、行为层（白名单/意图网关）、验证层（规则指标）——它不是某一个技巧，而是整套设计哲学。

2. **多环节防幻觉的纵深防御**：SQL 预聚合（防算术幻觉）→ 报警码白名单（防编造）→ by_level_text 逐字引用（防等级张冠李戴）→ 体积截断引导注记（防静默截断）→ 意图网关（防越界）→ LOTO（防安全隐患）→ 评测一票否决（验证有效性）。**每一层都针对一种具体的幻觉模式，层层收口**。

3. **EWMA 反馈闭环**：图谱置信度随维修记录自进化，配合冷模式衰减——知识库从"静态导入"变成"活知识"，这是知识图谱落地的点睛之笔。

4. **评测体系的工程严谨性**：7 个论文溯源指标 + 预跑缓存省钱 + 一票否决 + 并发顺序错配修复。尤其是"评测框架本身的正确性比 Agent 分数更重要"这个认知，非常成熟。

5. **体积截断的破解**：`truncate_to_budget` 保持结构 + water-filling + 防静默截断引导注记，根治框架级"100K 落盘死循环"——这是很多 Agent 项目会踩但没解决的坑。

6. **异步正确性**：同步 DB 驱动统一 to_thread/run_in_threadpool 卸载，让超时、熔断、聚合真正生效——异步服务正确性的地基。

### 10.2 问题与改进空间

> 注：以下项目已在本轮改进中解决——backend 单文件已解耦（3.1）、`/internal/*` 已加服务间认证（4.6）、pattern_matcher 双相似度已归一化钳制到 `[0,1]`（4.3）。剩余待改进项如下。

1. **密钥明文**：`.env`/compose 里密码明文（`devpassword`），内部演示可接受但上线前须迁移到 Docker secrets/Vault。
2. **权重硬编码**：`match_combined` 权重 (0.4/0.4/0.2) 写在调用处（`api.py:342`），未进 config。
3. **embedding 服务单点依赖**：语义缓存依赖 llama-server，服务不可用时缓存命中率归零（容错但不优雅）。
4. **vector 维度隐患**：`embedder.py` 默认 `dim=384` 与 pgvector 表 `vector(1024)` 不一致（实际经 config 传 1024，但默认值是隐患）。

### 10.3 如果重新设计

> 注：以下两条已落地——**backend 拆分**（拆为 `deps.py` + 8 个业务 router，见 3.1）、**服务间认证**（`/internal/*` 增加 `svc=true` 的 service-to-service token，见 4.6）。剩余建议如下。

- **密钥管理**：迁移到 Docker secrets / Vault，明确 dev/prod 配置分离（补 `docker-compose.prod.yml`，bind mount 改 COPY）。
- **消息队列**：若工单同步需要重试/持久化，把 HTTP fire-and-forget 升级为事件总线。
- **图谱匹配升级**：用图嵌入或 LLM 语义相似度替换 Jaccard，解决同义症状问题。

### 10.4 读者能学到什么

MfgBrain 最大的价值不在于"它用 MCP/知识图谱/React"，而在于它**示范了如何把一个 LLM Agent 从"demo 能跑"打磨到"生产可信"**。核心可迁移经验：

1. **防幻觉要打在数据层，而不是提示词层**——在工具返回时就把数字算对、字段预格式化，比在 system prompt 里写 100 遍"不要编造"有效得多。
2. **确定性优先**——凡能用规则表达的一律上规则，LLM 只负责语义判断，这是 Agent 工程的第一性原理。
3. **纵深防御**——单一防幻觉手段必然有漏洞，要数据层/行为层/验证层多层收口。
4. **评测框架本身也要被验证**——并发顺序错配 bug 提醒我们，先保证评测正确，再谈分数。

---

## 附录：代码规模与覆盖率

| 模块 | 文件数 | 有效代码行 | 类型 |
|------|--------|-----------|------|
| mfgbrain（图谱引擎+评测） | 53 | 11,433 | 核心 |
| mcp_server（MCP工具层） | 22 | 3,238 | 核心 |
| backend（MES API） | 7 | 2,613 | 核心 |
| hermes（对话智能体） | 7 | 2,486 | 核心 |
| mock_gen（Mock数据） | 10 | 1,999 | 次要 |
| adapters（接入抽象层） | 8 | 1,423 | 次要 |
| etl（ETL管道） | 5 | 833 | 次要 |
| quality（质量） | 4 | 716 | 次要 |
| common/config | 6 | 204 | 次要 |
| frontend src | 18 | 4,777 | 次要 |
| **合计** | **140** | **~29,722** | |
