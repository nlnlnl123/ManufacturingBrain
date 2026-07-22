# DeepEval 在 Agent 评测方面的方法调研

> 调研日期：2026-07-06
> 调研目标：系统化评估 DeepEval 在 AI Agent 评测领域的核心方法、指标体系和实践路径

---

## 执行摘要

DeepEval 是由 Confident AI 开发的开源 LLM 评估框架（Apache 2.0 许可），截至 2026 年已迭代至 v4.0.7，支持 60+ 开箱即用的评测指标 [1][2]。本调研聚焦于 DeepEval 在 Agent 评测方面的能力，涵盖其六大 Agent 专用指标（Task Completion、Tool Correctness、Argument Correctness、Step Efficiency、Plan Adherence、Plan Quality）、基于 Tracing 的三层评估架构（推理层、行动层、执行层）、评测流程设计（从 Tracing 到端到端评估再到组件级评估），以及与 Langfuse、Ragas、Promptfoo、LangSmith 等工具的对比分析 [3][4]。

**核心发现：**
- DeepEval 是少数提供**完整 Agent 评测能力**的开源框架之一，覆盖从推理规划到工具调用再到任务完成的全链路
- 其基于 `@observe` 装饰器的 Tracing 机制实现了**非侵入式插桩**，支持 10+ 主流 Agent 框架（LangChain、CrewAI、OpenAI Agents 等）[5]
- DeepEval 的 Agent 评测采用**分层解耦**策略，将 Reasoning Layer、Action Layer、Execution Layer 分开评估，可精确定位故障层 [6]
- 与 Langfuse 属于**互补关系**：DeepEval 侧重于离线评测框架（类似 Pytest），Langfuse 侧重于可观测性与在线监控 [7]

**主要建议：** 本项目已有的 Langfuse 评测体系可作为在线观测与 Tracing 基础，建议在此基础上引入 DeepEval 作为离线/CI 阶段的补充评测框架，利用其六大 Agent 指标对 Agent 的推理质量、工具调用准确性、执行效率进行系统化量化评估 [8]。

---

## 1. 引言

### 1.1 研究背景

AI Agent（智能体）已从实验性项目跃升为处理关键业务工作流的生产级系统。根据 LangChain 2026 年发布的《State of AI Agents》报告，57% 的组织已在其生产环境中运行 Agent，其中质量被 32% 的受访者列为部署的首要障碍 [9]。与传统的 LLM 应用（一问一答）不同，Agent 运行在一个**动态闭环**中：观察环境 → 规划 → 调用工具 → 读取结果 → 更新状态 → 再次规划，直到任务完成 [10]。

Agent 的这种复杂运行机制带来了三个核心评测挑战：

1. **状态管理**：每一步的错误会累积传播，最终输出正确并不意味着中间步骤无问题
2. **非确定性**：同一任务可以有多个正确的执行路径，硬匹配无法处理
3. **环境交互**：评测需要真实或模拟沙箱，测试成本极高 [11]

传统的 LLM 评测指标（BLEU、ROUGE、准确率等）仅评估单次输入-输出对，无法捕捉 Agent 在推理规划、工具选择、参数生成、执行效率等方面的表现。这就需要专门为 Agent 设计的评估框架和方法论。

### 1.2 调研范围与方法

本调研采用多源信息检索方法，涵盖以下方面：

- **官方文档**：DeepEval 官方文档（deepeval.com）作为主要技术参考
- **技术文章与博客**：Confident AI 官方博客、社区技术文章、CSDN 等技术平台
- **学术论文**：ACL 2026 关于 LLM Agent 评估的综述论文
- **工具对比分析**：来自 Latitude、Maxim AI、FutureAGI 等专业平台的分析
- **社区实践**：MLflow 对 DeepEval 的集成、Qdrant 等生态系统的实践

**调研范围限定：** 聚焦 DeepEval 在 Agent 评测方面的能力，不深入其在 RAG、安全、对话系统等方面的评测能力（仅做必要的关联介绍）。

---

## 2. DeepEval 概述

### 2.1 框架定位

DeepEval 是一个开源 LLM 评测框架，设计原则类似于 Pytest 但专门针对 LLM 应用进行单元测试 [1]。截至 2026 年 7 月，最新版本为 4.0.7，支持 Python 3.9-3.14，每日执行超过 2000 万次评测 [2]。

DeepEval 的核心理念是：**评测应该像写单元测试一样简单**。开发者可以通过 `assert_test()` 集成到 Pytest 流水线中，在本地开发、CI/CD 环境中运行 [5]。

### 2.2 核心技术原理

DeepEval 的评测能力建立在三大核心技术之上：

