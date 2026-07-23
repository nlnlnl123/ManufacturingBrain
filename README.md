# MfgBrain / Hermes 制造业智能决策助手

一个面向制造车间的 **设备监控 + 知识图谱 + LLM 智能诊断对话** 系统。它把 SCADA/MES/ERP 等工业系统的数据汇聚到时序库与图数据库，通过统一的 MCP 工具层暴露给基于 Hermes 框架的对话智能体，最终在 React 前端上提供「看板监控 + 自然语言诊断」的一体化体验。

> 一句话定位：**让一线工程师用自然语言问「A-01 设备怎么了、该派什么工单、备什么件」，系统自动调工具、查图谱、给结论，而不是在十几个系统里翻报表。**

---

## 1. 它解决什么问题

制造业的痛点不是「没有数据」，而是「数据散、系统多、人看不过来」：

- 设备状态在 SCADA，工单在 MES，备件在 ERP，故障经验在老师傅脑子里、质检/能耗又是另一个系统。
- 出现异常时，工程师要在多个系统间手动拼信息，再靠经验判断根因——慢、且依赖个人能力。
- 知识（「A-01 振动超阈值通常是轴承问题，要换 P-003 备件」）没有被结构化沉淀，离职即流失。

本项目的设计哲学是 **「数据汇聚 → 图谱沉淀 → 工具暴露 → 对话收口」**：

1. **汇聚**：用 adapters 抽象层 + data-producer 把多源数据落到 TimescaleDB（时序）+ Neo4j（图谱）。
2. **沉淀**：设备-产线-报警码-故障模式-备件-症状构成知识图谱，并有「反馈闭环」让置信度自进化。
3. **暴露**：mcp-server 把数据库能力包装成标准化 MCP 工具，且把计数/分布**下推 SQL 预聚合**以防 LLM 幻觉。
4. **收口**：Hermes Agent 通过意图网关 + 工具白名单 + LOTO 安全护栏，把分散的能力收口成一个可信对话入口。

---

## 2. 技术栈

| 层 | 技术 |
|----|------|
| 前端 | React 19 + Vite + TypeScript + ECharts 6 + TailwindCSS 4 + React Router 7 |
| 后端 API | Python / FastAPI（backend、mfgbrain、hermes web adapter、mcp-server） |
| 智能体 | Hermes Agent 框架（CLI + 常驻运行时），OpenAI 兼容接口 |
| 时序库 | TimescaleDB 2 (PostgreSQL 15) + pgvector |
| 图库 | Neo4j 5.15（APOC 插件） |
| 缓存 | Redis 7（JWT 黑名单、事件缓存、WebSocket 报警通道） |
| 向量 | Qwen3-Embedding-0.6B（llama-cpp 本地推理，用于语义缓存） |
| 编排 | Docker Compose（单主机多容器，项目网络 `manufacturing-net`） |
| 可观测 | structlog 结构化日志 + `X-Trace-ID` 分布式追踪 + Langfuse trace |

---

## 3. 架构总览

```
数据接入: data-producer / mock_gen.generator / adapters(预留)
        │
        ▼
存储:   TimescaleDB(报警/工单/传感器时序)   Neo4j(设备-故障模式图谱)   Redis(缓存/WS)
        ▲                                  ▲
        │ (backend 同步事件)                │ (mfgbrain 图谱引擎)
        ▼                                  ▼
   backend(:8002 MES API)            mfgbrain(:8080)
        │                                  │
        └──── mcp-server(:8001, 直连DB) ←──┘
                    ▲
                    │ MCP 协议
              hermes-agent(:8650)
                    ▲
                    │ /api/hermes
               frontend(:3000, React+nginx)
```

**关键解耦点**：`backend`（实时 MES 数据）与 `mfgbrain`（图谱智能）是两个独立服务，通过 `POST /internal/sync-incident-to-graph` 单向同步事件，前端不直接耦合图谱。`mcp-server` 则**旁路 adapters 直连数据库**，是 Agent 统一的工具层。

