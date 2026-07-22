# 设备健康诊断优先契约设计

## 1. 背景与目标

`get_equipment_health` 聚合传感器趋势、故障模式和设备子图。默认携带原始 `readings` 会造成响应体积膨胀，也使一次诊断的输出不稳定。

目标：

- 默认返回足以完成常规诊断的传感器统计摘要；
- 固定优先保留 `fault_patterns` 和关键安全摘要；
- 原始点位按需返回，避免默认响应过大；
- 保持独立调用 `query_sensor_trend` 的兼容性。

## 2. 对外契约

采用“诊断摘要 + 按需明细”契约。

### 2.1 `get_equipment_health` 参数

- `equipment_id`：必填；
- `sensor_types`：可选，显式指定 1–7 种类型；重复值去重并保留首次出现顺序；
- `start_time`、`end_time`：可选，未传时服务端查询最近 24 小时；无时区输入按 `Asia/Shanghai` 解释；最大时间跨度 7 天，非法范围直接返回参数错误；
- `detail_level`：`summary` 或 `readings`，默认 `summary`；
- `readings_limit`：默认 20，必须为 1–50 的整数，按每种传感器分别限制。

显式传入 `sensor_types` 时不执行自动发现。未传时，先在查询范围内发现类型，按 `MAX(time) DESC, sensor_type ASC` 排序，最多保留 7 种；超过 7 种时返回 `partial=true` 和警告。

### 2.2 默认传感器摘要

默认不返回 `readings`。每个 `sensor_trends` 项显式返回 `sensor_type`，并包含：

- `count`：全部原始记录数；
- `valid_count`：`quality_code=0` 的有效记录数；
- `anomaly_count`：`quality_code!=0` 的记录数；
- `stats.avg/max/min`：仅有效记录，统一保留两位小数；
- `latest_value/latest_time`：最近一条有效记录，值保留两位小数；
- `latest_quality_code/latest_raw_time`：最近一条原始记录的质量码及其时间；
- `trend`：`rising`、`falling`、`stable` 或 `unknown`；
- `slope`：按原始单位/小时计算，保留两位小数；
- `unit`、`slope_unit`；
- `trend_baseline`；
- `abnormal_time_range`。

无有效数据时保留固定字段：数值和时间字段为 `null`，`stats` 的三个成员为 `null`，`trend` 为 `unknown`，`slope` 为 `null`。显式指定但无数据的类型增加 `data_status: "no_data"`；自动发现不会返回窗口内无数据的类型。

### 2.3 按需明细

`detail_level="readings"` 时，每个传感器项额外返回最多 `readings_limit` 条点位。明细按传感器类型分别返回，服务端仍限制单类最多 50 条。

`get_equipment_health` 只暴露 `detail_level`；内部映射为 `query_sensor_trend(include_readings=False/True)`。独立调用 `query_sensor_trend` 时新增 `include_readings: bool = True`，保留现有默认行为。

## 3. 指标与时间口径

- 默认范围：服务端当前时间向前 24 小时；不自动扩大历史范围；
- 趋势窗口：按查询范围中点划分前后两个窗口；两段只使用有效记录；
- 趋势：以前半段均值绝对值为分母，变化率低于 5% 为 `stable`，达到 5% 后按方向判定；前半段均值为零时按边界规则处理；任一窗口无有效数据则为 `unknown`；
- `slope=(后半段均值-前半段均值)/查询范围小时数`；跨度无效时为 `null`；
- `trend_baseline` 包含 `first_window_avg`、`first_window_count`、`second_window_avg`、`second_window_count`、带符号的 `relative_change`、`window_hours`；均值两位小数，变化率四位小数；
- `abnormal_time_range` 为 `{first_time,last_time,count}`，统计所有质量异常记录；无异常为 `null`；
- 时间字段统一为带 `+08:00` 的 ISO 8601；数据库无时区值和用户无时区输入均按 `Asia/Shanghai` 处理；
- 不加入 `threshold_status`、`exceedance_count`，当前没有真实阈值配置来源。

## 4. 聚合、错误与优先级

顶层始终返回 `partial` 和 `warnings`；无警告时 `warnings: []`。全部查询成功时 `partial=false`。

- `fault_patterns` 是关键结果，失败时仍执行其他查询，返回 `success=false`、`partial=true`，并保留已成功结果；
- 传感器或 `subgraph` 失败时保留其他结果，返回 `success=true`、`partial=true`，失败项包含 `error`、`retryable`、`hint`；
- 无传感器数据是正常业务状态，不视为失败；
- 非法 `detail_level`、`readings_limit`、时间范围或超过 7 种显式类型时直接返回参数错误；
- 输出预算不足时，优先保留 `fault_patterns`、安全摘要和传感器摘要，优先压缩 `readings`。

## 5. 实现约束

先发现类型，再按类型并发调用扩展后的 `query_sensor_trend`，避免重复统计 SQL。统计、异常计数、最新值、趋势和斜率统一由传感器工具计算；数据库侧使用窗口函数或聚合查询获取最新有效记录、最新原始记录、窗口统计和异常时间范围，Python 只组装结果。

## 6. 测试要求

覆盖默认无 `readings`、按需明细及上限、时间范围和参数校验、类型发现与稳定排序、去重、部分成功、关键失败、空数据、有效/异常数据口径、趋势临界值、斜率和时间序列化；同时确保既有 `query_sensor_trend` 独立调用测试继续通过。

## 7. 非目标

不改变故障模式匹配算法、子图查询逻辑或阈值配置体系，不删除 `query_sensor_trend` 的明细能力。