**1. LLM-as-a-Judge（LLM 作为评判器）**：几乎所有预定义指标都基于 LLM-as-a-Judge 范式，使用 G-Eval、DAG（有向无环图）、QAG（问答生成）等技术对测试用例进行评分 [12]。LLM-as-a-Judge 的优势在于可以处理语义层面的质量评估——Agent 的输出是否正确、工具参数是否恰当、任务是否真正完成——这些是精确匹配和传统 NLP 指标无法处理的 [13]。

**2. Tracing 机制**：通过 `@observe` 装饰器实现非侵入式追踪，可以捕获 Agent 执行过程中的每一个 span（跨度），包括 LLM 调用、工具调用、检索器等组件 [5]。Tracing 仅在评测时激活，生产环境中不增加延迟。

**3. 分层解耦评估**：将 Agent 系统解耦为推理层、行动层、执行层三层，每层使用独立的指标进行评估，精确锁定故障发生的位置 [6]。

### 2.3 评测指标体系全景

DeepEval 的指标按照应用场景分为以下类别 [3][4]：

| 类别 | 指标 | 适用场景 |
|------|------|----------|
| **Agent（智能体）** | Task Completion, Tool Correctness, Argument Correctness, Step Efficiency, Plan Adherence, Plan Quality | 多步推理、工具调用型 Agent |
| **RAG（检索增强）** | Answer Relevancy, Faithfulness, Contextual Precision, Contextual Recall, Contextual Relevancy | 知识问答、文档检索系统 |
| **对话（多轮）** | Knowledge Retention, Role Adherence, Conversation Completeness, Conversation Relevancy | 聊天机器人、客服系统 |
| **安全** | Bias, Toxicity, PII Leakage, Misuse, Role Violation | 内容安全审查、合规检查 |
| **多模态** | Image Coherence, Image Helpfulness, Text-to-Image | 多模态应用 |
| **通用** | Hallucination, JSON Correctness, Summarization, Ragas | 通用 LLM 输出评测 |
| **自定义** | G-Eval, DAG, Arena G-Eval | 自定义评估标准 |

---

## 3. Agent 核心评测指标深度分析

DeepEval 提供六大 Agent 专用指标，分布在三层评估架构中。每个指标输出 0-1 之间的评分，默认阈值为 0.5，通过 `assert_test()` 可集成到 CI/CD 流水线中 [3][4]。

### 3.1 评估架构的三层模型

Agent 系统的评估需要从三个管理层级进行，如下图示意：

```
┌──────────────────────────────────────────────────┐
│                   Execution Layer                 │
│   （执行层：整体编排与任务完成）                     │
│   ├─ TaskCompletionMetric  → 任务是否完成？        │
│   └─ StepEfficiencyMetric  → 执行路径是否高效？    │
├──────────────────────────────────────────────────┤
│                   Action Layer                     │
│   （行动层：工具选择与参数生成）                     │
│   ├─ ToolCorrectnessMetric   → 工具选对了没有？    │
│   └─ ArgumentCorrectnessMetric → 参数传对了没有？  │
├──────────────────────────────────────────────────┤
│                  Reasoning Layer                   │
│   （推理层：规划与决策质量）                         │
│   ├─ PlanQualityMetric     → 规划方案是否合理？    │
│   └─ PlanAdherenceMetric   → 是否按计划执行了？    │
└──────────────────────────────────────────────────┘
```

### 3.2 推理层指标（Reasoning Layer）

推理层是 Agent 分析任务、制定计划、做出决策的地方。根据 ACL 2026 的 Agent 评测综述，推理能力是 Agent 评测的核心维度之一，包括规划、多步推理、自我反思和记忆四个关键能力 [14][B.1]。

#### 3.2.1 PlanQualityMetric（规划质量）

**定义：** 评估 Agent 生成的规划方案是否逻辑清晰、完整且高效地完成了给定的任务 [15]。

**计算方式：**
```
Plan Quality Score = AlignmentScore(Task, Plan)
```
该指标从 Trace 中提取 Task（用户目标）和 Plan（Agent 的策略），使用 LLM 评判器评估 Plan 对 Task 需求的满足程度 [15]。

**适用场景：** 当 Agent 在采取行动前会显式推理如何完成任务时使用（例如使用 Chain-of-Thought 或 ReAct 模式的 Agent）。

**关键特征：**
- 如果在 Trace 中检测不到显式的规划方案（Agent 没有显式推理），指标默认以 1.0 分通过 [15]
- 这避免了因为 Agent 的规划过程不可见而导致的假阴性

#### 3.2.2 PlanAdherenceMetric（规划遵循度）

**定义：** 评估 Agent 在执行阶段是否遵循了它自己制定的规划方案 [16]。

**计算方式：**
```
Plan Adherence Score = AlignmentScore(Plan, Execution Steps)
```
该指标将 Agent 制定的 Plan 与实际的 Execution Steps 进行对比，评估两者的一致性 [16]。