---

## 4. 容器 / 服务清单

> 注意：所有容器名均带 `-dev` 后缀（compose 中 `container_name` 写死）。项目名空间默认取目录名 `6`。

| 容器名 | 端口(宿主) | 镜像/构建 | 作用 |
|--------|-----------|-----------|------|
| `neo4j-dev` | 7474 / 7687 | neo4j:5.15 | 知识图谱（设备-产线-故障模式-备件） |
| `timescaledb-dev` | 5432 | timescale/timescaledb:2-pg15 | 时序主库（报警/工单/传感器） |
| `redis-dev` | 6379 | redis:7-alpine | 缓存 + WebSocket 报警通道 |
| `data-producer-dev` | — | Dockerfile(target=producer) | 持续写入模拟增量数据 |
| `mcp-server-dev` | 8001 | Dockerfile(target=mcp) | 统一 MCP 工具服务（直连 TS+Neo4j） |
| `mfgbrain-dev` | 8080 | Dockerfile(target=mfgbrain) | 知识图谱引擎（保留供回退） |
| `backend-dev` | 8002 | Dockerfile(target=backend) | MES REST API |
| `embedding-dev` | 8651 | Dockerfile(target=embedding) | Qwen3-Embedding 向量服务 |
| `hermes-agent-dev` | 8650 | hermes-integration/Dockerfile | Hermes 对话智能体 |
| `frontend-dev` | 3000 | Dockerfile.frontend | React 前端（容器内 nginx 托管） |


---

## 5. 目录结构

```
.
├── docker-compose.dev.yml      # 编排（子网 172.27.0.0/16）
├── Dockerfile                  # 多阶段：backend/mcp/mfgbrain/producer/embedding 各 target
├── Dockerfile.frontend         # 前端：npm build + nginx
├── .env.example                # 环境变量模板（DB 密码固定 devpassword）
├── backend/                    # MES REST API（FastAPI，单文件 api.py 承载全部路由）
├── mfgbrain/                   # 知识图谱引擎（诊断/子图/反馈/语义缓存/评测）
├── mcp_server/                 # MCP 工具服务（tools/ 下各业务工具）
├── hermes/                     # Hermes web adapter + 运行时桥接 + 意图网关
├── hermes-integration/         # SOUL/AGENTS/MEMORY/USER.md、config.yaml、skills、hooks、plugins
├── adapters/                   # 外部工业系统接入抽象层（含 Mock 实现）
├── common/                     # 结构化日志 + 分布式追踪中间件
├── config/                     # 统一配置中心 AppSettings
├── frontend/                   # React 前端
├── mock_gen/                   # Mock 数据生成器 + data-producer
├── etl/                       # ETL 管道（真实数据清洗/导入预留）
├── scripts/                    # 初始化脚本（neo4j cypher、timescaledb sql、init_neo4j.py）
├── qwen_embedding_06/         # 本地 embedding 模型权重（必须存在）
└── docs/                      # 设计文档
```

---

## 6. 模块详解

### 6.1 backend —— MES REST API
入口 `backend/api.py`（`uvicorn backend.api:app`），无 `__main__.py`。它是一个**大单文件**（~22 个端点 + DB 连接池 + WebSocket + 安全头中间件），按业务域分组路由：设备、传感器趋势/异常、报警、工单、事件时间线、导出 CSV、认证、实时报警 WebSocket `/ws/alarms`。

- **数据访问**：psycopg2 同步连接池 + `run_in_threadpool` 包裹，避免阻塞事件循环。
- **缓存**：事件域走 Redis（分 key、SCAN 非阻塞失效），JWT 吊销黑名单也在 Redis。
- **图谱同步**：写入/更新工单后 `POST mfgbrain:8080/internal/sync-incident-to-graph`（fire-and-forget，失败仅 warning）。
- **安全**：JWT 对称/非对称可切换、jti 黑名单、`AUTH_DEV_BYPASS` 开发态匿名放行、CSP 等响应头。

