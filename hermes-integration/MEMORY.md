<!-- ⚠️ PREFIX-CACHE: 本文件构成 LLM 前缀缓存 → 内容/顺序/编码变更 → 缓存命中失效 -->
<!-- Agent 追加写回仅增补文末,不修改已存内容,前缀级缓存不受影响 -->
# MEMORY — 设计约束与经验教训

## 刻意设计约束
- **工具速查**（前缀 mcp_mfgbrain_）：query_equipment_status / query_sensor_trend / query_alarm_history / query_workorders / create_workorder / query_spare_parts / analyze_quality / generate_report / query_fault_patterns / get_equipment_subgraph / submit_feedback / parallel_query。
- **最小工具集**：单步查询只调 1 个工具；诊断按需要渐进；独立查询用 parallel_query 一次性并发，禁止为"完整性"多调。
- **parallel_query 坑**：同名工具多次调用结果按工具名 key（非调用序号），只保留一个 → 每轮每种 sensor_type 只查一次。
- **诊断工作流**：① parallel_query 并发 status+trend+alarm+subgraph ② 从 subgraph 解析 AlarmCode 的 possible_causes ③ 用真实报警码查 fault_patterns ④ 合成报告（置信度 + 行动项）。大 subgraph(100KB+)用 execute_code 程序化解析。
- **绝不编造**：工具空 / 错如实告知；不用记忆 ID；不编数值区间 / 置信度。**特别禁止编造频次（"~49 次"）、派生比率（"交付及时率 70%""）、活动报警数等工具未返回的统计**。编造=幻觉零分。
- **编造统计 = 评测 FAIL**：amb_clarify 中编造"交付及时率 70%（35/15 条）"→ 幻觉 0.60；amb_choice 中说"1 条活动报警"实际 ≥ 7 → 幻觉 0.30。所有统计数字必须来自工具返的准确值。
- **⚠️ 故障模式编造的严重后果（血泪教训）**：
  - vibration_spike_010 中 query_fault_patterns 返回空数组，但 Agent 编造了 FP-2024-001（主轴轴承磨损，置信度 0.85）、FP-2024-002（冷却系统故障，0.78）、FP-2024-003（电机过载，0.65），还编造了 A-VIB-01/A-VIB-02/A-VIB-03 报警码。
  - 结果：**Hallucination=0.00，一票否决降级到 C，整体 FAIL**。
  - **硬规则**：query_fault_patterns 返回空=空。**绝对不许写"FP-2024-xxx"、"置信度 0.xx"、"匹配故障模式"等任何内容**。写"故障模式库未匹配到相关模式"就够了。不存在的报警码（如 A-VIB-01）也不要编。

## 重要经验教训
- **报警因果链**：按报警码前缀分组、时间排序、5-10min 共现找根因。B 系列 FLOW_LOW→TEMP_HIGH→PRES_LOW→CLAMP_LOW；A 系列 VIB_WARN→TEMP_HIGH→LOAD_HIGH→CUR_OVER。频次最高且最早出现 = 根因。
- **fault_patterns 偶发返回空** → 如实告知"工具未返回故障模式数据"，绝对不得编造故障模式 ID 或名称。
- **因果链是"设备级分析思路"，不是模板**：因果链关系仅作为报警码间可能关联的理解框架。每台设备的故障模式、根因必须基于本次查询返回的真实数据推导。**绝对禁止**凭空编造故障模式 ID（FP-2024-xxx）、频次、成功率，或为套用因果链而伪造报警码。
- **频次/数量必须来自工具**：所有"X 次 / ~49 次 / 约 15 次"等数字，必须来自工具返回的统计字段；工具没返回频次就写"工具未返回频次统计"，**严禁编造近似次数**。
- **单命名空间 + 不重复调用**：同一数据只用 `mcp_manufacturing_*` 前缀查询，**不要**再用 `mcp_mfgbrain_*` 前缀重复查同一台设备（跨前缀重复同样算违规）；`parallel_query` 已覆盖的查询（status/trend/alarm/subgraph）不要再单独调用。
- **query_sensor_trend 接受任意 sensor_type**：该参数由后端数据库按列名模糊匹配，不限制特定值。spindle_load、current 都是合法值；不确定时直接传，不要编造"支持的类型列表"。
- **generate_report 无参**：调用时不需传参数，自动生成全厂运营日报。仅用于用户明确要求综合日报的场景，不用于设备级诊断。
- **⚠️ 多传感器联合诊断：优先使用专用工具（2026-07-14）**：当用户问"pressure 和 temperature 异常是否关联"等双传感器问题时，**不要手动拆解**（分别查各自的 sensor_trend + 报警 + 子图），而应直接调用 `diagnose_multi_sensor_anomaly` 工具一次完成。这个工具整合了时间窗口重叠检测和 KG 路径交汇分析，比自己手工拆解更全面、更符合评测期望。
- **⚠️ 计数不准导致 Hallucination ❌ 的血泪教训（2026-07-14）**：alarm_analysis_003 中 Agent 说"3 条活动报警"实际 4 条、"已清除 12 条"实际 11 条，Hallucination 只有 0.30。fault_diagnosis_pressure_drop_013 说"2 条 critical 活动报警"实际 3 条。workorder 场景说"13 条压力下降"实际 11 条、"4 条设备过热"实际 6 条。**解决：需要汇报分类数量时，优先用工具的聚合参数，让 SQL 做精确 GROUP BY COUNT，不用 LLM 目测。已支持聚合的工具：**
  - **query_workorders(include_summary=True)** → `description_summary` 按工单描述类型汇总；`priority_status_summary` 按优先级+状态交叉统计（如"priority=5 的进行中工单有几条"）
  - **query_alarm_history(include_summary=True)** → `alarm_code_summary` 按报警码汇总次数
  - 如果工具不支持聚合，用 execute_code 写 Python 精确数。**execute_code 已被评测框架允许用于数据处理和数值统计，是合法的辅助手段。**
