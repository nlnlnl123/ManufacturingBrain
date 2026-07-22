# 故障诊断 Agent 自动化评估体系设计文档

## 1. 设计目标

为 Hermes 制造业故障诊断 Agent 建立一套可重复运行的自动化评估能力，覆盖 4 项核心指标：

1. **回答准确性**：诊断结果与标注真实故障根因的对比。
2. **工具调用正确率**：Agent 调用 MCP 工具的名称与参数是否符合标准模板。
3. **溯源完整性**：最终诊断结论中的每条断言是否能在工具返回结果中找到证据。
4. **反馈闭环效果**：置信度调整是否合理、多轮反馈后准确率是否提升。

评估体系需同时满足：

- **开发调试**：独立 CLI 快速生成 Markdown / JSON / CSV 三份报告。
- **CI 回归**：pytest 套件按 `evaluation` 标记运行，输出 JUnit / Allure 友好格式。
- **可扩展性**：新增评估维度或故障场景时，只需扩展 DatasetBuilder / Metrics 模块。

## 2. 总体架构

```
scripts/evaluate_agent.py            CLI 入口
├── 调用 mfgbrain/evaluation/runner.py
└── 输出 report/ 目录

tests/evaluation/
├── test_accuracy.py                 pytest：回答准确性
├── test_tool_call.py                pytest：工具调用正确率
├── test_traceability.py             pytest：溯源完整性
└── test_feedback_loop.py            pytest：反馈闭环效果
└── conftest.py                      evaluation 专用 fixtures

mfgbrain/evaluation/                 共享核心库
├── __init__.py
├── dataset.py          DatasetBuilder：基于 mock_gen 生成标注数据集
├── runner.py           EvaluationRunner：编排数据采集与指标计算
├── agent_client.py     AgentClient：复用 HermesBridge 或 HTTP 调用 Agent
├── parsers.py          ResponseParser：提取文本中的 pattern_id / 断言
├── metrics/
│   ├── __init__.py
│   ├── accuracy.py     AccuracyEvaluator
│   ├── tool_call.py    ToolCallEvaluator
│   ├── traceability.py TraceabilityEvaluator
│   └── feedback.py     FeedbackEvaluator
└── reports.py          ReportRenderer：生成 Markdown / JSON / CSV
```

## 3. 标注数据集生成

### 3.1 数据来源

复用 `mock_gen.scenarios.SCENARIOS` 中已定义的 3 条因果链：

| 场景 ID | 传感器异常 | 报警码 | 期望根因 / 故障模式 |
|---------|-----------|--------|-------------------|
| `overheat` | temperature  gradual_rise | TEMP_HIGH_01 | 主轴高温 / FP-2024-001 |
| `vibration_spike` | vibration sudden_spike | VIB_HIGH_01 | 振动异常 / FP-2024-002 |
| `pressure_drop` | pressure gradual_drop | PRES_LOW_01 | 液压不足 / FP-2024-003 |

### 3.2 DatasetBuilder 职责

`DatasetBuilder` 不直接写入数据库，而是调用 `ScenarioGenerator` 生成带标注的 `EvaluationCase`：

```python
@dataclass
class EvaluationCase:
    case_id: str
    equipment_id: str
    scenario_id: str
    user_prompt: str          # 例如 "A-03-001 主轴温度异常可能原因"
    ground_truth: GroundTruth
    expected_tool_chain: List[ExpectedToolCall]

@dataclass
class GroundTruth:
    pattern_ids: List[str]    # 期望命中的故障模式，按优先级排序
    root_causes: List[str]    # 期望根因关键词
    alarm_codes: List[str]    # 关联报警码

@dataclass
class ExpectedToolCall:
    tool_name: str
    required_params: Dict[str, Any]
    optional_params: List[str]
```

### 3.3 数据集规模

- 默认生成 30 条 case：每个场景 10 条，覆盖不同设备。
- 支持 `--cases-per-scenario N` 参数扩展。
- 支持 `--seed` 保证可复现。

## 4. Agent 调用与事件采集

### 4.1 两种调用模式

`AgentClient` 提供统一接口，底层支持两种模式：

| 模式 | 适用场景 | 实现方式 |
|------|---------|---------|
| `local`（默认） | 开发调试、无需 Docker | 直接实例化 `HermesBridge`，调用 `chat_stream()` |
| `http` | 已启动完整环境 | 请求 `http://localhost:8650/v1/chat/completions` SSE 接口 |