> 设计取舍：单文件虽违背「按 router 拆分」的常规，但换来零路由注册样板；代价是可维护性下降（详见第 9 节缺陷）。

### 6.2 mfgbrain —— 知识图谱引擎
分层：`FastAPI(:8080) → Services(PatternMatcher/SubgraphExtractor/FeedbackLoop) → Repository(Cypher) → Neo4jClient`。核心能力：
- `pattern_matcher`：症状 Jaccard + 报警重合 + 先验置信度做故障模式匹配。
- `subgraph`：按 depth 抽取设备知识子图（json/cytoscape/vis 多格式）。
- `feedback`：EWMA 调置信度 + 冷模式衰减——图谱会随维修记录「自学习」。
- `semantic_cache/`：pgvector 语义缓存（需 embedding 服务）。

### 6.3 mcp_server —— 统一 MCP 工具层
基于 FastMCP 2.x，Streamable HTTP 监听 `/mcp`（端口 8001），`/health` 健康检查。这是 Agent 与数据库之间的**唯一工具边界**。

- **工具清单**（13 个类，8 个对外 `@mcp.tool`）：
  - MES 类：`query_equipment_status`、`get_equipment_overview`、`query_sensor_trend`、`query_alarm_history`、`query_workorders`、`create_workorder`、`query_spare_parts`、`analyze_quality`、`get_equipment_quality`、`generate_report`、`get_equipment_health`。
  - 图谱类：`query_fault_patterns`（症状+报警码诊断）、`get_equipment_subgraph`。
- **防幻觉设计（项目最值得学的点）**：把计数/分布/活动数全部**下推 SQL 预聚合**，以 `by_level_text`、`active_alarm_codes_text`、`pattern_ids` 等确定性文本字段浮到顶层，让 Agent 直接引用数字，避免 LLM 做算术/计数幻觉。
- **弹性**：`resilience.py` 熔断器（连续失败 5 次打开）+ 指数退避重试 + LRU 兜底缓存；三级缓存 L1 Redis → L2 语义缓存 → 守护缓存。写操作自动禁缓存并失效相关查询。
- **输出预算**：`truncate_to_budget`（`RESULT_CHAR_BUDGET=90000`）递归压缩 dict/list，且**强制附 `__truncated__` 引导注记**，专门规避 Hermes「单条结果 >100K 落盘」陷阱。
- **线程隔离**：同步 DB 驱动统一 `asyncio.to_thread`，否则阻塞事件循环导致超时永不触发。
- **与 adapters 关系**：已重构为**旁路 adapters 直连 db**（`tools/base.py` 明确不再依赖 adapter 层），是和 backend 并行的第二条数据通路。

### 6.4 hermes —— 对话智能体
`hermes/` 是 Hermes 框架的 Web 代理层（FastAPI，:8650，OpenAI 兼容 `/v1/chat/completions`）。两条执行路径：**常驻运行时优先**，CLI 子进程回退。

- **意图网关 `intent_gate`**：确定性规则拦截「未点名设备」的模糊意图，直接反问短路，**不启动模型、不调工具**——显著减少越界。
- **工具白名单 + MCP 聚合**：用「启用白名单」抑制越界工具（禁用 execute_code/read_file/terminal），以 `get_equipment_overview/health/quality` 等粗粒度聚合工具约束最小工具集。MCP 通过 `config.yaml` 的 `mcp_servers.manufacturing` 声明，运行时 `discover_mcp_tools()` 注册。
- **LOTO 安全护栏**：检测到 active critical 报警，强制在回复前置「停机/断电/挂牌」指令。
- **记忆子系统**：`config.yaml` 的 `memory:` 段开启后，把 `SOUL.md`(角色) + `AGENTS.md`(操作规范) + `USER.md`(用户画像,ro) + `MEMORY.md`(经验教训,rw 可写回) 在会话开始「冻结快照」注入 system prompt。`MEMORY.md` 挂载 rw，但要求仅追加文末以保留前缀缓存。
- **挂载策略**（`docker-compose.dev.yml`）：代码只读，配置只读，凭证 `auth.json` rw，记忆 `MEMORY.md` rw、其余 ro。

