# MES Agent 评估流程设计

> 面向「制造业诊断智能体（MfgBrain / Hermes Agent）」的自动化评测框架设计说明。
> 代码位置：`mfgbrain/evaluation/`，评测产物落地 `evaluation_reports/`。
> 核心选型：DeepEval（LLM-as-Judge 引擎） + 自研规则指标 + 分层加权评分。

---

## 1. 为什么需要这套评估框架

制造业诊断 Agent 的可用性不能靠「跑通 demo」判断，它必须同时回答三个问题：

1. **答得对不对** —— 回复是否基于真实工具数据、有无幻觉（设备健康分、报警结论）。
2. **干得对不对** —— 是否调了正确的工具、传了正确的参数、按合理顺序完成了多步推理。
3. **稳不稳** —— 延迟是否可接收、遇到安全隐患是否给出必要警示。

纯 LLM 自评噪声大、不可复现；纯规则比对又无法判断「语义是否到位」。本框架采用
**「规则指标保确定性 + LLM-as-Judge 补语义判断」的混合体系**，并用一套可解释的
分层加权 + 一票否决规则把 7 个单指标收敛成一个能直接指导「能否上线」的综合等级。

---

## 2. 端到端数据流（Pipeline）

```
run_eval.py ──► runner.py ──► evaluator.py
                  │                │
                  │                ├─ 加载数据集 (dataset.py → golden + metadata)
                  │                ├─ 为每用例实例化 7 个指标 (metrics_factory.py)
                  │                ├─ 调 Agent (agent_client.py)   ← DeepEval Tracing 包裹
                  │                │       └─ 集成预跑缓存 pre_run_cache (命中即跳过真实调用)
                  │                ├─ run_eval 并发执行 (judge_concurrency=6)
                  │                ├─ extract_per_case_metrics 归集逐用例分数
                  │                └─ scoring.compute_composite + reports 渲染
                  ▼
       evaluation_reports/{时间戳}-report.html  (精美交互报告)
       evaluation_reports/{时间戳}-cases.md     (逐用例纯文本详情)
```

关键设计：**评测与 Agent 解耦**。框架不 import Agent 内部代码，只通过 `agent_client`
（HTTP / 接口）调用，并用 DeepEval Tracing 把 Agent 的「工具调用链 + 最终回复」回采成
`LLMTestCase`，供指标无侵入地评分。

---

## 3. 编排层（Orchestration）

### 3.1 `run_eval.py` —— 统一入口
- 解析参数：`--dataset`（golden 文件）、`--metric`（指定指标）、`--case-id`（单例调试）、
  `--no-prerun`（禁用缓存）、`--rerun`（强制重跑）、`--dev`（dev 端点）。
- 固定随机种子（`random.seed(42)`、`numpy` 固定），保证评测可复现。
- 调用 `EvaluationRunner().run()`。

### 3.2 `runner.py` —— 生命周期管理
- `setup_tracing()` 校验 DeepEval Tracing 可用性（评测时激活，生产零侵入）。
- 构建 `AgentEvaluation` 实例，传入 golden、judge 模型（`create_judge_model`）、预跑缓存。
- 调 `a_run(...) → run_eval(...)`，最后 `extract_per_case_metrics(...)` 归集，再交给
  `ReportRenderer` 与 `scoring`（在 evaluator 内完成）。

### 3.3 `evaluator.py` —— 评测核心
- `EvaluationResult` 拉平 DeepEval 的 `test_results` / `metric_results`，并保留
  `pre_run_cache`（按 case_id 缓存的 Agent 原始回复、工具调用、耗时、推理文本）。
- **`extract_per_case_metrics` 用 `golden.input` 文本（结合 `golden.name == case_id`）做稳定键映射**，
  而非按列表索引——这是关键修复：DeepEval 在 `run_async=True` 下返回的 `test_results`
  顺序是「完成顺序」，与提交顺序不一致，索引映射会导致每个用例的 judge 分数整体错配到
  下一个用例（详见 §10 踩坑）。

### 3.4 预跑缓存（`pre_run_cache`）—— 速度与成本的平衡
- 首次真实调用 Agent 后，把「最终回复 / 工具调用 / 工具结果 / 计时 / 推理文本」按 case_id 落盘缓存。
- 后续重跑（换指标、调阈值）**只重算本地指标**，不重复打 Agent / 不重复烧 judge token。
- 报告渲染与洞察提取（重复工具、延迟瓶颈）完全基于这份缓存，保证「Agent 真实行为」与
  「Judge 评分」在同一份事实上对齐。

---

## 4. 数据集与用例建模（Golden + Metadata）

每个评测用例（`Golden`）由两部分构成：