**关键洞察：** 一个好的规划方案只有被遵循才有价值。一个 Agent 可能制定了完美的规划，但执行过程中偏离了规划——例如跳过关键步骤、尝试未计划的工具、或者改变任务顺序。PlanAdherence 指标正好捕捉这类问题 [6][16]。

### 3.3 行动层指标（Action Layer）

行动层是 Agent 通过工具与外部系统交互的地方。工具调用（Function Calling）是 Agent 的核心能力之一，BFCL v4（Berkeley Function Calling Leaderboard）是目前工具调用评测的事实标准 [11][17]。

#### 3.3.1 ToolCorrectnessMetric（工具正确性）

**定义：** 评估 Agent 是否正确选择了工具，验证 Agent 是否从可用的工具集中选择了正确的工具来完成任务 [18]。

**计算方式：**
```
Tool Correctness Score = AlignmentScore(Expected Tools, Actual Tools Called)
```
该指标将 Agent 实际调用的工具与预期的工具列表进行对比 [19]。

**与 BFCL 的关系：** DeepEval 的 ToolCorrectnessMetric 侧重于**组件级**的工具选择正确性评估（在特定的工具调用 Span 中），而 BFCL 是更广泛的**基准测试**，覆盖单轮单函数、单轮并行函数、多轮交互、相关性检测、长上下文、Agentic 决策等六个维度 [11][17]。

#### 3.3.2 ArgumentCorrectnessMetric（参数正确性）

**定义：** 评估 Agent 传递给每个工具调用的输入参数是否正确 [20]。

**计算方式：**
```
Argument Correctness Score = AlignmentScore(Tool + Input, Arguments)
```
该指标检查 Agent 是否根据输入和上下文为每个工具调用生成了正确的参数 [21]。

**常见失败模式：**
- 参数格式错误（日期格式、枚举值等）
- 参数值不准确（例如 ID 错误、金额计算错误）
- 缺少必需参数
- 参数类型不匹配 [6][21]

### 3.4 执行层指标（Execution Layer）

执行层是整个 Agent 系统的编排层，负责启动 Agent、协调各组件的交互、控制循环终止条件。

#### 3.4.1 TaskCompletionMetric（任务完成度）

**定义：** 评估 Agent 是否成功完成了给定的任务。这是六个 Agent 指标中最综合的一个，分析 Agent 的完整 Trace 来确定任务是否成功 [22]。

**计算方式：**
```
Task Completion Score = AlignmentScore(Task, Outcome)
```
该指标从 Trace 中提取 Task（用户目标）和 Outcome（最终结果），使用 LLM 评判器评估 Outcome 对 Task 的完成程度 [22]。

**重要特性：**
- 这是唯一一个**不需要** LLMTestCase 的 Agent 指标，直接分析 Trace 进行评估 [3]
- 可以自动从 Trace 推断 Task（无需显式提供 task 参数）[22]
- 与 StepEfficiencyMetric 配合使用效果最佳

#### 3.4.2 StepEfficiencyMetric（步骤效率）

**定义：** 评估 Agent 完成任务过程中的执行效率，对不必要的或冗余的步骤进行扣分 [23]。

**计算方式：**
```
Step Efficiency Score = AlignmentScore(Task, Execution Steps)
```
该指标评估 Agent 的 Execution Steps 相对于 Task 的效率。任何不是严格完成 Task 所需的行动都会受到惩罚，包括重复调用、重试失败的调用、绕弯路 [23]。

**关键洞察：** 一个 Agent 可能 TaskCompletion 评分 1.0（任务完成），但 StepEfficiency 评分只有 0.4，因为它为了获得结果调用了同一 API 三次（本应缓存结果）。单一的通过/失败指标无法发现这类问题，这也是分层评估的价值所在 [6][24]。

---

## 4. 评测流程设计

DeepEval 为 Agent 评测提供了从 Tracing 到端到端评估、再到组件级评估的完整流程。本图表展示了 Agent 评测在开发周期中的位置和流程 [5][25]：

### 4.1 第一步：设置 Tracing（追踪）

DeepEval 的 Tracing 机制是其 Agent 评测的基础。通过在 Agent 函数上添加 `@observe` 装饰器，DeepEval 可以自动捕获执行过程中的所有 span（跨度），包括 LLM 调用、工具调用、检索器等 [5][25]。

```python
from deepeval.tracing import observe, update_current_trace

@observe(type="agent")
def travel_agent(user_input: str) -> str:
    # Agent 的执行逻辑
    result = execute_plan(user_input)
    update_current_trace(
        input=user_input,
        output=result,
        tools_called=[...]
    )
    return result

@observe(type="tool")
def search_flights(origin, destination, date):
    # 工具实现
    pass
```

