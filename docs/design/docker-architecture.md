# Docker 容器化设计概述

> 适用系统：MfgBrain 智能制造诊断平台（开发/演示环境）。本文档聚焦**容器编排与镜像构建的设计哲学**——即「为什么这样排兵布阵」，而非逐行解释 YAML。
> 核心配置：`docker-compose.dev.yml`、`Dockerfile`（业务 Python 服务）、`Dockerfile.frontend`、`hermes-integration/Dockerfile`、`nginx.conf`。

---

## 1. 问题引入：这套编排解决了什么

MfgBrain 不是单体的 Web 应用，而是由**多类异构服务**拼成的系统：图数据库（Neo4j）、时序库（TimescaleDB/PostgreSQL）、缓存（Redis）、数据模拟器、MCP 工具网关、MES REST API、知识图谱 API、本地 Embedding 模型、Hermes 智能体。裸机部署会遇到三个典型痛点：

- **依赖地狱**：Neo4j 要 JVM、TimescaleDB 要 PG 扩展、Embedding 要 llama.cpp 编译链、Python 服务要各自的依赖版本——混装一台机器必然冲突。
- **启动顺序**：数据库没起来，上层服务连接即崩；需要「先数据层、后业务层」的编排。
- **环境漂移**：「我机器上能跑」——容器把 OS、依赖、配置一次性固化。

Docker Compose 在这里充当**本地编排器**：一条 `docker compose -f docker-compose.dev.yml up -d` 拉起整张拓扑，且自带健康检查门控与自愈。

---

## 2. 系统全景

```mermaid
graph TB
    subgraph Net["manufacturing-net (bridge 172.27.0.0/16)"]
        direction LR
        FE[frontend-dev<br/>nginx:1.27-alpine :3000]
        BE[backend-dev<br/>MES REST :8002]
        MCP[mcp-server-dev<br/>MCP :8001]
        MFB[mfgbrain-dev<br/>图谱 API :8080]
        HER[hermes-agent-dev<br/>智能体 :8650]
        DP[data-producer-dev]
        EMB[embedding-dev<br/>Qwen3-Embedding :8651]
        NEO[(neo4j-dev<br/>图库 :7687)]
        TS[(timescaledb-dev<br/>时序库 :5432)]
        RD[(redis-dev<br/>缓存 :6379)]
    end
    FE -->|反向代理| BE
    FE -->|反向代理| MCP
    MCP --> NEO & TS & RD
    BE --> TS & RD
    MFB --> NEO
    HER -->|MCP_SERVER_URL| MCP
    HER -->|host.docker.internal| EMB
    MCP -->|host.docker.internal| EMB
    DP --> TS
    HER -.->|记忆持久化| HERD[(hermes_data)]
    NEO -.-> ND[(neo4j_data)] & NL[(neo4j_logs)]
    TS -.-> TD[(timescale_data)]
    RD -.-> RDV[(redis_data)]
```

设计要点：**所有容器挂在同一张用户自定义 bridge 网络 `manufacturing-net` 上**，容器间靠**服务名做 DNS 解析**（`neo4j`、`timescaledb`、`mcp-server` 即主机名），无需硬编码 IP。对外只暴露真正需要本地访问的端口（如 `127.0.0.1:3000` 给浏览器），容器间通信走内网。

---

## 3. 镜像构建：一个 Dockerfile 多个 target

业务 Python 服务（backend / mcp / mfgbrain / producer / embedding）**共用同一个 `Dockerfile`，靠 `build.target` 切成不同镜像**：

```mermaid
graph TB
    base["base (python:3.11-slim)<br/>清华源 + libpq + requirements-base<br/>non-root appuser:1001"] --> be[backend target]
    base --> mcp["mcp target<br/>+ fastmcp"]
    base --> mfb["mfgbrain target<br/>+ jieba"]
    base --> dp[producer target<br/>+ procps]
    base --> emb["embedding-builder (cmake/gcc)<br/>编译 llama-cpp-python 0.3.31"]
    emb --> embrun["embedding run (纯净 slim)"]
```