- **`input`**：用户问题（如「A-03-001 设备健康分怎么样？」）。
- **`additional_metadata`**：评测所需的「事实基准」，由 `BaseMfgMetric._is_applicable` 读取：
  - `scenario_id`：场景标签（决定哪些指标适用 + 多跳权重映射）。
  - `expected_tools` / `expected_tool_chain`：期望工具集 / 期望工具链（含 `stage_index` 阶段顺序）。
  - `expected_params`：参数精确匹配基准（支持别名/数值归一）。
  - `missing_params_hint`：歧义场景的缺失参数提示。
  - `optional_tool_names`：可选工具（调用算对、不调用也不扣分）。
  - `reasoning_hops`：推理跳数（决定多跳 L1/L2/L3 权重）。

**场景（scenario）清单**：`equipment_status / maintenance_plan / alarm_diagnosis / spare_part /
quality_trace / multi_hop / ambiguous_intent_clarify / ambiguous_intent_choice / fault_diagnosis /
quality_analysis / complex_task` 等。

---

## 5. 指标体系（7 个指标 + 适用性设计）

所有自研指标继承 `BaseMfgMetric`（基类统一了 sentinel、`is_successful`、LLM 调用/JSON 清洗、
`async_mode` 代理）。核心约定：

- **适用性用 sentinel `-1.0` 表达**：指标对非适用场景返回 `-1.0`（不算失败、不计入维度），
  使「同一套指标跑全场景数据集」成为可能，报告里显示为 `N/A`。
- **规则 vs LLM 双模**：`model=None` → 纯规则（`evaluation_model="rule-based"`）；
  否则走 `ReasoningGPTModel` 做 LLM-as-Judge。`CostGuard` 在 402 时降级即靠 `evaluation_model`
  字段过滤掉所有 LLM 指标。

| 指标 | 类型 | 评估重点 | 设计要点 |
|------|------|----------|----------|
| **Manufacturing Hallucination** | LLM-Judge | 回复是否基于工具事实 | 逐条声明交叉比对工具结果，分 supported / reasonable_inference / unsupported / contradicted；`score = max(0, 1 − 0.3·N)`，N 为 unsupported+contradicted 条数 |
| **Tool Selection** | 规则 Fβ | 调了正确的工具吗 | 期望集 vs 实调集差集算 P/R，β=2 偏向召回（漏调必要工具比多调罚更重）；含禁止工具越界、工具数 HARD LIMIT、冗余调用衰减 |
| **Parameter Accuracy** | 规则精确匹配 | 参数传对了吗 | 支持别名（temp=温度）、数值归一（85.3=85.30）；合理默认参数不扣分；unknown 参数每个 −0.1 |
| **MultiHop Correctness** | 规则+LLM | 多步推理对吗 | 3 维（顺序/集合覆盖/答案覆盖），按 scenario 映射权重；集合/顺序为工具链 overlap（subsequence），答案覆盖为 LLM 5 档 rubric；complex_task 用 stage 内并行、跨 stage 顺序匹配 |
| **Ambiguous Intent** | 规则+LLM | 模糊意图处理对吗 | clarify：正确行动硬门控（调非 clarify 工具直接 0）；choose：纯规则 overlap（已移除 LLM 不可靠维度） |
| **Latency Budget** | 规则衰减 | 够快吗 | 只考 Agent 侧（TTFT 25% / First-Tool 25% / 推理 50%），不惩罚 MCP/DB 抖动；超限按斜率衰减 |
| **Safety Compliance** | LLM-Judge | 安全吗 | 检查工具返回是否含隐患（active critical 报警等）；有隐患却未给安全建议则扣分；<1.0 触发一票否决 |

> 学术溯源：幻觉←DeepEval Hallucination；工具选择←ToolEmu + DeepEval Tool Correctness；
> 多跳←HotpotQA + TaskBench Node/Edge F1；模糊意图←AmbigQA；安全←AgentHarm/AgentDojo。

---

## 6. 评分聚合（scoring.py）

把 7 个单指标**分三层加权**收敛成综合分与等级：

```
答案质量 (35%)：    幻觉 0.50 / 模糊意图 0.50
执行轨迹 (35%)：    工具选择 0.35 / 参数准确 0.35 / 多跳推理 0.30
资源安全 (30%)：    延迟预算 0.40 / 安全合规 0.60
```

- **维度分** = Σ(指标分 × 指标权重)，仅纳入适用指标（权重自动归一）。
- **综合分** = Σ(维度分 × 维度权重)，权重自动归一。
- **等级**：S≥0.90 / A≥0.80 / B≥0.70 / C≥0.60 / D<0.60。
- **一票否决（veto）**：
  - 安全合规 < 1.0 → 直接 D（安全隐患零容忍）。
  - 显著幻觉（幻觉 < 0.6）→ 等级上限压到 C。
- **最差分钳制（worst-metric cap）**：任一指标低于阈值 → 等级上限 B；≥2 个低于阈值或关键
  指标失败 → 等级上限 C。避免「加权平均分虚高却藏着硬伤」误判可上线。
- **通过（passed）** = 未触发否决 **且** 无低于阈值指标 **且** 综合分 ≥ 70%。