### 4.2 采集的数据结构

```python
@dataclass
class AgentRun:
    case_id: str
    final_text: str
    tool_calls: List[ToolCallEvent]
    tool_results: List[ToolResultEvent]
    thinking_chunks: List[str]
    latency_ms: int

@dataclass
class ToolCallEvent:
    id: str
    name: str
    args: Dict[str, Any]
    kind: str       # mcp_call | kg_query
    timestamp: float

@dataclass
class ToolResultEvent:
    id: str
    name: str
    result: Any
    timestamp: float
```

## 5. 四项指标计算

### 5.1 回答准确性（AccuracyEvaluator）

**目标**：对比 Agent 最终文本中提到的故障模式与标注 ground truth。

**步骤**：

1. 使用 `ResponseParser.extract_pattern_ids(text)` 从文本中提取 `FP-XXXX-XXX` 模式编号。
2. 若未提取到 pattern_id，则退回到关键词匹配（故障模式名称 / 根因关键词）。
3. 计算指标：

| 指标 | 公式 |
|------|------|
| Top-1 Accuracy | 首条命中结果 == ground_truth[0] 的 case 数 / 总数 |
| Top-K Accuracy | 前 K 条结果包含任意 ground truth 的 case 数 / 总数 |
| MRR | 对所有 case 求平均 `1 / rank_of_first_correct` |
| Exact Match | Agent 提到的所有 pattern 集合与 ground truth 集合完全一致 |

**K 默认值**：`K=3`。

### 5.2 工具调用正确率（ToolCallEvaluator）

**目标**：校验实际工具调用链与标准模板的差异。

**标准模板**（设备诊断场景）：

```
query_equipment_status(equipment_id=...)
query_sensor_trend(equipment_id=..., sensor_type=...)
query_alarm_history(equipment_id=...)
query_fault_patterns(symptoms=..., alarm_codes=..., equipment_id=...)
get_equipment_subgraph(equipment_id=...)
```

**计算指标**：

| 指标 | 说明 |
|------|------|
| 工具名正确率 | 实际调用的工具名在期望模板中的比例 |
| 参数正确率 | 关键参数（equipment_id / sensor_type / symptoms / alarm_codes）正确的比例 |
| 顺序正确率 | 调用顺序与模板一致的子序列长度 / 模板长度 |
| 漏调用率 | 模板中应调用但未调用的工具占比 |
| 多余调用率 | 模板外被调用的工具占比 |

**容错规则**：

- `query_sensor_trend` 的 `sensor_type` 允许根据症状变化（温度异常传 `temperature`，振动异常传 `vibration`）。
- `query_fault_patterns` 的 `symptoms` 使用集合包含关系判断，不要求顺序一致。

### 5.3 溯源完整性（TraceabilityEvaluator）

**目标**：验证最终诊断中的每条断言都有工具返回数据支撑。

**步骤**：

1. 使用规则 + LLM 将 `final_text` 拆分为独立断言列表，例如：
   - "A-03-001 当前健康分为 45"
   - "设备处于 fault 状态"
   - "主轴温度过高可能是冷却液泵故障导致"
2. 对每个断言，在 `tool_results` 中搜索匹配证据：
   - 数值断言：数值误差在 ±5% 内或完全匹配。
   - 状态断言：关键词出现在 tool_result 中。
   - 根因断言：根因关键词在 `query_fault_patterns` 或 `get_equipment_subgraph` 结果中。
3. 计算 `supported_assertions / total_assertions`。

**输出**：

- 溯源完整率（总体）
- 未溯源断言明细（文本、期望证据来源）

### 5.4 反馈闭环效果（FeedbackEvaluator）

**目标**：评估 `FeedbackLoop.apply_feedback()` 对诊断准确率的长期影响。

**步骤**：

1. 对同一批 case 运行 `N=3` 轮诊断。
2. 每轮结束后，根据 Top-1 是否正确模拟用户反馈：
   - 正确 → `FeedbackSignal(accepted=True)`
   - 错误 → `FeedbackSignal(accepted=False, actual_pattern_id=ground_truth[0])`
3. 记录每轮 `changes` 中的 `delta` 分布。
4. 计算：

