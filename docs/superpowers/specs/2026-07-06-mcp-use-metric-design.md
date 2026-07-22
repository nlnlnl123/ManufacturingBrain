# MCPUseMetric 设计文档

## 1. 目标

为 MES Agent 评估体系增加 **MCPUseMetric**，专门评估 Agent 对 MCP（Model Context Protocol）工具协议的使用质量，与现有正确性指标形成正交补充。

## 2. 与现有指标的关系

| 现有指标 | 评估维度 | MCPUseMetric 评估维度（差异化） |
|---|---|---|
| ToolCorrectness | 是否调用 expected_tools 中期望的工具名 | **是否基于工具描述语义选择合适工具**（不依赖期望列表） |
| ArgumentCorrectness | 参数值是否满足业务需求 | **参数是否符合 MCP schema 约束**（必填、类型、无未定义参数） |
| Faithfulness | 输出是否与工具返回结果事实一致 | **是否正确解析/引用工具返回的结构化字段** |

MCPUseMetric **不重复**判断业务正确性，而是判断 Agent 是否正确理解和使用 MCP 协议约定。

## 3. 评估维度与权重

MCPUseMetric 为一个综合分数（0.0 - 1.0），由三个子维度加权计算：

### 3.1 工具描述理解（30%）

判断 Agent 调用的工具是否与用户问题的语义以及工具描述相匹配。

- **输入**：用户问题、`tools_called` 中的工具名、工具描述（从 MCP server 获取）
- **规则辅助**：若 expected_tools 存在且命中，仅作参考，不直接计分；核心依赖 LLM 语义判断
- **评分**：
  - 1.0：工具选择与问题语义、工具描述高度匹配
  - 0.5：部分相关，但存在更合适的工具
  - 0.0：工具选择与问题语义明显不符

### 3.2 参数 schema 遵循（40%）

判断 Agent 调用工具时是否遵循参数 schema 约束。

- **输入**：`tools_called` 中的 `input_parameters`、工具参数 schema（名称、类型、required/optional）
- **规则校验项**：
  - 是否包含所有必填参数
  - 是否传递了 schema 未定义的参数
  - 参数类型是否匹配（字符串、整数、布尔等）
- **评分**：
  - 1.0：完全遵循 schema
  - 0.5：缺少可选参数或类型可兼容转换，无必填缺失
  - 0.0：缺少必填参数或传递未定义参数

### 3.3 工具返回结构处理（30%）

判断 Agent 是否正确解析并引用了工具返回的结构化字段。

- **输入**：`actual_output`、`retrieval_context`（工具返回结果）
- **LLM 判断标准**：
  - Agent 是否使用了工具返回中实际存在的字段
  - Agent 是否编造了返回中不存在的字段名
  - Agent 是否正确理解了返回结构（列表、对象、嵌套字段）
- **评分**：
  - 1.0：正确引用返回字段，无编造
  - 0.5：部分引用正确，但存在少量推断/泛化
  - 0.0：明显编造字段或误解返回结构

## 4. 实现方案

### 4.1 文件位置

`mfgbrain/evaluation/mcp_use_metric.py`

### 4.2 类设计

```python
class MCPUseMetric(BaseMetric):
    """评估 Agent 对 MCP 协议的使用质量"""

    def __init__(
        self,
        threshold: float = 0.5,
        model: Optional[str] = None,
        tool_schemas: Optional[Dict[str, Dict[str, Any]]] = None,
    ):
        ...

    def measure(self, test_case: LLMTestCase, *args, **kwargs) -> MetricResult:
        ...
```

### 4.3 schema 来源

工具参数 schema 通过以下方式获取（按优先级）：

1. 构造函数传入 `tool_schemas` 字典
2. 从 MCP server 通过 `mcp` SDK  introspection 获取（如果 MCP server 支持）
3. 内置硬编码 schema 作为 fallback（覆盖当前制造业 8 个工具）

本实现优先使用 **内置 fallback + 可选外部传入**，避免对运行中的 MCP server 产生依赖。

### 4.4 集成到 runner.py

在 `EvaluationRunner.metrics` 列表中增加：

```python
MCPUseMetric(threshold=metrics_threshold, model="deepseek-v4-flash"),
```

## 5. 输入与输出

### 5.1 输入

- `test_case.input`：用户问题
- `test_case.actual_output`：Agent 最终输出
- `test_case.tools_called`：Agent 实际调用的工具列表
- `test_case.retrieval_context`：工具返回结果
- `test_case.expected_tools`：期望工具（可选，仅作参考）

### 5.2 输出

- `score`：0.0 - 1.0 的综合分数
- `reason`：三个子维度的简要说明
- `metadata`：各子维度原始分数

## 6. 成功标准

- MCPUseMetric 能在 5 条 equipment_status 用例上平均得分 ≥ 0.5
- 不导致整体 Pass Rate 下降
- 分数与 ToolCorrectness/ArgumentCorrectness/Faithfulness 不高度相关（避免重叠）

## 7. 边界与限制

- 工具 schema 以内置 fallback 为主，新增工具需同步更新 schema
- LLM 判断存在主观性，阈值设为 0.5 以降低波动影响
- 若 `tools_called` 为空，工具描述理解和参数 schema 维度直接得 0
