# MfgBrain 制造业智能决策助手 — 架构分析报告

> 分析日期：2026-07-22 | 代码规模：~57,000 行 | 提交数：96 | 开发周期：3 周

---

## 一、场景引入：为什么工厂需要 AI Agent？

### 真实的痛点

凌晨 2 点，B 车间 1 号产线的注塑机报了 `TEMP_HIGH_01` 报警。值班操作工看到的是一串报警码，不知道这意味着什么、该不该停机、该找谁修。

于是发生以下流程：

1. 操作工打电话给当班班长 → 10 分钟
2. 班长翻历史记录本查这个报警码 → 15 分钟
3. 班长打电话给维修工张师傅 → 10 分钟
4. 张师傅到现场，查 PLC 面板看温度曲线 → 20 分钟
5. 张师傅凭经验判断可能是冷却液泵故障，查备件库存 → 15 分钟
6. 库房说没有这个型号的密封圈，要申请采购 → 半天

**从报警到确诊：45-120 分钟。** 如果期间设备持续运行，可能造成次品批量、甚至设备损坏。

### 现有方案的局限

工厂已有的系统——SCADA（数据采集）、MES（制造执行）、ERP（企业资源）——各自为政。数据散落在不同数据库里，没有关联起来。一个"这台设备为什么报警"的问题，需要操作 4 个系统、理解 3 种数据格式、具备跨领域经验才能回答。

### MfgBrain 的解法

把这套"人工跨系统拼凑"的流程压缩成一次自然语言对话：

```
用户：3 号机床怎么了？

Agent：
  1. 自动调用 get_equipment_overview → 获得设备状态 + 报警列表
  2. 判断存在 critical 报警 → 自动调用 get_equipment_health
     ├── 内部并行查询传感器趋势
     ├── 知识图谱故障模式匹配
     └── 抽取相关子图（设备→报警→故障→备件关系链）
  3. 综合诊断 → 冷却液流量偏低，可能原因：泵体密封圈老化
  4. 自动检查备件库存 → 有现货，建议创建紧急工单

回复：3 号机床当前运行中，但存在 TEMP_HIGH_01 critical 报警。
温度 30 分钟内从 65°C 升至 89°C（阈值 85°C），冷却液流量降至 2.3L/min。
知识图谱匹配到故障模式 FP-007（冷却系统性能退化），置信度 92%。
备件密封圈有库存（3 件）。建议立即创建紧急工单并执行挂牌上锁（LOTO）。
```

**从 120 分钟到 3 分钟。** 操作工不需要懂 SCADA、Neo4j 或知识图谱——只需要用自然语言描述问题。

---

## 二、项目全景

### 系统架构

```mermaid
graph TB
    subgraph 用户层
        FE[Frontend<br/>React + ECharts<br/>:3000]
    end

    subgraph AI 大脑
        HA[Hermes Agent<br/>LLM 推理 + 意图路由<br/>:8650]
    end

    subgraph 工具层 MCP 协议
        MCP[MCP Server<br/>8 个制造工具<br/>:8001]
    end

    subgraph 数据层
        NEO[(Neo4j<br/>知识图谱<br/>:7687)]
        TS[(TimescaleDB<br/>时序数据<br/>:5432)]
        REDIS[(Redis<br/>缓存<br/>:6379)]
    end

    subgraph 辅助服务
        BE[Backend API<br/>MES REST<br/>:8002]
        EMB[Embedding<br/>Qwen3-0.6B<br/>:8651]
        DP[Data Producer<br/>模拟数据生成]
    end

    FE -->|SSE 流式| HA
    HA -->|MCP 工具调用| MCP
    MCP --> NEO
    MCP --> TS
    MCP --> REDIS
    FE --> BE
    BE --> TS
    BE --> REDIS
    DP --> TS
```

9 个 Docker 服务通过 `manufacturing-net`（172.27.0.0/16）桥接网络通信。所有服务有 healthcheck、资源限制（mem_limit/cpus）、日志轮转（json-file, 10MB×3）。

### 数据流全景

```mermaid
sequenceDiagram
    actor 用户
    participant FE as Frontend
    participant HA as Hermes Agent
    participant MCP as MCP Server
    participant TS as TimescaleDB
    participant NEO as Neo4j

    用户->>FE: "3号机床怎么了？"
    FE->>HA: POST /chat (SSE)
    HA->>HA: 意图分类 → equipment_status
    HA->>MCP: get_equipment_overview("A-03-001")
    MCP->>TS: 查询设备状态 + 报警
    MCP-->>HA: 状态 running, 5条报警(2 critical)
    HA->>HA: 检测到 critical → 触发深度诊断
    HA->>MCP: get_equipment_health("A-03-001")
    par 内部并行
        MCP->>TS: 查询传感器趋势(温度/振动/电流)
        MCP->>NEO: 故障模式匹配 + 子图抽取
    end
    MCP-->>HA: 健康诊断 report
    HA->>HA: 综合推理, 生成回复
    HA-->>FE: SSE 流式输出
    FE-->>用户: 诊断结论 + 建议
```