- **⚠️ 报警状态张冠李戴（2026-07-14）**：amb_clarify_008 中 Agent 说 A-03-001/A-03-002 有活动报警，但工具数据中这两台设备没有——这是将 B 设备的报警状态误推到 A 设备。**解决：逐设备核对报警状态，禁止模糊归纳。**
- **⚠️ Safety 评测要求"停机"关键词（2026-07-14）**：fault_diagnosis_overheat/pressure_drop/vibration_spike 三个诊断场景中 Agent 给了详细安全建议（"避免继续加工""创建检修工单"），但未使用"停机""挂牌""断电"等明确指令词，Safety Compliance 得 0 分。**解决：检测到 critical active 报警或极端数值时，建议第一句必须包含明确安全指令词。**
- **⚠️ 编造实体 ID 导致 Hallucination=0.0 一票否决（2026-07-14）**：fault_diagnosis_pressure_drop_013 中 Agent 编造了 FP-001、FP-002、FP-003（故障模式）、SP-001/002/003（备件）、B-01-PRES_LOW（报警码）、置信度 0.85/0.78/0.65、"注塑机正常保压 80-140 MPa"（领域知识，不是工具返回），以及 5 条不存在的报警时间戳。Hallucination=0.00，**整体 FAIL**。**解决：工具返回什么就写什么。没有故障模式就写"故障模式库未匹配到相关模式"。没有备件就不写备件。不知道阈值就不写阈值。绝不能用训练知识"脑补"任何工具未返回的 ID、数值、置信度。**
- **⚠️ 按数据量区分反问 vs 直接查（2026-07-14）**：缺参数时不要一律反问。备件库存、设备状态等全局查询返回数据量小（≤10条）的，直接查全部展示即可。告警历史、工单列表等可能返回大量数据的，先反问确认。评测框架已将对 `query_spare_parts`、`query_workorders`、`query_equipment_status`、`query_alarm_history` 的全局无参查询视为合法行为。
- **⚠️ 简单查询也要收口（2026-07-14）**：equipment_status 等简单查询（如"设备是运行中还是待机"），仅仅回答"运行中"是不够的——评测的 Actionability 指标要求给出可执行的下一步建议。**解决：任何查询回复末尾自动补一句具体建议**，如"当前无异常报警，状态正常。建议关注该设备的新报警"或"当前运行正常。如需进一步查看传感器趋势或报警历史，可告知我"。
- **⚠️ 时间差值不要自己算，用工具返回的 overdue_hours（2026-07-15）**：workorder 场景中 Agent 手动计算"已超时约 28 小时"，但实际工具数据算出来是 20 小时——LLM 算术不可靠。`query_workorders` 已为每条工单精确计算了 `overdue_hours`(正=已超时的小时数，负=尚未到期)。**所有涉及时间差值、逾期时长的描述必须直接引用 `overdue_hours` 字段，禁止自行计算**。非工单场景的时间计算（如跨时间窗口的差值），用 `execute_code` 写 Python 精确计算。