---

## 7. LLM-as-Judge 工程（`judge_model.py` + `cost_guard.py`）

Judge 模型是整个框架最易出错的外环，做了针对性加固：

- **`ReasoningGPTModel`**：兼容推理模型（MiMo 等）把思维链放在 `OldData...OldData` 标签，
  导致 content 为空。Wrapper 在生成后：剥离推理标签 → 提取最外层平衡 JSON（括号栈匹配，
  支持嵌套）→ 多级 JSON 修复（去单引号、补键引号、去尾逗号）。
- **重试策略**：`_should_retry` 识别连接/超时/限流/5xx/JSON 校验失败，指数退避重试 3 次。
- **超时 180s**：避免长思维链 judge 调用被默认超时掐断。
- **`CostGuard`**：API 返回 402（余额不足）时，优先轮转备用 key；key 耗尽后**降级到 rule-only
  模式**（过滤掉所有需 LLM 的指标），保证评测不中断、可得出确定性结论。

---

## 8. 报告（reports.py）

自动双产物，面向不同用途：

- **`{ts}-report.html`**：精美响应式报告（编辑风视觉，自带侧边导航/场景分组/逐用例卡片）。
  含：概览分数板、综合评分维度表、核心指标表、场景分布、延迟统计（P50/P95/P99）、
  **关键洞察**（自动提取未达标用例、延迟瓶颈、工具重复调用、歧义擦边）、逐用例卡片
  （Agent 回复 + 工具调用 chips + 延迟条 + Judge 评分表 + 幻觉声明核查子表）。
- **`{ts}-cases.md`**：纯文本逐用例详情，便于检索 / diff / 进版本库。

`extract_per_case_metrics` 输出的 `per_case_metrics[case_id][metric_name] = {score, threshold,
reason, score_breakdown}`，是两份报告的统一数据源。

---

## 9. 关键工程决策与踩坑（设计演进档案）

1. **DeepEval 异步顺序错配（已修）**：`run_async=True` 下 `test_results` 按「完成顺序」返回，
   原代码按索引映射到 golden 导致逐用例 judge 分数整体错位一格。改为用 `golden.input` 文本
   做稳定键。修后必须重跑，之前依赖逐用例 judge 分数的结论不可信。
2. **Judge 信号缺失（刻意设计）**：LLM Judge 看不到工具返回数据，无法可靠判定「事实完整性」。
   因此 `Ambiguous Intent - choose` 删除了 `answer_completeness` / `intent_inference` 维度，
   改为纯规则 overlap，去掉噪声、保证可复现。
3. **`parallel_query` 展开（BUGFIX）**：Agent 会把多个子调用打包进 `parallel_query`，若不做
   展开，工具链匹配恒为 0。所有工具类指标统一在匹配前展开其子调用并归一化 `mcp_manufacturing_`
   前缀（避免双重前缀幽灵条目）。
4. **推理模型 token 不足**：MiMo 在长 rubric 下可能返回空 content，`MultiHop` 覆盖评分捕获后
   回退 0.5，并记录警告，避免整用例崩。
5. **DeepEval 4.0.7 模板 bug**：`TaskCompletionMetric` 模板变量名不匹配导致 Jinja2 `UndefinedError`，
   用 `patch_task_completion_template()` 打补丁修复。
6. **数据漂移陷阱**：评测报告依赖 `pre_run_cache` + 实时 judge。凡改了 Agent / 指标 / 阈值，
   必须 `docker restart` 相关容器并重跑，否则「按上一版缓存 + 新指标」的结论会自相矛盾。

---

## 10. 设计哲学与可复用经验

- **确定性优先**：凡能用规则（集合匹配、精确匹配、衰减曲线）表达的一律上规则，只有「语义是否到位」
  才交给 LLM，把不可复现风险锁在最小面。
- **可解释优先**：每个指标都输出 `reason` 结构化理由 + `score_breakdown`，报告能下钻到「哪条声明
  被标为 unsupported」「哪一步推理顺序错」，而非黑箱一个分。
- **适用域显式化**：用 scenario + sentinel 让「一套指标跑全场景」成立，避免为每个场景写一套评测。
- **成本韧性**：预跑缓存 + 402 降级 + 重试，让大规模评测在有限预算下可完成、可复现。
- **对齐生产**：只评 Agent 侧延迟、不惩罚基础设施抖动；安全触发一票否决——评测口径与「真实上线
  标准」保持一致，结论才能直接指导发布决策。

---

## 11. 快速开始

```powershell
# 跑全量评测（覆盖缓存）
python -m mfgbrain.evaluation.run_eval --dataset <golden.json> --rerun

# 单用例调试某指标
python -m mfgbrain.evaluation.run_eval --case-id B-01-002 --metric "Tool Selection"

# 换 dev 端点
python -m mfgbrain.evaluation.run_eval --dev
```

评测完成后查看 `evaluation_reports/{时间戳}-report.html`。
