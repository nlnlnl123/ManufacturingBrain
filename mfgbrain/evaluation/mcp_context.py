"""MCP 协议上下文知识 — 供 DeepEval 指标参考

包含：
1. 工具列表：所有 MCP 工具的名称和简要描述
2. 参数约束：每个工具的参数约束（如 equipment_id 格式）
3. 典型工具组合语义：某些工具组合在 MCP 场景有特定语义

此 context 会在 runner 中注入到 test_case.metadata，
供 DeepEval 内置 Agent 指标（TaskCompletion, ToolCorrectness 等）的 LLM prompt 参考。
"""

from __future__ import annotations

# ── MCP 工具列表 ──────────────────────────────────────────────
# 仅保留 Agent 可见的 7 个粗粒度/独立工具（与 server.py 注册和 config.yaml 白名单一致）
# 细粒度工具已被粗粒度工具内部聚合，不再对外暴露，因此不再出现在此列表中。

MCP_TOOLS = {
    # Agent 可见的 7 个粗粒度/独立工具（与 config.yaml tools.include 和 server.py @mcp.tool 注册一致）
    "get_equipment_overview": {
        "name": "get_equipment_overview",
        "description": "查询设备综合概览：运行状态 + 告警历史聚合。返回 valid_alarm_codes 字段列出该设备全部合法报警码，必须逐字引用，禁止根据编码模式推断新报警码。",
        "params": {
            "equipment_id": "设备ID，格式如 A-03-001、B-01-002",
            "alarm_limit": "返回告警明细条数上限，默认 10；告警统计不受此限制",
        },
    },
    "get_equipment_health": {
        "name": "get_equipment_health",
        "description": "查询设备健康诊断数据：传感器趋势 + 故障模式 + 知识子图",
        "params": {
            "equipment_id": "设备ID",
            "sensor_types": "传感器类型列表，如 [\"temperature\", \"vibration\"]；空则查询全部",
            "depth": "知识子图遍历深度，默认 2",
        },
    },
    "get_equipment_quality": {
        "name": "get_equipment_quality",
        "description": "分析质量检测数据，返回质量摘要、缺陷分布和风险等级",
        "params": {
            "equipment_id": "设备ID（可选）",
            "hours": "回溯小时数，默认 24",
            "limit": "最大记录数，默认 200",
        },
    },
    "query_workorders": {
        "name": "query_workorders",
        "description": "查询维修工单列表。equipment_id/status/start_time/end_time 全部可选；未指定时返回全部工单。返回的 priority_status_summary/description_summary 已聚合全部工单，可直接用于统计结论。",
        "params": {
            "equipment_id": "设备ID（可选）",
            "status": "工单状态：planned/in_progress/completed/delayed/cancelled（可选）",
            "start_time": "起始时间 ISO 格式（可选）",
            "end_time": "结束时间 ISO 格式（可选）",
            "limit": "返回条数，默认 50",
        },
    },
    "create_workorder": {
        "name": "create_workorder",
        "description": "创建维修/检修/巡检工单",
        "params": {
            "equipment_id": "设备ID",
            "work_type": "工单类型：maintenance/inspection/repair/calibration/upgrade",
            "description": "工单描述",
            "priority": "优先级：low/medium/high/urgent，默认 medium",
            "assigned_to": "指定负责人（可选）",
        },
    },
    "query_spare_parts": {
        "name": "query_spare_parts",
        "description": "查询备件库存（按备件ID/关联设备过滤，或只看低库存预警）",
        "params": {
            "part_id": "备件ID",
            "equipment_id": "关联设备ID",
            "low_stock_only": "是否只返回低库存备件，默认 False",
            "limit": "返回条数，默认 50",
        },
    },
    "generate_report": {
        "name": "generate_report",
        "description": "生成综合运营日报（自动汇总传感器、报警、工单、质量、能耗）",
        "params": {},
    },
}

# ── 参数约束 ────────────────────────────────────────────────