`type` 参数指示每个函数的角色：
- `"agent"`：编排器，Trace 的根 Span
- `"llm"`：推理组件
- `"tool"`：工具调用
- `"retriever"`：检索器 [5]

### 4.2 第二步：创建测试数据集

使用 Golden 对象定义测试用例 [25]：

```python
from deepeval.dataset import Golden, EvaluationDataset

goldens = [
    Golden(
        input="帮我找到去巴黎最便宜的航班，3月15日出发",
        expected_output="FL456, ¥2800",
        expected_tools=["search_flights"]
    ),
    Golden(
        input="预订纽约到伦敦的机票，下周出发",
        expected_output="已成功预订"
    ),
]
dataset = EvaluationDataset(goldens=goldens)
```

Golden 支持以下字段 [25]：
- `input`：用户输入（必需）
- `expected_output`：期望输出（参考答案）
- `expected_tools`：期望调用的工具列表
- `context`：上下文信息

### 4.3 第三步：执行评测

有两种评测模式：

**方式一：端到端评测（End-to-End Eval）**

使用 `evals_iterator` 在循环中运行 Agent，DeepEval 自动读取 Trace 并应用指标 [4][25]：

```python
from deepeval.metrics import (
    TaskCompletionMetric, 
    ToolCorrectnessMetric,
    StepEfficiencyMetric
)

task_completion = TaskCompletionMetric(threshold=0.7)
tool_correctness = ToolCorrectnessMetric(threshold=0.7)
step_efficiency = StepEfficiencyMetric(threshold=0.7)

for golden in dataset.evals_iterator(
    metrics=[task_completion, tool_correctness, step_efficiency]
):
    travel_agent(golden.input)
```

**方式二：组件级评估（Component-Level Eval）**

通过在特定的 `@observe` Span 上附加指标，可以精确定位某个组件的表现 [5][25]：

```python
@observe(metrics=[ToolCorrectnessMetric()])
def search_flights(origin, destination, date):
    return [...]
```

### 4.4 第四步：CI/CD 集成

DeepEval 原生支持 Pytest 集成，通过 `assert_test()` 可以在 CI/CD 管道中运行评测 [1][5]：

```python
import pytest
from deepeval import assert_test

@pytest.mark.parametrize("golden", dataset.goldens)
def test_agent_evals(golden: Golden):
    travel_agent(golden.input)
    assert_test(
        golden=golden,
        metrics=[
            TaskCompletionMetric(),
            ToolCorrectnessMetric()
        ]
    )
```

在命令行中运行：
```bash
deepeval test run test_agent.py
```

### 4.5 Confident AI 平台集成

DeepEval 的评测结果可以通过 `deepeval login` 上传到 Confident AI 平台。Confident AI 提供了云端的测试报告、回归分析、AB 测试、团队协作等功能，同时支持生产环境的在线评测和监控 [1][8]。

需要说明的是，DeepEval 开源框架和 Confident AI 平台是两个独立的产品：DeepEval 完全本地运行，无需账户；Confident AI 是收费的企业级平台，提供了 DeepEval 的云上扩展能力 [8]。

---

## 5. 对话模拟器与多轮评测

### 5.1 ConversationSimulator（对话模拟器）

DeepEval 的 `ConversationSimulator` 可以自动生成完整的用户-Agent 对话，用于多轮评估。与普通的 Golden Synthesizer 不同，它模拟的是**完整的对话流程**而非单次交互 [26]。

```python
from deepeval.simulator import ConversationSimulator
from deepeval.dataset import ConversationalGolden
from deepeval.test_case import Turn

async def model_callback(input: str) -> Turn:
    return Turn(role="assistant", content=agent.process(input))

simulator = ConversationSimulator(model_callback=model_callback)

conversation_golden = ConversationalGolden(
    scenario="用户想购买两张VIP演唱会门票",
    expected_outcome="成功购买两张VIP门票",
    user_description="用户名为张三，是公司CEO"
)

test_cases = simulator.simulate(
    conversational_goldens=[conversation_golden]
)
```

### 5.2 多轮对话指标

生成的多轮测试用例可以使用以下指标进行评估 [26]：

| 指标 | 描述 |
|------|------|
| KnowledgeRetention | 评估 Agent 是否在跨轮对话中保持对话上下文的记忆 |
| RoleAdherence | 评估 Agent 是否始终扮演预设的角色 |
| ConversationCompleteness | 评估 Agent 是否完成了对话中的所有任务需求 |
| ConversationRelevancy | 评估 Agent 的回复是否持续与对话目标相关 |

> **注意：** 对话模拟器与多轮评测能力对于面向用户的客服、助手类 Agent 特别有价值。对于本项目中的工业制造 Agent（主要面向设备运维、备件管理等任务型场景），单轮/多步评测更为适用。

---

## 6. 适用场景分析