### 6.5 frontend —— React 前端
React 19 + Vite，生产态是纯静态产物 + 容器内 nginx 托管。路由：`/chat`(诊断对话)、`/equipment`(设备监控)、`/knowledge-graph`(图谱溯源/影响)、`/incidents`(事件中心)、`/workorders`(工单)、`/trends`(趋势分析)。

- **流式对话**：自研 `ChatContext`(useReducer) 全局状态；用 `fetch` + `ReadableStream` 手动解析 SSE 风格的 `event:/data:`，事件类型 `message/tool_call/tool_result/thinking/clarify_options/done`。`AbortController` 取消防旧请求覆盖。
- **ECharts 可视化**：
  - 趋势页**多 Y 轴模式**——不同量纲传感器动态生成左右交替的 value 轴 + LTTB 降采样，解决「温度/振动/电流被压扁」的工业时序通病。
  - 知识图谱页力导向布局，诊断模式高亮根因路径，`setOption(...,false)` 增量 diff 保留用户布局。
- **nginx 代理**（`frontend/nginx.conf`）：`/api/mes→backend:8002`、`/api/mfgbrain→mfgbrain:8080`、`/api/hermes→hermes-agent:8650`(read_timeout 600s)、`/ws→backend:8002`、`/mcp→mcp-server:8001`；SPA 回退 `try_files ... /index.html`；CSP/DENY 安全头。

### 6.6 数据 pipeline —— mock_gen / scripts / data-producer
- **`mock_gen.generator`**：一键生成可复现的关联 Mock 数据（传感器/报警/工单/生产/维修/质检/能耗），按因果链注入异常。参数：`--hours/--alarms/--workorders/--scenarios/--seed` 等；通过环境变量连 TimescaleDB，无密码时降级为仅落 JSON。
- **`scripts/init_neo4j.py`**：读取 `scripts/neo4j/01-init-graph.cypher`，按空行切分、分批经 HTTP API（`localhost:7474`）提交，先 `DETACH DELETE` 清空再建约束/节点/关系。仅依赖标准库。
- **`scripts/timescaledb/*.sql`**：容器首次启动挂到 `/docker-entrypoint-initdb.d` 自动执行——建表 + 转超表 + pgvector + 种子数据。`04-fix-tool-cache.sql` 修复语义缓存向量维度不一致。
- **`data-producer`**（= `mock_gen.producer`，daemon 模式）：持续写增量数据（每 60s），需先有存量数据才有意义。

---

## 7. 从零拉起（关键步骤）

### 1. 前置条件
- Docker Desktop（含 WSL2）、Node.js 22、Python 3.11（本地跑 `init_neo4j.py` 用，仅需标准库）。
- **必须**存在 `qwen_embedding_06/` 模型目录（compose 只读挂载进 `embedding-dev`，缺失即启动失败）。
- `embedding` 镜像的 `llama-cpp-python` 为源码编译，**首次构建很慢（10 分钟+）**，属正常。

### 2. 准备环境变量
```bash
cp .env.example .env
```
至少填 `MIMO_API_KEY JUDGE_API_KEY`（Hermes Agent 调大模型用）。Docker Compose 自动读取项目目录下的 `.env` 做 `${VAR}` 替换。

### 3. 清理可能的网络冲突（重要）
compose 子网 `172.27.0.0/16`。若本机残留同名旧网络会启动失败：
```bash
docker network ls
docker network rm <遗留网络名>
```