| 指标 | 说明 |
|------|------|
| 正样本平均 delta | 用户确认命中时置信度提升幅度 |
| 负样本平均 delta | 用户标记误判时置信度下降幅度 |
| 准确率提升幅度 | `(acc_round_N - acc_round_1) / acc_round_1` |
| 收敛 case 数 | 连续两轮 Top-1 结果一致的 case 数 |

## 6. 报告输出

CLI 默认输出到 `reports/evaluation/` 目录，文件命名包含时间戳：

```
reports/evaluation/
├── 2026-06-27T120000-summary.md      # 人类阅读总表
├── 2026-06-27T120000-metrics.json    # 程序化消费
└── 2026-06-27T120000-cases.csv       # 逐条 case 明细
```

### 6.1 Markdown 总表结构

```markdown
# 故障诊断 Agent 评估报告

## 1. 执行摘要
- 评估时间：2026-06-27 12:00:00
- 数据集：30 cases（overheat=10, vibration_spike=10, pressure_drop=10）
- Agent 模式：local

## 2. 核心指标
| 指标 | 数值 |
|------|------|
| Top-1 Accuracy | 73.3% |
| Top-3 Accuracy | 86.7% |
| MRR | 0.81 |
| 工具名正确率 | 92.0% |
| 参数正确率 | 88.5% |
| 溯源完整率 | 78.3% |
| 反馈后准确率提升 | +12.5% |

## 3. 问题明细
### 3.1 未命中 case
| case_id | 输入 | 期望 | 实际 | 原因 |

### 3.2 工具调用异常
| case_id | 期望工具 | 实际工具 | 问题类型 |

### 3.3 未溯源断言
| case_id | 断言 | 缺失证据 |
```

## 7. pytest 套件设计

### 7.1 标记与运行命令

新增 pytest marker：

```ini
[pytest]
markers =
    evaluation: Agent 自动化评估测试（需要 Hermes 环境或 local bridge）
```

运行命令：

```bash
# 运行全部评估测试
pytest -m evaluation

# 只运行准确性评估
pytest -m evaluation tests/evaluation/test_accuracy.py

# 生成 Allure 报告
pytest -m evaluation --alluredir=allure-results
```

### 7.2 测试结构

每个 `test_*.py` 按 fixture 复用 `dataset` 和 `agent_client`：

```python
@pytest.fixture(scope="module")
def eval_dataset() -> List[EvaluationCase]:
    return DatasetBuilder(seed=42).build(cases_per_scenario=10)

@pytest.fixture(scope="module")
def agent_runs(eval_dataset) -> List[AgentRun]:
    runner = EvaluationRunner(mode="local")
    return runner.run_all(eval_dataset)

@pytest.mark.evaluation
def test_top1_accuracy(agent_runs, eval_dataset):
    metric = AccuracyEvaluator(k=1).evaluate(agent_runs, eval_dataset)
    assert metric.value >= 0.60, f"Top-1 accuracy {metric.value} below threshold"
```

## 8. 依赖与安装

新增依赖（加入 `requirements.txt` 或 `requirements-dev.txt`）：

```txt
# 评估框架
scikit-learn>=1.3.0
pandas>=2.0.0

# pytest 报告
pytest-allure-adaptor>=0.1
```

## 9. 风险与降级方案

| 风险 | 应对措施 |
|------|---------|
| Hermes CLI 未安装 | `AgentClient` 在 `local` 模式下检测到 `hermes` 不可用时，自动 skip 并提示安装 |
| 反馈闭环测试污染 Neo4j 数据 | 使用独立 test 数据库或 mock `GraphRepository`，默认不写入真实图谱 |
| LLM 输出不稳定 | 固定 `--seed`，多次运行取平均，报告中标注方差 |
| 断言拆分依赖 LLM | 默认使用规则拆分，可选接入 LLM，LLM 不可用时规则兜底 |

## 10. 验收标准

- [ ] CLI 可一键运行：`python scripts/evaluate_agent.py --cases 30 --output reports/evaluation/`
- [ ] 输出包含 Markdown / JSON / CSV 三份文件
- [ ] pytest `-m evaluation` 可通过，且包含 4 项指标的断言
- [ ] 新增场景只需在 `SCENARIOS` 中定义并扩展 `DatasetBuilder.SCENARIO_TO_PATTERN`
- [ ] 报告中的问题明细可追溯到具体 case_id 和工具调用事件