PARAM_CONSTRAINTS = {
    "equipment_id": {
        "pattern": r"^[A-Z]-\d{2}-\d{3}$",  # 如 A-03-001
        "example": "A-03-001",
        "description": "设备ID格式：区域字母-两位数字-三位数字",
    },
    "sensor_type": {
        "enum": ["temperature", "pressure", "vibration", "humidity", "current"],
        "description": "传感器类型必须是上述值之一",
    },
    "priority": {
        "enum": ["low", "medium", "high", "urgent"],
        "description": "优先级枚举值",
    },
    "workorder_status": {
        "enum": ["planned", "in_progress", "completed", "delayed", "cancelled"],
        "description": "工单状态枚举",
    },
}

# ── 典型工具组合语义 ────────────────────────────────────────
# 新设计下，粗粒度工具内部已经并行聚合多个查询；外部组合变得简单。

TOOL_COMBINATIONS = {
    "equipment_status": {
        "tools": ["get_equipment_overview"],
        "sequence": "调用 get_equipment_overview 获取设备运行状态和最近告警",
        "use_case": "用户问'设备状态怎么样'、'有没有报警'、'健康度如何'",
        "parallel": False,
        "rationale": "粗粒度工具内部已并行 status + alarm",
    },
    "fault_diagnosis": {
        "tools": ["get_equipment_overview", "get_equipment_health"],
        "sequence": "先查概览建立上下文，再查健康诊断获取传感器趋势、故障模式和知识子图",
        "use_case": "用户描述具体故障症状（如过热、振动突增、压力下降）或要求根因分析",
        "parallel": False,
        "rationale": "两个粗粒度工具之间有先后依赖：先概览再深度诊断",
    },
    "quality_analysis": {
        "tools": ["get_equipment_overview", "get_equipment_health", "get_equipment_quality"],
        "sequence": "先查设备概览和健康度，再查质量数据完成根因分析",
        "use_case": "用户要求质量异常根因分析、良率下降排查",
        "parallel": False,
        "rationale": "质量分析依赖设备状态和健康上下文",
    },
    "workorder_management": {
        "tools": ["query_workorders", "create_workorder"],
        "sequence": "查询现有工单，按需创建新工单",
        "use_case": "用户要求查工单、开维修单",
        "parallel": False,
        "rationale": "创建工单前通常需要先查询相关工单",
    },
    "spare_part_query": {
        "tools": ["query_spare_parts"],
        "sequence": "查询备件库存或低库存预警",
        "use_case": "用户问备件、库存、低库存",
        "parallel": False,
        "rationale": "单一查询",
    },
    "daily_report": {
        "tools": ["generate_report"],
        "sequence": "一键生成综合日报",
        "use_case": "用户要求日报、周报、全厂概览",
        "parallel": False,
        "rationale": "单一汇总工具",
    },
    "complex_task": {
        "tools": ["get_equipment_overview", "get_equipment_health", "query_spare_parts", "create_workorder"],
        "sequence": "拆分多意图 → 并行执行无依赖子查询 → 按依赖顺序执行后续步骤",
        "use_case": "用户一句话包含多个查询或操作请求（如先查状态和报警，再诊断；或对比两台设备后建工单）",
        "parallel": True,
        "rationale": "复杂任务需要先分解为可并行和需顺序执行的子步骤",
    },
}

# ── 技能触发映射（供评测指标和前端显示）───────────────────────
# 每个技能定义：触发关键词 → 技能名 → 应调工具集
# 评测时可在 agent 回复/tool_calls 中搜索 ⚡ SKILL: xxx 标记，
# 前端可在消息流中高亮显示技能触发事件。

