# 设备健康诊断契约 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (recommended) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 `get_equipment_health` 改为默认返回稳定的诊断摘要，并按需返回受限传感器明细。

**Architecture:** 扩展 `QuerySensorTrendTool` 统一负责统计、趋势、最新记录和可选明细；`GetEquipmentHealthTool` 负责时间范围、传感器类型发现、并发聚合和部分成功状态。保持独立 `query_sensor_trend` 默认返回明细的兼容行为。

**Tech Stack:** Python、asyncio、TimescaleDB、pytest、pytest-asyncio。

## Global Constraints

- 默认时间范围为服务端当前时间前 24 小时。
- `get_equipment_health` 自定义时间范围最大 7 天。
- 趋势只使用 `quality_code=0` 的有效数据，稳定阈值固定为 5%。
- 无时区时间按 `Asia/Shanghai` 解释并以带时区 ISO 8601 返回。
- 传感器类型最多 7 种，`readings_limit` 合法范围为 1–50。
- 不加入没有真实配置来源的阈值字段。

---

### Task 1: 扩展传感器摘要查询

**Files:**
- Modify: `mcp_server/tools/sensor.py`
- Test: `tests/mcp_server/test_sensor_tool.py`（若不存在则创建）

**Interfaces:**
- Produces `QuerySensorTrendTool._execute(..., include_readings: bool = True)`。
- 返回 `count`、`valid_count`、`anomaly_count`、固定 `stats`、`latest_*`、`trend`、`slope`、`trend_baseline`、`abnormal_time_range`，并按 `include_readings` 返回明细。

- [ ] 添加 `include_readings` 参数并保持默认值为 `True`。
- [ ] 增加时间标准化、两位小数格式化和固定字段组装辅助函数。
- [ ] 用数据库聚合/窗口查询获取全部记录数、有效统计、最新有效记录、最新原始记录、前后窗口均值/计数和异常范围；禁止把全量历史数据加载到 Python。
- [ ] 用查询时间中点分割窗口；以前半段均值绝对值计算相对变化率，5% 以下为 `stable`，不足数据返回 `unknown`。
- [ ] 计算按查询跨度每小时的 `slope`，并返回带单位字段。
- [ ] 无数据时返回 `null`/`unknown` 固定结构；仅在 `include_readings=True` 时查询最多 50 条明细。
- [ ] 编写测试覆盖有效/异常数据口径、空数据、单条数据、趋势临界值、最新异常记录和明细开关。
- [ ] 运行：`pytest tests/mcp_server/test_sensor_tool.py -q`，预期全部通过。

### Task 2: 实现健康工具参数和传感器发现

**Files:**
- Modify: `mcp_server/tools/health.py`
- Test: `tests/mcp_server/test_new_tools.py`

**Interfaces:**
- `_fetch_sensor_trends(equipment_id, sensor_types, start_time, end_time, include_readings, readings_limit)`。
- `_execute(..., start_time=None, end_time=None, detail_level="summary", readings_limit=20, ...)`。

- [ ] 校验 `detail_level`、`readings_limit`、时间格式、开始时间不晚于结束时间及最大 7 天跨度。
- [ ] 未指定类型时执行 `DISTINCT sensor_type` 自动发现，按 `MAX(time) DESC, sensor_type ASC` 排序，最多 7 种并记录截断警告。
- [ ] 指定类型去重保留首次顺序，去重后超过 7 种直接返回参数错误。
- [ ] 未传时间时由服务端计算最近 24 小时；无时区输入按 `Asia/Shanghai` 解释。
- [ ] 显式类型无数据时返回固定空摘要；自动发现只返回窗口内有数据的类型。
- [ ] 统一向每个 `query_sensor_trend` 调用传递时间范围和 `include_readings`。
- [ ] 更新现有并行测试，并新增默认摘要、明细、类型限制和时间校验测试。
- [ ] 运行：`pytest tests/mcp_server/test_new_tools.py -q`，预期全部通过。

### Task 3: 实现聚合错误契约

**Files:**
- Modify: `mcp_server/tools/health.py`
- Test: `tests/mcp_server/test_new_tools.py`

**Interfaces:**
- 顶层响应始终包含 `partial` 和 `warnings`。
- 传感器/子图失败保留其他结果；故障模式失败返回 `success=false, partial=true`。

- [ ] 使用 `asyncio.gather` 保留三个分支结果，不因单个失败取消其他查询。
- [ ] 为失败传感器项生成 `error`、`retryable`、`hint`；无数据不标记为失败。
- [ ] 故障模式失败时保留传感器和子图数据，设置 `success=false`；子图或传感器失败时设置 `success=true, partial=true`。
- [ ] 无警告时返回 `warnings=[]`；截断和部分失败写入结构化警告。
- [ ] 增加关键失败、补充查询失败和全成功契约测试。
- [ ] 运行：`pytest tests/mcp_server/test_new_tools.py -q`，预期全部通过。

### Task 4: 回归验证与契约文档

**Files:**
- Modify: `docs/superpowers/specs/2026-07-20-equipment-health-diagnostic-contract-design.md`（仅在实现发现契约差异时更新）
- Test: `tests/contract/test_mcp_tool_contracts.py`

- [ ] 运行传感器、健康工具和 MCP 契约测试。
- [ ] 运行相关全量测试：`pytest tests/mcp_server tests/contract -q`。
- [ ] 检查独立 `query_sensor_trend` 默认仍返回 `readings`，健康摘要默认不返回。
- [ ] 检查没有引入 linter 错误，并记录任何既有失败与本次变更无关的情况。
- [ ] 若契约字段或错误语义与规格不一致，先同步规格再修复实现或测试。

## 完成标准

- 默认健康诊断响应不包含 `readings`，但包含可解释的摘要和趋势基线。
- 明细按需返回且每种传感器不超过 50 条。
- 时间、有效数据、异常数据和趋势口径稳定可测试。
- 关键故障模式失败不会伪装成完整成功，其他查询结果不会无故丢失。
- 既有独立传感器趋势调用保持兼容。