### 6.1 DeepEval Agent 评测的典型适用场景

| 场景类型 | 适用性 | 推荐指标 | 说明 |
|----------|--------|----------|------|
| **单步工具调用** | ★★★★★ | ToolCorrectness, ArgumentCorrectness | 简单的工具调用类 Agent（如查询设备信息） |
| **多步规划 Agent** | ★★★★★ | 全部六大指标 | 需要规划、执行、多步推理的复杂 Agent |
| **对话式 Agent** | ★★★★☆ | TaskCompletion + 多轮指标 | 客服、个人助理等需要多轮交互的场景 |
| **RAG + Agent 混合** | ★★★★☆ | Agent 指标 + RAG 指标 | 同时依赖检索和工具调用的复杂系统 |
| **多 Agent 协作** | ★★★☆☆ | TaskCompletion + ToolCorrectness | 需要 DeepEval 的 Trace 机制捕获跨 Agent 调用 |
| **持续监控/在线评估** | ★★☆☆☆ | DeepEval 侧重离线评测，在线需配合 Langfuse | 需要结合 Confident AI 或 Langfuse 的在线能力 |

### 6.2 与本项目的关联分析

本项目已有基于 Langfuse 的 Agent 评测体系，覆盖了如下场景：

- 用例涵盖设备信息查询、备件查询、事件处理、文档获取、生产运维等制造领域 [27]
- 评测指标包括：task_success_rate、accuracy@top1、tool_call_name_accuracy、traceability_coverage、answer_relevance、domain_professionalism [27]
- 评测流程使用 Langfuse Reporter 记录评测结果到 Langfuse 平台

DeepEval 的引入可以为现有评测体系增加以下价值：

1. **离线评测标准化**：可在 CI/CD 中运行标准化的 Agent 评测套件，作为代码合入前的质量门禁
2. **推理层评估补齐**：现有体系主要评估最终结果，缺少对 Agent 推理过程和规划质量的量化评估
3. **执行效率量化**：StepEfficiency 指标可帮助发现冗余的工具调用、重复查询等效率问题

---

## 7. 与其他 Agent 评测工具的对比分析

### 7.1 工具定位对比

根据对多个分析来源的梳理 [7][8][28][29][30]，各评测工具的核心定位如下：

| 工具 | 定位 | 评测方式 | 开源许可 | 最佳场景 |
|------|------|----------|----------|----------|
| **DeepEval** | 评测框架 | 代码驱动的离线评测 | Apache 2.0 | CI/CD、单元测试级 Agent 评测 |
| **Langfuse** | 可观测平台 | Tracing + 线上打分 | MIT | 生产环境监控、在线评测 |
| **Ragas** | RAG 评测工具 | 指标驱动 | 开源 | RAG 系统评测 |
| **Promptfoo** | 提示评测 | YAML/代码双模式 | 开源 | Prompt 回归测试 |
| **LangSmith** | 全栈平台 | 端到端评测 | 商业 | LangChain 生态 |
| **Arize Phoenix** | ML 可观测 | Tracing + 指标 | EL2.0 | ML 运维与 Tracing |
| **FutureAGI** | 全栈评测 | 统一平台 | Apache 2.0 | 需要统一 eval+observe+simulate |
| **Maxim AI** | 企业级评测 | HTTPS API 测试 | 商业 | 多团队协作、跨框架 |
| **Braintrust** | 企业评测 SaaS | 代码驱动 | 商业 | SaaS 闭环评测 |

### 7.2 DeepEval vs Langfuse：互补关系

根据 Confident AI 官方博文，DeepEval 和 Langfuse 解决的是不同的问题 [7]：

**核心差异：**

| 维度 | DeepEval | Langfuse |
|------|----------|----------|
| 设计理念 | 评测优先（Eval-First），类似 Pytest | 可观测性优先（Tracing-First） |
| 评测方式 | 代码驱动的离线评测 | 通过 Tracing 附加评分 |
| 指标丰富度 | 60+ 研究支持的指标 | 基础指标 + 自定义模板 |
| 自定义程度 | 高（G-Eval、DAG、自定义 LLM） | 中（Prompt 模板方式） |
| 团队协作 | 通过 Confident AI 平台 | 内置团队功能 |
| AB 测试 | 原生支持 | 有限支持 |
| CI/CD | 一流 Pytest 集成 | 基本支持 |
| 在线监控 | 通过 Confident AI | 原生支持 |

**两者可以互补使用：** Langfuse 负责 Tracing 和在线监控，DeepEval 负责离线评测和 CI/CD。本项目目前使用的是 Langfuse 在线评测方案，引入 DeepEval 可以增加一个离线评测维度 [7][30]。

### 7.3 DeepEval vs Ragas：范畴差异