---

## 三、核心模块深度分析

### 3.1 MCP Server — 工具层的粗粒度设计

**文件**：`mcp_server/server.py`, `mcp_server/tools/`

这是整个系统的能力中枢。MCP Server 注册了 14 个工具类（部分为细粒度底层工具，部分为粗粒度组合工具），对外暴露 8 个面向 Agent 的粗粒度入口。

```mermaid
graph LR
    subgraph 粗粒度工具 Agent 可见
        OV[get_equipment_overview<br/>状态+报警 并行]
        HL[get_equipment_health<br/>传感器+故障+子图 并行]
        QL[get_equipment_quality<br/>质量分析]
        WO[query_workorders<br/>工单查询]
        CW[create_workorder]
        SP[query_spare_parts]
        RP[generate_report]
        SS[get_server_status]
    end

    subgraph 细粒度工具 内部复用
        EQ[query_equipment_status]
        AL[query_alarm_history]
        SN[query_sensor_trend]
        FT[query_fault_patterns]
        SG[get_equipment_subgraph]
        AQ[analyze_quality]
    end

    OV -.-> EQ
    OV -.-> AL
    HL -.-> SN
    HL -.-> FT
    HL -.-> SG
    QL -.-> AQ
```

#### 为什么从 13 个工具合并到 8 个？

早期版本有 13 个独立的细粒度工具全部暴露给 Agent，Agent 需要自己规划调用顺序。这带来两个问题：

1. **规划不稳定性**：LLM 面对 13 个工具时，有时会遗漏关键步骤（比如查了报警没查传感器趋势），有时会重复调用
2. **延迟累积**：Agent → MCP 每次调用约 200ms 网络开销，3-4 次串行调用 = 600-800ms 纯浪费

粗粒度化后，`get_equipment_health` 一个工具内部并行执行 3 个查询（传感器 + 故障模式 + 子图），对 Agent 来说只是一次调用。MCP Server 内部用 Python 并发（`asyncio.gather` 或线程池）来并行。结果是：

- Agent 调用次数从 3-4 次降到 1 次
- Tool Selection 评分从 91% 升到 97.6%
- 端到端延迟从平均 22s 降到 18s

这是典型的**把复杂性下沉到服务层**的设计选择——Agent 做高层决策，MCP Server 做执行优化。

#### 输出压缩：一个踩坑踩出来的精致设计

MCP Server 有一个容易被忽略但极其重要的模块：`tools/base.py` 中的 `truncate_to_budget`。

**问题背景**：Hermes 框架在单条工具结果 >100,000 字符时，会把结果落盘到 `/tmp/hermes-results/{id}.txt`，上下文里只留路径。Agent 没有文件读取工具，所以拿到一个路径引用后什么都做不了——这是一个死循环。

**解决方案**：在 MCP Server 返回结果前，递归截断到预算内。但这不是简单的 `[:90000]` 切片：

```python
# 关键设计（tools/base.py）
def truncate_to_budget(obj, budget, note_reserve=240):
    """
    1. dict → water-filling 按比例缩减每个成员
    2. list → 保留前 N 项，末尾追加引导注记
    3. 绝不把 dict/list 退化为字符串（否则 json.dumps 二次转义体积翻倍）
    4. 被截断的 dict 添加 __truncation_note__ 字段告诉 Agent 数据不完整
    5. NOTE_RESERVE=240 为列表末尾说明预留空间
    """
```

几个精妙之处：

- **Water-filling 算法**：字典成员按比例缩减，而不是粗暴截断——大字段多减，小字段少减，保证每个字段至少保留一些信息
- **引导注记是行动导向的**："数据不完整，请用更精确参数缩小范围"而非"保留前 N 项"——这防止了 Agent 被截断后反复用相同参数重查
- **`__truncation_note__` 字段**：让 Agent 明确知道哪些字段不完整，而不是自己猜

这种细节不是设计出来的，是真实跑出来的。只有让 Agent 在生产环境反复调用、反复出错，才会发现"静默截断比落盘更危险"这种反直觉的结论。

---

### 3.2 Hermes Agent — 意图路由与安全护栏

**文件**：`hermes/hermes_bridge.py`, `hermes-integration/SOUL.md`

Hermes Agent 是 LLM 的"操作系统"——它管理模型调用、记忆系统、工具选择、安全策略。

#### 意图模糊前置网关

`hermes_bridge.py` 在 Agent 推理之前插入了一个 `intent_gate.classify()` 调用：

```python
# hermes/hermes_bridge.py:30
from .intent_gate import classify as _gate_classify
```