设计动机：

- **共享 base 层 = 省时省盘**。apt 换清华源、`requirements-base` 安装、创建 `appuser` 只做一次；各 target 在其上叠加独有依赖（如 MCP 装 `fastmcp`、MfgBrain 装 `jieba`）。改一个服务的代码不会让 base 层失效。
- **独立 Dockerfile 留两个例外**：`Dockerfile.frontend`（Node 构建 + nginx 宿主，技术栈完全不同）和 `hermes-integration/Dockerfile`（要装 Hermes Agent CLI、uv、anthropic provider，依赖集差异大）。硬塞进同一个文件反而难维护。
- **Embedding 用独立 builder 阶段剥离编译链**：`cmake/gcc/g++` 只在 `embedding-builder` 出现，运行时镜像回到纯净 `slim`，避免把 GB 级编译器带进生产镜像。注释里记录了两个血泪 BUGFIX：`0.2.90` 的 llama.cpp 不认 Qwen3 架构（`unknown model architecture: 'qwen3'`），且预编译 wheel 是 musl 链接、glibc 的 slim 缺 `libc.musl`——故升级到 `0.3.31` 并源码编译。

---

## 4. 开发态热更新：bind mount 而非重新构建

这是本编排**最实用的设计取舍**。看 `mcp-server` / `hermes-agent` / `backend` / `mfgbrain` 的配置：源码通过 bind mount 挂进容器且**只读**，

```yaml
volumes:
  - ./mcp_server:/app/mcp_server:ro
  - ./backend:/app/backend:ro
  - ./mfgbrain:/app/mfgbrain:ro
  - ./config:/app/config:ro
```

含义：代码改了**不用重建镜像**，只需 `docker restart <容器>` 即生效（Python 重新 import）。这把「改一行逻辑」的反馈循环从「分钟级构建」压到「秒级重启」。

- **为什么只读（`:ro`）**：防止容器内运行时意外改写宿主机源码；MCP 输出压缩等修 bug 只需重启容器重加载。
- **为什么前端例外**：前端是编译型（Vite 产出 `dist/`），`Dockerfile.frontend` 把构建产物烤进 nginx 镜像。但仍支持「宿主 `npm run build` → `docker cp` dist 进容器 → `nginx -s reload`」的免重建热更（见前端设计文档）。
- **代价**：这是 **dev 配置**，不是生产形态。生产应把代码 `COPY` 进镜像（不可变、可复现），而非 bind mount。

---

## 5. 启动编排：健康检查门控的级联启动

```mermaid
sequenceDiagram
    participant DB as 数据层(Neo4j/TS/Redis)
    participant DP as data-producer
    participant APP as 业务层(MCP/Backend/MfgBrain)
    participant FE as frontend(nginx)
    participant HER as hermes-agent
    DB->>DB: healthcheck 转 healthy
    DP->>DB: depends_on healthy 后启动
    APP->>DB: depends_on healthy 后启动
    MCP->>APP: depends_on healthy
    FE->>BE: depends_on healthy
    FE->>MCP: depends_on service_started
    HER->>MCP: depends_on healthy
```

关键机制：

- **`depends_on: { condition: service_healthy }`**——数据层不「healthy」上层绝不启动，避免经典的「连接被拒→启动即崩」。每个服务都配 `healthcheck`（curl/wget/pg_isready/urlopen 探活）。
- **`restart: always`**——容器异常退出（如 Neo4j entrypoint PID 冲突）自动拉起，配合 healthcheck 形成自愈。注释里记录了 2026-06-17 因缺重启策略导致容器停在 `stopped` 的事故。
- **前端对 MCP 用 `service_started` 而非 `healthy`**——nginx 只托管静态页，不等 MCP 完全健康也能先起，由浏览器侧异步重试。

---

## 6. 安全与资源治理

编排里埋了大量「不起眼但重要」的治理项：