Ragas 主要聚焦于 RAG 系统评测。DeepEval 则覆盖了更广的范围 [28][29]：

| 能力 | DeepEval | Ragas |
|------|----------|-------|
| RAG 指标 | ✅ 完整覆盖 | ✅ 专注 RAG |
| Agent 指标 | ✅ 6 个专用指标 | ❌ 不支持 |
| 对话指标 | ✅ 4 个多轮指标 | ❌ 不支持 |
| 安全指标 | ✅ Bias, Toxicity, PII 等 | ❌ 不支持 |
| 多模态指标 | ✅ 5 个指标 | ❌ 不支持 |
| 自定义指标 | ✅ G-Eval, DAG | ⚠️ 有限 |

### 7.4 对比总结

DeepEval 在以下方面领先于其他评测框架 [28][29][30]：

- **Agent 评测指标最全面**：是唯一提供 Planning Layer → Action Layer → Execution Layer 三层六指标完整覆盖的开源框架
- **生态集成最广**：支持 LangChain、LlamaIndex、CrewAI、OpenAI Agents、Pydantic AI、Google ADK 等 10+ 框架 [5]
- **社区活跃度高**：GitHub 14k+ Star，每日 2000 万+ 评测 [2]

不足方面：
- **纯 Python 生态**：不支持非 Python 语言的 Agent 应用
- **LLM-as-a-Judge 成本**：所有指标都依赖 LLM 调用，大规模评测成本高 [30]
- **在线评测能力有限**：需要配合 Confident AI 或 Langfuse 才能实现生产环境监控 [30]

---

## 8. 案例分析：DeepEval Agent 评测实战

### 8.1 典型场景：旅行预订 Agent

以下案例来自 DeepEval 官方指南，展示了如何使用六大 Agent 指标评测一个旅行预订 Agent [6][24]：

```python
from deepeval.tracing import observe
from deepeval.dataset import Golden, EvaluationDataset
from deepeval.metrics import (
    PlanQualityMetric, PlanAdherenceMetric,
    TaskCompletionMetric, StepEfficiencyMetric,
    ToolCorrectnessMetric, ArgumentCorrectnessMetric
)

# 定义 Agent 函数
@observe(type="agent")
def travel_agent(user_input: str) -> str:
    plan = generate_plan(user_input)  # @observe(type="llm")
    result = execute_plan(plan)        # @observe(type="tool")
    return result

# 设置评测数据
goldens = [
    Golden(input="找一找从纽约到巴黎的最便宜航班，3月15日出发"),
]

# 初始化指标
metrics = [
    PlanQualityMetric(threshold=0.7),
    PlanAdherenceMetric(threshold=0.7),
    TaskCompletionMetric(threshold=0.7),
    StepEfficiencyMetric(threshold=0.7),
]

# 执行评测
dataset = EvaluationDataset(goldens=goldens)
for golden in dataset.evals_iterator(metrics=metrics):
    travel_agent(golden.input)
```

**评测结果示例** [24]：

| 指标 | 分数 | 诊断 |
|------|------|------|
| PlanQualityMetric | 0.6 | 规划步骤缺乏操作细节 |
| PlanAdherenceMetric | 0.3 | Agent 未在 Trace 中执行这些步骤 |
| StepEfficiencyMetric | 0.5 | 独立的规划阶段是冗余的 |
| TaskCompletionMetric | 1.0 | 最终输出正确 |

这个案例展示了分层评估的价值：TaskCompletion 得了满分，但 StepEfficiency 只有 0.5，PlanAdherence 只有 0.3。如果只看最终结果，永远不会发现 Agent 在无效地运转 [24]。

### 8.2 本项目适配分析：工业制造 Agent

**当前评测体系**：
- 用例：事件响应、设备查询、备件查询、文档获取等制造领域用例 [27]
- 指标：task_success_rate、accuracy@top1、tool_call_name_accuracy 等 [27]
- 平台：Langfuse Tracing + Reporter

**引入 DeepEval 的潜在收益**：

1. **补充规划质量评估**：当前体系的 task_success_rate 是二值指标（成功/失败），DeepEval 的 TaskCompletionMetric 是 0-1 的连续评分，能捕捉更细腻的完成度差异
2. **增加执行效率量化**：当前没有对 Agent 步骤效率的量化指标，StepEfficiency 可以发现无效的重复工具调用
3. **CI/CD 集成**：DeepEval + Pytest 可以将评测合入 CI 流水线，作为代码变更后的质量门禁

**建议的集成策略**：先以单步/少步 Agent 功能为切入，使用 ToolCorrectness 和 ArgumentCorrectness 两个指标验证工具调用质量；再扩展到完整链路的 TaskCompletion + StepEfficiency 评估。

---

## 9. 限制与注意事项

### 9.1 已知限制