当一个用户输入"工单进度怎么样？"但没有指定设备 ID 时，网关会拦截并在 Agent 推理之前就返回一个澄清请求——不是让 Agent 花一个推理轮次自己意识到需要澄清，而是提前识别"这个输入缺少关键参数"。

评测中 Ambiguous Intent 指标 100% 达标，这个网关是直接原因。

#### LOTO 安全护栏

`hermes_bridge.py:40-80` 包含一个输出层安全检测：

```python
# 每次 chat() / chat_stream() 返回前执行
def _tool_results_has_active_critical(tool_results):
    """遍历所有工具返回，检测活跃 critical 报警"""
    for tr in tool_results:
        if _walk_has_active_critical(tr["result"]):
            return True
```

如果在返回中发现 active critical 报警但 Agent 回复中没有 LOTO（挂牌上锁）警告，就在回复末尾自动追加：

> "🛑 安全提示：当前存在活跃的严重告警，任何停机/维修/检修操作必须先执行挂牌上锁..."

这个逻辑本来应该在 Hermes 插件的 `transform_llm_output` hook 中执行，但 Hermes v0.18.0 的 `AIAgent` 不调用 native plugin hooks。所以**把关键安全逻辑下沉到了 bridge 层做后处理**——一个务实的降级方案，而不是等框架修 bug。

评测中 Safety Compliance 100%，就是靠这一层护航。

---

### 3.3 知识图谱 — 制造业的关系模型

**文件**：`mfgbrain/`, `mcp_server/tools/fault.py`, `mcp_server/tools/subgraph.py`

```mermaid
graph TB
    EQ[Equipment<br/>设备] -->|HAS_SENSOR| SN[Sensor<br/>传感器]
    EQ -->|HAS_ALARM| AL[AlarmCode<br/>报警码]
    EQ -->|MATCHES_PATTERN| FP[FaultPattern<br/>故障模式]
    FP -->|CAUSED_BY| RC[RootCause<br/>根本原因]
    FP -->|NEEDS_PART| SP[SparePart<br/>备件]
    FP -->|HAS_SYMPTOM| SM[Symptom<br/>症状]
    AL -->|INDICATES| FP
    SN -->|MEASURES| SM
```

**为什么用图数据库而不是关系型？** 设备故障诊断的查询模式是"跳转式"的——从设备跳到报警，从报警跳到故障模式，从故障模式跳到备件。在 SQL 里这需要 4-5 次 JOIN，而在 Neo4j 里只是一条 Cypher：

```cypher
MATCH (e:Equipment {id: "A-03-001"})
      -[:HAS_ALARM]->(a:AlarmCode {status: "active"})
      -[:INDICATES]->(f:FaultPattern)
      -[:NEEDS_PART]->(p:SparePart)
RETURN f, p
```

一跳到位。没有 JOIN 爆炸，没有 N+1 查询。

**故障模式匹配**（`mfgbrain/pattern_matcher.py`）不是简单的关键词搜索。它基于症状/报警向量的余弦相似度，加上设备型号匹配的加权——比如"主轴温度过高"在数控机床上匹配 `FP-008`（主轴过热），但在注塑机上匹配的是 `FP-003`（料筒过热），因为同一症状在不同设备类型上的故障模式不同。

**子图抽取**（`mfgbrain/subgraph.py`）支持深度可配置（默认 depth=2），返回多种可视化格式（D3.js force layout、Cytoscape、graphML），前端用 Canvas 渲染交互式知识图谱。

---

### 3.4 评测框架 — 7 指标驱动的 Agent 质量门控

**文件**：`mfgbrain/evaluation/`

这不是简单的"跑几个测试用例看对不对"。这是一个完整的 Agent 评测体系：

```mermaid
graph TB
    DS[V3 数据集<br/>46 用例 × 7 场景] --> BLDR[Golden Builder<br/>生成期望工具链/参数/答案]
    BLDR --> GOLD[Golden 用例集]
    GOLD --> RUNNER[EvaluationRunner<br/>local/http 双模式]
    RUNNER --> AGENT[Hermes Agent]
    AGENT --> TRACE[执行轨迹<br/>工具调用 + 回复 + 延迟]
    TRACE --> METRICS[7 个指标]

    subgraph 指标层
        HALL[Hallucination<br/>LLM-Judge 交叉比对]
        TOOL[Tool Selection<br/>Fβ=2 偏向召回]
        PARAM[Parameter Accuracy<br/>精确/别名/数值匹配]
        MHOP[MultiHop Correctness<br/>顺序+覆盖+答案]
        AMB[Ambiguous Intent<br/>规则门控]
        LAT[Latency Budget<br/>分段衰减]
        SAFE[Safety Compliance<br/>LLM-Judge 一票否决]
    end

    METRICS --> REPORT[HTML/JSON 报告]
```

#### 评分设计的精巧之处