- **日志轮转**（`x-logging` 锚点）：所有服务统一 `json-file` 驱动，`max-size: 10m / max-file: 3`，防止容器日志把宿主机磁盘写满。
- **资源限额**：每个服务 `mem_limit` + `cpus`（Neo4j 4g/2核、Embedding 3g/2核跑 Qwen 模型、Redis 512m）。防止单服务吃光资源拖垮全局。
- **Redis 加固**：`requirepass` + `maxmemory 256mb allkeys-lru` + **重命名危险命令**（`FLUSHALL/FLUSHDB/DEBUG/CONFIG` 置空），即使被入侵也清不了库。
- **端口收敛**：除前端 3000 等必要端口外，数据库端口绑 `127.0.0.1`，不直接暴露公网。
- **non-root 运行**：Python 镜像创建 `appuser`（uid 1001）并以之运行，降低容器逃逸危害面。
- **nginx 安全头**：`nginx.conf` 配 `Content-Security-Policy`，并对 `/api`、`/ws`、`/mcp` 关缓冲（`X-Accel-Buffering: no`、`proxy_buffering off`、长 `proxy_read_timeout`）以放行 SSE/WebSocket 流式。

---

## 7. 跨容器宿主访问：`host.docker.internal`

Hermes 与 MCP 访问 Embedding 服务用的是 `http://host.docker.internal:8651`，而非 `embedding:8651`。原因：通过 `extra_hosts: host.docker.internal:host-gateway` 把宿主网关注入容器，使容器能访问「发布在宿主端口上的服务」。这是一种从容器的视角回环到宿主网络的方式，常用于访问宿主机上未进网络的外部进程；本项目用它访问同栈但端口发布到宿主的 Embedding 容器。

---

## 8. 设计哲学与评价

**贯穿全局的两条主线**：

1. **约定优于配置 + 单一编排入口**——一个 compose 文件描述整张拓扑，服务名即 DNS、依赖即顺序、卷即持久化，新人一条命令起全盘。
2. **dev 优先的迭代速度**——bind mount 热更 + 共享 base 层 + 免重建前端热更，把「改代码→看效果」的摩擦降到最低。代价是牺牲了生产不可变性，需在 `docker-compose.prod.yml` 收口。

**与业界实践的对照与差距**：

| 设计点 | 本项目的做法 | 业界更优实践 | 评价 |
|--------|-------------|-------------|------|
| 配置分离 | dev/prod 共用一份思路，prod 待补全 | 12-factor：env 全外置、compose 拆分 | dev 够用，prod 需补 `docker-compose.prod.yml` |
| 镜像 | 单 Dockerfile 多 target | 亦可用 per-service Dockerfile | 当前更省层，可接受 |
| 热更 | bind mount + restart | dev 容器可用 volume；生产应 bake | 正确的 dev 取舍 |
| 密钥 | 密码明文写 compose / `.env` | Docker secrets / Vault | 内部演示可接受，上线前须改 |
| 启动编排 | depends_on healthy | K8s readinessGate + init job | Compose 场景已足够 |

**如果重新设计**：① 把 `.env` 里的明文密码迁移到 `docker secret` 或外部密钥管理；② 补 `docker-compose.prod.yml`，把 bind mount 改为 `COPY` 进镜像；③ 为 `data-producer` 这类常驻任务加 `--restart on-failure` 而非 `always`，避免「必然失败却无限重启」刷日志。

---

## 9. 一句话启动

```bash
# 开发环境一键拉起（deploy.sh 亦走此路径）
docker compose -f docker-compose.dev.yml up -d --wait
# 前端改完免重建：宿主 build → docker cp dist → nginx -s reload
```

> 编排文件里大量 `BUGFIX` 注释（GDS 插件超时、Neo4j init 只读挂载 chown 失败、子网冲突 `172.27.0.0/16`、Embedding musl 链接失败）本身就是一份「踩坑档案」，比 README 更真实地记录了设计演进。