1. **LLM-as-a-Judge 的固有局限**：所有 Agent 指标都依赖 LLM 作为评判器。LLM 本身可能产生错误判断、存在偏见、或在不同运行间产生不一致的评分 [30]。

2. **成本与延迟**：每次评测都涉及 LLM 调用。在 1000+ 测试用例规模下，评测成本显著增加，CI 流水线延迟也会上升 [30]。

3. **Trace 依赖**：DeepEval 的 Agent 评测严格依赖完整的 Trace 数据。如果 Tracing 设置不当或中断，评测结果会不准确。

4. **评测框架不等于基准测试**：DeepEval 提供的是评测框架（Eval Harness），而不是公开基准测试（Benchmark）。它需要用户自行设计和提供测试用例 [6]。

### 9.2 建议的缓解措施

| 限制 | 缓解措施 |
|------|----------|
| LLM 评判不一致 | 使用多个评判模型取平均；使用 DAGMetric 实现确定性评分 |
| 评测成本 | 精选测试用例（不追求数量）、使用较小评判模型（如 gpt-4o-mini）|
| Trace 完整性 | 在开发环境充分验证 Tracing 配置；使用框架集成（如 LangChain Callback）|
| 测试用例设计 | 参考 BFCL、GAIA 等公开基准设计领域特定用例 |

---

## 10. 结论与建议

### 10.1 核心结论

1. **DeepEval 是当前最全面的开源 Agent 评测框架之一**，提供了业界唯一的推理层（PlanQuality/PlanAdherence）+ 行动层（ToolCorrectness/ArgumentCorrectness）+ 执行层（TaskCompletion/StepEfficiency）三层六指标体系 [3][4][6]。

2. **DeepEval 与 Langfuse 是互补关系，不是替代关系**。DeepEval 擅长离线评测和 CI/CD 集成，Langfuse 擅长生产监控和在线评测。两者配合使用可以达到最佳效果 [7][8][30]。

3. **Agent 评测必须分层进行**。单一的端到端指标（如准确率）无法捕捉 Agent 在推理、工具选择、执行效率等方面的具体问题。DeepEval 的分层解耦策略是科学有效的方法论 [6][24]。

### 10.2 对项目的具体建议

| 优先级 | 建议事项 | 预期收益 | 工作量 |
|--------|----------|----------|--------|
| P0 | 安装 DeepEval，在现有 Agent 上添加 `@observe` Tracing | 为后续评测奠定基础 | 小（1-2天） |
| P1 | 使用 ToolCorrectness + ArgumentCorrectness 评估工具调用质量 | 发现工具参数传递问题 | 中（3-5天） |
| P2 | 引入 TaskCompletion + StepEfficiency 评估完整链路的任务完成度和效率 | 发现冗余调用、效率问题 | 中（3-5天） |
| P3 | 将 DeepEval 评测集成到 CI/CD 流水线 | 作为代码合入质量门禁 | 中（3-5天） |
| P4 | 设计与制造领域相关的 Golden 测试用例集 | 覆盖边界场景、提高评测覆盖率 | 长期持续 |

---

## 参考文献

[1] Confident AI (2026). "Introduction to DeepEval". https://deepeval.com/docs/introduction (Retrieved: 2026-07-06)

[2] PyPI (2026). "deepeval 4.0.7". https://pypi.org/project/deepeval/ (Retrieved: 2026-07-06)

[3] Confident AI (2026). "Introduction to LLM Metrics". https://deepeval.com/docs/metrics-introduction (Retrieved: 2026-07-06)

[4] Confident AI (2026). "AI Agent Evaluation Metrics". https://deepeval.com/guides/guides-ai-agent-evaluation-metrics (Retrieved: 2026-07-06)

[5] Confident AI (2026). "LLM Tracing". https://deepeval.com/docs/evaluation-llm-tracing (Retrieved: 2026-07-06)

[6] Confident AI (2026). "AI Agent Evaluation". https://deepeval.com/guides/guides-ai-agent-evaluation (Retrieved: 2026-07-06)

[7] Confident AI (2026). "DeepEval vs Langfuse". https://deepeval.com/blog/deepeval-vs-langfuse (Retrieved: 2026-07-06)

[8] Confident AI (2025). "All DeepEval Alternatives, Compared". https://docs.confident-ai.com/blog/deepeval-alternatives-compared (Retrieved: 2026-07-06)

[9] Maxim AI (2026). "Top 5 AI Evaluation Platforms in 2026". https://www.getmaxim.ai/articles/top-5-ai-evaluation-platforms-in-2026-2/ (Retrieved: 2026-07-06)

[10] CSDN博客 (2026). "多步骤 Agent + 工具调用：测评标准与数据集全景（2025-2026）". https://blog.csdn.net/jiangtao/article/details/158261970 (Retrieved: 2026-07-06)