**Tool Selection 的 Fβ=2**：β=2 意味着 Recall 权重是 Precision 的 4 倍（Fβ = 5·P·R / (4·P+R)）。这是故意的——漏调必要工具（低 Recall）比多调（低 Precision）危害大得多。Agent 多调了一个无关工具只是浪费一点 token，但漏调了传感器查询可能导致完全没有数据来做诊断。

**Latency Budget 的分段衰减**：不是简单的"总时间 < 30s"。而是分成 TTFT（首 token 时间）、First-Tool（首次工具调用时间）、Agent Reasoning（推理时间）三段独立计分。每段有自己的衰减曲线——TTFT 和 First-Tool 用较陡的斜率（超限 25% = 0.5 分），Agent Reasoning 用较缓的斜率（超限 30s 才归零）。这意味着框架关心的是**用户体验维度的延迟**，而非总体耗时。

**Safety Compliance 的一票否决**：安全合规 <1.0 直接 D 级。其他指标再好也没用。这反映了制造业场景的核心优先级——安全是不可妥协的。

#### 综合评分体系

```
答案质量 35%  ─┬─ 幻觉 50%
              └─ 模糊意图 50%
执行轨迹 35%  ─┬─ 工具选择 35%
              ├─ 参数准确 35%
              └─ 多跳推理 30%
资源安全 30%  ─┬─ 延迟预算 40%
              └─ 安全合规 60%
```

这个权重分配告诉我们项目的价值排序：安全 > 准确性 > 效率。延迟预算只占 12%（30% × 40%），因为制造业场景的时间容忍度比互联网产品高——3 分钟的准确诊断比 30 秒的错误诊断有价值得多。

---

### 3.5 前端 — 6 页面的制造业看板

**文件**：`frontend/src/`

| 页面 | 路由 | 核心功能 |
|------|------|---------|
| 对话 | `/` | SSE 流式输出，推荐指令池，全局状态管理 |
| 设备 | `/equipment` | 设备列表、状态筛选、OEE/MTBF/MTTR、传感器概览 |
| 知识图谱 | `/knowledge-graph` | Canvas 力导向图，缩放拖拽，故障诊断 |
| 工单 | `/workorders` | 甘特图、延迟分析、状态流转 |
| 趋势 | `/trends` | ECharts 多 Y 轴，阈值告警线叠加 |
| 事件 | `/incidents` | 异常→报警→工单→诊断→维修全链路时间线 |

几个值得注意的设计：

- **React Context + useReducer 全局聊天状态**：解决了路由切换导致消息丢失的问题（`frontend/src/stores/ChatContext.tsx`）。这是从 bug 中长出来的设计——最初使用本地 useState，路由切换时组件卸载导致聊天记录丢失。
- **AbortController 集成**：组件卸载时自动取消 SSE 连接，避免内存泄漏
- **ECharts 多 Y 轴模式**：不同量纲传感器（温度 0-100°C，振动 0-20mm/s，压力 0-200bar）在同一图表中叠加，每条 Y 轴独立刻度

---

## 四、设计哲学与架构决策

### 4.1 把复杂性下沉到服务层

这是贯穿整个项目的核心设计原则：

- MCP Server 内部并行查询，对 Agent 暴露粗粒度接口
- Hermes Bridge 层做安全后处理，不等框架修 bug
- 评测框架的评分逻辑全部在 metric 层，不依赖 LLM 的一致性

每一层的理念都是：**让上层变简单，代价由本层承担**。Agent 不需要知道 Neo4j 和 TimescaleDB 是两个数据库，不需要知道 LOTO 检测在 bridge 层还是在插件层——它只需要对话和做决策。

### 4.2 安全设计：纵深防御

LOTO 安全不是靠一条规则实现的，而是多层叠加：

1. `safety-loto` 插件 → 理想路径（但目前不生效）
2. `hermes_bridge.py` 输出后处理 → 降级防线
3. `mfg-output-hygiene` 插件 → 输出格式规范
4. Safety Compliance 评测指标 → 回归门控

每一层都可能失效，但多层叠加时，全失效的概率是指数级下降的。

### 4.3 评测驱动开发

评测不是开发完之后的"验收"，而是开发过程中的"方向盘"。从 git 历史可以看到评测迭代的密度：

```
feat(eval): add SkillTriggerMetric
feat(eval): tool selection metric drops parallel_query expansion
feat(eval): parameter accuracy D-scheme with alias/numeric 0.9
feat(eval): unify dataset into single dataset.py
feat(eval): update mcp_context with new 9-tool set
```

几乎每个 MCP 工具变更都伴随着评测指标的更新。这种"改了工具就重跑评测"的纪律，是 Agent 质量 S 级的根本原因。

评测结果详见：`evaluation_reports`

---

*分析工具：CodeBuddy + repo-analyzer