### 4. 构建并启动全部容器
```bash
docker compose -f docker-compose.dev.yml up -d --build
```
依赖与 healthcheck 已自动编排：`neo4j/timescaledb/redis` → `data-producer/mcp-server/mfgbrain/backend/embedding` → `hermes-agent` → `frontend`。

查看状态（等 `timescaledb-dev`/`neo4j-dev`/`mcp-server-dev` 变 `healthy`）：
```bash
docker ps --format "table {{.Names}}\t{{.Status}}"
```

### 5. 初始化数据（必须手动执行）
Neo4j 的 cypher 仅挂载、**不自动执行**；TimescaleDB 只建空表。

**(a) 灌入 Neo4j 图谱**（在**宿主机**运行，脚本走 `localhost:7474`）：
```bash
python scripts/init_neo4j.py
```

**(b) 灌入 TimescaleDB 业务数据**（在 `backend-dev` 容器内运行）：
```bash
docker exec backend-dev python -m mock_gen.generator --hours 24 --alarms 50 --workorders 20 --scenarios 3
# 想清空重灌：powershell -ExecutionPolicy Bypass -File scripts/reset-mock-alarms.ps1
```

### 6. 实时数据流（可选）
`data-producer-dev` 已随 `up` 启动；单独重启：
```bash
docker compose -f docker-compose.dev.yml restart data-producer
```

### 7. 访问验证
- 前端界面：**http://localhost:3000**
- 后端 API 文档：http://localhost:8002/docs
- MCP 健康检查：http://localhost:8001/health
- 智能体接口：http://localhost:8650/v1/chat/completions（前端经 /api/hermes 代理）
- Neo4j Browser：http://localhost:7474

---

## 8. 常用维护

- **前端改代码**：无需重建镜像。本地 `cd frontend && npm run build`，把 `dist/` 的 `index.html` + `assets/` 拷进 `frontend-dev` 容器 `/usr/share/nginx/html/`，再 `docker exec frontend-dev nginx -s reload`；浏览器加 `?nocache=时间戳` 强刷。
- **改 Hermes 配置**（`hermes-integration/config.yaml` 等）：`docker restart hermes-agent-dev`。注意 `./hermes` 代码挂载为只读，改代码需重建镜像。
- **跳过漫长 embedding 编译**：注释掉 compose 中的 `embedding-dev`/`hermes-agent-dev` 先起其余服务（会失去语义缓存与对话能力）。
- **日志**：统一 json-file 驱动，单文件上限 10m、保留 3 个。

---

## 9. 设计亮点

### 亮点
1. **防幻觉的 SQL 预聚合**：计数/分布下推数据库，Agent 直接引用数字，根治 LLM 算术幻觉。
2. **意图网关短路**：模糊意图不进模型，省钱且防越界。
3. **体积预算截断 + 防静默截断**：规避框架 100K 落盘陷阱。
4. **可观测性**：structlog + `X-Trace-ID` 跨服务串联；Langfuse 全链路 trace。
5. **图谱反馈闭环**：置信度随维修记录 EWMA 自进化。
6. **前端交互透明化**：把 Agent 的 thinking/MCP 调用/图谱查询分步可视化，工业诊断场景极实用。

---
重要命令
   
xiaomi 秘钥填写：
`.env`：JUDGE_API_KEY 和 MIMO_API_KEY 同时填上

**更改密钥**需重建容器：    
docker compose -f docker-compose.dev.yml up -d hermes-agent
    
查看更改秘钥生效：   
docker compose -f docker-compose.dev.yml exec hermes-agent env | findstr MIMO_API_KEY
   
日常启动（不会重建镜像）：
docker compose -p 6 -f docker-compose.dev.yml --profile full up -d
   
查看容器健康命令：
docker inspect --format '{{.Name}}: {{if .State.Health}}{{.State.Health.Status}}{{else}}no-healthcheck{{end}}' $(docker ps -aq)
或 docker ps