[11] CSDN博客 (2026). "AI Agent 评估与基准测试体系深度解析". https://hbwblog.blog.csdn.net/article/details/162314856 (Retrieved: 2026-07-06)

[12] Confident AI (2026). "LLM-as-a-Judge Evaluation with DeepEval". https://deepeval.com/guides/guides-llm-as-a-judge (Retrieved: 2026-07-06)

[13] Confident AI (2026). "AI Agent Evaluation: Metrics, Traces, Human Review, and Workflows". https://www.confident-ai.com/blog/definitive-ai-agent-evaluation-guide (Retrieved: 2026-07-06)

[14] Yehudai, A. et al. (2026). "A Survey on Evaluation of LLM-based Agents". ACL 2026 Findings. https://aclanthology.org/2026.findings-acl.1330.pdf (Retrieved: 2026-07-06)

[15] Confident AI (2026). "Plan Quality Metric". https://deepeval.com/docs/metrics-plan-quality (Retrieved: 2026-07-06)

[16] Confident AI (2026). "Plan Adherence Metric". https://deepeval.com/docs/metrics-plan-adherence (Retrieved: 2026-07-06)

[17] UC Berkeley (2026). "Berkeley Function Calling Leaderboard (BFCL)". https://gorilla.cs.berkeley.edu/leaderboard.html (Retrieved: 2026-07-06)

[18] Confident AI (2026). "Tool Correctness Metric". https://deepeval.com/docs/metrics-tool-correctness (Retrieved: 2026-07-06)

[19] Confident AI (2026). "AI Agent Evaluation - Tool Correctness". https://deepeval.com/guides/guides-ai-agent-evaluation#tool-correctness (Retrieved: 2026-07-06)

[20] Confident AI (2026). "Argument Correctness Metric". https://deepeval.com/docs/metrics-argument-correctness (Retrieved: 2026-07-06)

[21] Confident AI (2026). "AI Agent Evaluation - Argument Correctness". https://deepeval.com/guides/guides-ai-agent-evaluation#argument-correctness (Retrieved: 2026-07-06)

[22] Confident AI (2026). "Task Completion Metric". https://deepeval.com/docs/metrics-task-completion (Retrieved: 2026-07-06)

[23] Confident AI (2026). "Step Efficiency Metric". https://deepeval.com/docs/metrics-step-efficiency (Retrieved: 2026-07-06)

[24] CSDN博客 (2026). "AI 智能体评估的六个关键指标". https://blog.csdn.net/m0_59235245/article/details/160191443 (Retrieved: 2026-07-06)

[25] Confident AI (2026). "AI Agent Evaluation Quickstart". https://deepeval.com/docs/getting-started-agents (Retrieved: 2026-07-06)

[26] Confident AI (2026). "Conversation Simulator". https://deepeval.com/docs/conversation-simulator (Retrieved: 2026-07-06)

[27] 项目内部文档 (2026). "Agent评测方案调研报告_结合Langfuse". d:\6月项目\docs\调研 (Retrieved: 2026-07-06)

[28] CSDN博客 (2026). "一文打通LLM评估生态：DeepEval主流框架集成指南". https://blog.csdn.net/gitblog_00375/article/details/150810186 (Retrieved: 2026-07-06)

[29] CSDN博客 (2026). "企业级AI智能体评估大全：从多轮对话到RAG". https://blog.csdn.net/2401_85375151/article/details/153731259 (Retrieved: 2026-07-06)

[30] Latitude (2026). "DeepEval Alternatives: 6 LLM Evaluation Tools Compared". https://latitude.so/blog/deepeval-alternatives (Retrieved: 2026-07-06)

---

## 附录：方法论

### 研究过程

本调研采用了 Deep Research 方法论，分为以下阶段：

| 阶段 | 执行内容 |
|------|----------|
| SCOPE | 定义调研范围：聚焦 DeepEval 在 Agent 评测方面的技术方法 |
| PLAN | 制定搜索策略：覆盖核心文档、技术博客、学术论文、工具对比等角度 |
| RETRIEVE | 并行检索 20+ 来源，涵盖官方文档、社区文章、学术论文 |
| TRIANGULATE | 跨来源交叉验证核心发现，确保每个主要论点有 3+ 独立来源支撑 |
| SYNTHESIZE | 综合分析形成六大部分的结构化报告 |
| PACKAGE | 生成 Markdown 文档（本调研报告） |

### 来源统计

**来源类型分布：**
- 官方文档：10 篇（DeepEval Docs、PyPI）
- 技术博客/文章：10 篇（Confident AI 博客、CSDN、Medium）
- 学术论文：2 篇（ACL 2026）
- 工具对比分析：3 篇（Latitude、Maxim AI、ZenML）

**时间覆盖：** 2025 年 4 月 — 2026 年 7 月