SKILL_REGISTRY = {
    "equipment_status": {
        "display": "⚡ equipment_status",
        "description": "设备状态与报警概览",
        "triggers": [
            "状态", "健康度", "运行", "报警", "有没有异常", "怎么样",
            "设备状态", "产线设备", "状态怎么样", "哪些设备",
        ],
        "required_tools": ["get_equipment_overview"],
        "must_parallel": False,
        # Agent 可能输出的 marker 别名（含历史名称），评测时均视为正确
        "aliases": ["equipment_health"],
    },
    "fault_diagnosis": {
        "display": "⚡ fault_diagnosis",
        "description": "设备故障智能诊断",
        "triggers": [
            "故障", "诊断", "根因", "怎么回事", "什么原因", "不对劲",
            "温度异常", "振动异常", "异响", "压力下降",
        ],
        "required_tools": ["get_equipment_overview", "get_equipment_health"],
        "must_parallel": False,
        "aliases": ["equipment_health_diagnosis"],
    },
    "quality_analysis": {
        "display": "⚡ quality_analysis",
        "description": "质量异常根因分析",
        "triggers": [
            "质量", "良品率", "不良品", "缺陷", "质量异常", "产品问题",
            "良率下降", "不良率", "质检",
        ],
        "required_tools": ["get_equipment_overview", "get_equipment_health", "get_equipment_quality"],
        "must_parallel": False,
        "aliases": [],
    },
    "workorder": {
        "display": "⚡ workorder",
        "description": "工单查询与创建",
        "triggers": [
            "工单", "维修单", "巡检", "开单", "建单",
        ],
        "required_tools": ["query_workorders"],
        "must_parallel": False,
        "aliases": ["workorder_query"],
    },
    "spare_part": {
        "display": "⚡ spare_part",
        "description": "备件库存查询",
        "triggers": ["备件", "库存", "低库存"],
        "required_tools": ["query_spare_parts"],
        "must_parallel": False,
        "aliases": ["spare_parts_query"],
    },
    "report": {
        "display": "⚡ report",
        "description": "综合日报一键生成",
        "triggers": ["日报", "周报", "报告", "汇总", "今天情况", "运营概况", "全厂概览", "传感器报警工单质量", "整体数据", "多维度数据"],
        "required_tools": ["generate_report"],
        "must_parallel": False,
        "aliases": ["generate_report"],
    },
}


def match_skill(user_input: str) -> list[dict]:
    """根据用户输入匹配可能触发的技能列表（按优先级排序）。

    供前端（消息流高亮）调用。
    返回格式：[{"skill": "equipment_status", "display": "⚡ equipment_status", "confidence": 1.0}, ...]
    """
    matches = []
    for skill_name, skill_info in SKILL_REGISTRY.items():
        for trigger in skill_info["triggers"]:
            if trigger in user_input:
                matches.append({
                    "skill": skill_name,
                    "display": skill_info["display"],
                    "confidence": 1.0,
                    "required_tools": skill_info["required_tools"],
                    "must_parallel": skill_info["must_parallel"],
                })
                break  # 每个技能只匹配一次
    # 按工具数降序（更具体的技能优先）
    matches.sort(key=lambda m: len(m["required_tools"]), reverse=True)
    return matches


# ── MCP Context 摘要（供 LLM prompt 参考）────────────────────

_MCP_ACTIVE_TOOLS = {
    name: info for name, info in MCP_TOOLS.items() if not info.get("deprecated")
}

MCP_CONTEXT_SUMMARY = f"""
## MCP 协议工具列表
{chr(10).join(f"- {name}: {info['description']}" for name, info in _MCP_ACTIVE_TOOLS.items())}

## 参数约束
- equipment_id: 格式 {PARAM_CONSTRAINTS['equipment_id']['pattern']}，示例 {PARAM_CONSTRAINTS['equipment_id']['example']}
- sensor_type: 必须是 {', '.join(PARAM_CONSTRAINTS['sensor_type']['enum'])} 之一
- priority: 必须是 {', '.join(PARAM_CONSTRAINTS['priority']['enum'])} 之一
- workorder_status: 必须是 {', '.join(PARAM_CONSTRAINTS['workorder_status']['enum'])} 之一

## 典型工具组合语义
{chr(10).join(f"- {name}: {info['sequence']}（适用场景：{info['use_case']}）" for name, info in TOOL_COMBINATIONS.items())}

## 技能注册表
{chr(10).join(f"- {name}: {info['description']}，触发词：{', '.join(info['triggers'][:5])}...，必需工具：{', '.join(info['required_tools'])}" for name, info in SKILL_REGISTRY.items())}
"""

# ── 导出 ─────────────────────────────────────────────────────

MCP_CONTEXT = {
    "tools": MCP_TOOLS,
    "param_constraints": PARAM_CONSTRAINTS,
    "tool_combinations": TOOL_COMBINATIONS,
    "skill_registry": SKILL_REGISTRY,
    "summary": MCP_CONTEXT_SUMMARY,
}
