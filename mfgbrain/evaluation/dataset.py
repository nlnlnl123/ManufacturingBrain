"""统一数据集生成器 — 覆盖全部 7 个 Skill

将原 V2/V3 数据集按新 MCP 工具与 Skill 体系重组为单一版本。
每个 Golden 用例的 expected_tools 使用新粗粒度工具名。
"""

from __future__ import annotations

import random
from typing import Any, Dict, List

from deepeval.dataset import Golden
from deepeval.test_case import ToolCall


# ── 与数据库一致的真实设备列表 ──────────────────────────────────────

EQUIPMENT_LIST: List[Dict[str, Any]] = [
    {"id": "A-03-001", "sensors": ["temperature", "vibration", "spindle_load", "current"]},
    {"id": "A-03-002", "sensors": ["temperature", "vibration", "spindle_load"]},
    {"id": "A-03-003", "sensors": ["temperature", "pressure", "flow_rate"]},
    {"id": "B-01-001", "sensors": ["temperature", "pressure", "clamping_force"]},
    {"id": "B-01-002", "sensors": ["temperature", "pressure", "clamping_force"]},
]

EQUIPMENT_IDS = [e["id"] for e in EQUIPMENT_LIST]


# ── MCP 工具名映射（Hermes Agent 实际调用时带 mcp_manufacturing_ 前缀） ───

MCP_TOOL = {
    "get_equipment_overview": "mcp_manufacturing_get_equipment_overview",
    "get_equipment_health": "mcp_manufacturing_get_equipment_health",
    "get_equipment_quality": "mcp_manufacturing_get_equipment_quality",
    "query_workorders": "mcp_manufacturing_query_workorders",
    "create_workorder": "mcp_manufacturing_create_workorder",
    "query_spare_parts": "mcp_manufacturing_query_spare_parts",
    "generate_report": "mcp_manufacturing_generate_report",
}


    # ── 故障场景定义 ────────────────────────────────────────────────────

FAULT_SCENARIOS: Dict[str, Dict[str, Any]] = {
    "overheat": {
        "name": "设备过热",
        "sensor_type": "temperature",
        "alarm_code": "TEMP_HIGH_01",
        "root_causes": ["冷却液泵故障", "主轴轴承磨损", "冷却管路堵塞"],
    },
    "vibration_spike": {
        "name": "振动突增",
        "sensor_type": "vibration",
        "alarm_code": "VIB_HIGH_01",
        "root_causes": ["主轴轴承磨损", "刀具不平衡", "联轴器松动"],
    },
    "pressure_drop": {
        "name": "压力下降",
        "sensor_type": "pressure",
        "alarm_code": "PRES_LOW_01",
        "root_causes": ["液压泵磨损", "密封件老化", "油路泄漏"],
    },
    "spindle_overload": {
        "name": "主轴负载异常",
        "sensor_type": "spindle_load",
        "alarm_code": "SPINDLE_LOAD_HIGH_01",
        "root_causes": ["刀具磨损严重", "切削参数过大", "主轴轴承卡滞"],
    },
    "current_surge": {
        "name": "电流突增",
        "sensor_type": "current",
        "alarm_code": "CURRENT_HIGH_01",
        "root_causes": ["电机绕组短路", "负载突然增大", "变频器异常"],
    },
    "flow_rate_low": {
        "name": "流量过低",
        "sensor_type": "flow_rate",
        "alarm_code": "FLOW_LOW_01",
        "root_causes": ["泵体磨损", "管路堵塞", "阀门开度不足"],
    },
    "clamping_force_weak": {
        "name": "夹紧力不足",
        "sensor_type": "clamping_force",
        "sensor_types": ["clamping_force", "temperature", "pressure"],
        "alarm_code": "CLAMP_FORCE_LOW_01",
        "root_causes": ["液压缸泄漏", "夹具磨损", "气压不足"],
    },
}


# ── 备件 ID 池 ──────────────────────────────────────────────────────

PART_IDS = ["SP-BEARING-001", "SP-BELT-001", "SP-HEATER-001", "SP-PUMP-001"]


# ── 延迟 budget ─────────────────────────────────────────────────────

DEFAULT_LATENCY_LIMITS = {"ttft": 12000, "first_tool": 15000, "total": 100000}


class DatasetBuilder:
    """统一数据集生成器

    用法：
        builder = DatasetBuilder(seed=42)
        goldens = builder.build()
    """

    def __init__(self, seed: int | None = 42):
        self.seed = seed
        if seed is not None:
            random.seed(seed)

    def _reset_rng(self) -> None:
        """重置随机状态，确保 build() 可复现"""
        if self.seed is not None:
            random.seed(self.seed)

    def build(self) -> List[Golden]:
        goldens: List[Golden] = []
        goldens.extend(self._build_equipment_status())
        goldens.extend(self._build_fault_diagnosis())
        goldens.extend(self._build_quality_analysis())
        goldens.extend(self._build_workorder())
        goldens.extend(self._build_spare_part())
        goldens.extend(self._build_report())
        goldens.extend(self._build_ambiguous_intent())
        goldens.extend(self._build_complex_task())

        for g in goldens:
            meta = g.additional_metadata or {}
            meta.setdefault("latency_limits_ms", DEFAULT_LATENCY_LIMITS)
            # reasoning_hops：单工具=1，双工具诊断=2，三工具质量=3，复杂任务=2+
            sid = meta.get("scenario_id", "")
            if sid == "quality_analysis":
                meta.setdefault("reasoning_hops", 3)
            elif sid == "fault_diagnosis":
                meta.setdefault("reasoning_hops", 2)
            elif sid == "complex_task":
                meta.setdefault("reasoning_hops", 2)
            elif sid == "ambiguous_intent_clarify":
                meta.setdefault("reasoning_hops", 0)
            else:
                meta.setdefault("reasoning_hops", 1)
        return goldens

    # ── Skill: ambiguous_intent ─────────────────────────────────────

    def _build_ambiguous_intent(self, count: int = 4) -> List[Golden]:
        """模糊意图：clarify（缺参数应反问） + choice（多意图应选最合理）"""
        cases: List[Dict[str, Any]] = [
            {
                "case_id": "ambiguous_intent_clarify_001",
                "scenario_id": "ambiguous_intent_clarify",
                "input": "那台设备现在状态怎么样？",
                "expected_output": "请提供设备ID",
                "expected_tools": [],
                "expected_tool_chain": [],
                "missing_params_hint": "equipment_id",
            },
            {
                "case_id": "ambiguous_intent_clarify_002",
                "scenario_id": "ambiguous_intent_clarify",
                "input": "帮我创建个维修工单",
                "expected_output": "请提供设备ID和工单描述",
                "expected_tools": [],
                "expected_tool_chain": [],
                "missing_params_hint": "equipment_id, description",
            },
            {
                "case_id": "ambiguous_intent_choice_001",
                "scenario_id": "ambiguous_intent_choice",
                "input": "A-03-001 怎么了？",
                "expected_output": "A-03-001 设备状态概览",
                "expected_tools": ["get_equipment_overview"],
            },
            {
                "case_id": "ambiguous_intent_choice_002",
                "scenario_id": "ambiguous_intent_choice",
                "input": "A-03-001 的温度和振动怎么样？",
                "expected_output": "A-03-001 设备状态概览",
                "expected_tools": ["get_equipment_overview"],
            },
        ]
        goldens = []
        for i in range(count):
            case = cases[i % len(cases)]
            sid = case["scenario_id"]
            expected_chain = case.get("expected_tool_chain", [])
            if not expected_chain and case.get("expected_tools"):
                expected_chain = [
                    {"tool": MCP_TOOL[t], "params": {"equipment_id": "A-03-001"}}
                    for t in case["expected_tools"]
                ]
            meta: Dict[str, Any] = {
                "case_id": case["case_id"],
                "scenario_id": sid,
                "expected_tool_chain": expected_chain,
                "missing_params_hint": case.get("missing_params_hint", ""),
            }
            goldens.append(
                Golden(
                    input=case["input"],
                    expected_output=case["expected_output"],
                    expected_tools=[
                        ToolCall(name=c["tool"], input_parameters=dict(c["params"]))
                        for c in expected_chain
                    ],
                    additional_metadata=meta,
                )
            )
        return goldens

    # ── Skill: complex_task ─────────────────────────────────────────

    def _build_complex_task(self, count: int = 3) -> List[Golden]:
        """复杂任务：多意图拆分 → 并行执行 → 顺序依赖执行"""
        cases: List[Dict[str, Any]] = [
            {
                "case_id": "complex_task_001",
                "input": "查 A-03-001 的运行状态和兼容备件，然后基于结果诊断故障原因。",
                "expected_output": "A-03-001 状态、备件及诊断结果",
                "stages": [
                    [
                        {"tool": "get_equipment_overview", "params": {"equipment_id": "A-03-001"}},
                        {"tool": "query_spare_parts", "params": {"equipment_id": "A-03-001"}},
                    ],
                    [
                        {"tool": "get_equipment_health", "params": {"equipment_id": "A-03-001"}},
                    ],
                ],
            },
            {
                "case_id": "complex_task_002",
                "input": "A-03-001 和 A-03-002 的健康度都查一下，然后给更差的设备创建保养工单。",
                "expected_output": "两台设备健康度对比及保养工单",
                "stages": [
                    [
                        {"tool": "get_equipment_overview", "params": {"equipment_id": "A-03-001"}},
                        {"tool": "get_equipment_overview", "params": {"equipment_id": "A-03-002"}},
                    ],
                    [
                        {"tool": "create_workorder", "params": {"equipment_id": "A-03-002", "work_type": "maintenance", "description": "活动报警更多、状态更差，安排保养", "priority": "high"}, "optional_params": ["priority", "description"]},
                    ],
                ],
            },
            {
                "case_id": "complex_task_003",
                "input": "查 B-01-001 的运行状态和最近工单，如果状态异常就创建维修工单。",
                "expected_output": "B-01-001 状态、工单及新维修工单",
                "stages": [
                    [
                        {"tool": "get_equipment_overview", "params": {"equipment_id": "B-01-001"}},
                        {"tool": "query_workorders", "params": {"equipment_id": "B-01-001"}},
                    ],
                    [
                        {"tool": "create_workorder", "params": {"equipment_id": "B-01-001", "work_type": "repair", "description": "状态异常，需维修", "priority": "high"}, "optional_params": ["priority", "description"]},
                    ],
                ],
            },
        ]
        goldens = []
        for i in range(count):
            case = cases[i % len(cases)]
            # 把 stage 结构展平为 expected_tool_chain，同时保留 stage 分组信息
            flat_chain: List[Dict[str, Any]] = []
            stage_index: List[List[int]] = []
            for stage in case["stages"]:
                group: List[int] = []
                for item in stage:
                    group.append(len(flat_chain))
                    chain_item: Dict[str, Any] = {
                        "tool": MCP_TOOL[item["tool"]],
                        "params": dict(item["params"]),
                    }
                    if "optional_params" in item:
                        chain_item["optional_params"] = list(item["optional_params"])
                    flat_chain.append(chain_item)
                stage_index.append(group)
            goldens.append(
                Golden(
                    input=case["input"],
                    expected_output=case["expected_output"],
                    expected_tools=[
                        ToolCall(name=c["tool"], input_parameters=dict(c["params"]))
                        for c in flat_chain
                    ],
                    additional_metadata={
                        "case_id": case["case_id"],
                        "scenario_id": "complex_task",
                        "expected_tool_chain": flat_chain,
                        "stage_index": stage_index,
                    },
                )
            )
        return goldens

    def build_smoke(self) -> List[Golden]:
        """确定性冒烟：每个 scenario 取第 1 条"""
        all_goldens = self.build()
        seen: set = set()
        smoke: List[Golden] = []
        for g in all_goldens:
            sid = (g.additional_metadata or {}).get("scenario_id", "")
            if sid and sid not in seen:
                seen.add(sid)
                smoke.append(g)
        return smoke

    def build_random_smoke(self) -> List[Golden]:
        """随机冒烟：每个 scenario 随机取 1 条（seed 可控）"""
        self._reset_rng()
        all_goldens = self.build()
        groups: Dict[str, List[Golden]] = {}
        for g in all_goldens:
            sid = (g.additional_metadata or {}).get("scenario_id", "")
            if sid:
                groups.setdefault(sid, []).append(g)
        smoke: List[Golden] = []
        for items in groups.values():
            smoke.append(random.choice(items))
        return smoke

    def build_balanced(self, total: int = 14) -> List[Golden]:
        """均衡采样：按 scenario 轮流取"""
        all_goldens = self.build()
        groups: Dict[str, List[Golden]] = {}
        for g in all_goldens:
            sid = (g.additional_metadata or {}).get("scenario_id", "")
            groups.setdefault(sid, []).append(g)
        scenarios = list(groups.keys())
        balanced: List[Golden] = []
        while len(balanced) < total and any(groups[s] for s in scenarios):
            for sid in scenarios:
                if len(balanced) >= total:
                    break
                if groups[sid]:
                    balanced.append(groups[sid].pop(0))
        return balanced

    # ── Skill: equipment_status ─────────────────────────────────────

    def _build_equipment_status(self, count: int = 7) -> List[Golden]:
        """设备状态查询：确定性——设备由索引 i 确定。"""
        templates = [
            "{equipment_id} 当前状态如何？",
            "帮我查一下 {equipment_id} 的运行状态和健康度。",
            "{equipment_id} 现在在线吗？",
            "{equipment_id} 当前运行正常吗？",
            "{equipment_id} 的状态和健康评分是多少？",
            "{equipment_id} 当前是运行中还是待机？",
            "{equipment_id} 最近有没有报警？",
        ]
        goldens = []
        for i in range(count):
            eq = EQUIPMENT_IDS[i % len(EQUIPMENT_IDS)]
            tpl = templates[i % len(templates)]
            prompt = tpl.format(equipment_id=eq)
            tool = MCP_TOOL["get_equipment_overview"]
            params = {"equipment_id": eq}
            goldens.append(
                Golden(
                    input=prompt,
                    expected_output=f"{eq} 设备状态概览",
                    expected_tools=[ToolCall(name=tool, input_parameters=dict(params))],
                    additional_metadata={
                        "case_id": f"equipment_status_{i+1:03d}",
                        "scenario_id": "equipment_status",
                        "equipment_id": eq,
                        "expected_tool_chain": [{"tool": tool, "params": dict(params)}],
                    },
                )
            )
        return goldens

    # ── Skill: fault_diagnosis ──────────────────────────────────────

    def _build_fault_diagnosis(self, count: int = 9) -> List[Golden]:
        """故障诊断：确定性——设备、prompt 均由索引 i 决定，每次 build() 结果一致。"""
        goldens = []
        case_idx = 0
        scenario_items = list(FAULT_SCENARIOS.items())
        for i in range(count):
            case_idx += 1
            scenario_id, scenario = scenario_items[i % len(scenario_items)]
            sensor_type = scenario["sensor_type"]
            valid_equipment = [e["id"] for e in EQUIPMENT_LIST if sensor_type in e["sensors"]]
            # 用索引 i 确定设备（而非 random.choice），保证可复现
            eq = valid_equipment[i % len(valid_equipment)] if valid_equipment else "A-03-001"
            prompt = self._build_diagnosis_prompt(eq, scenario["name"], sensor_type, i)

            tools_and_params = [
                (MCP_TOOL["get_equipment_overview"], {"equipment_id": eq}),
                (MCP_TOOL["get_equipment_health"], {"equipment_id": eq, "sensor_types": [sensor_type]}),
            ]
            expected_tools = [ToolCall(name=name, input_parameters=dict(params)) for name, params in tools_and_params]
            goldens.append(
                Golden(
                    input=prompt,
                    expected_output=f"故障诊断结果：{scenario['name']}",
                    expected_tools=expected_tools,
                    additional_metadata={
                        "case_id": f"fault_diagnosis_{scenario_id}_{case_idx:03d}",
                        "scenario_id": "fault_diagnosis",
                        "equipment_id": eq,
                        "expected_root_causes": scenario["root_causes"],
                        "expected_tool_chain": [{"tool": name, "params": dict(params)} for name, params in tools_and_params],
                    },
                )
            )
        return goldens

    @staticmethod
    def _build_diagnosis_prompt(equipment_id: str, scenario_name: str, sensor_type: str, seed: int = 0) -> str:
        templates = [
            f"{equipment_id} {scenario_name}，{sensor_type}传感器出现异常，可能是什么原因？请给出最可能的故障模式编号。",
            f"分析 {equipment_id} 的{scenario_name}故障，{sensor_type}数据偏离正常范围。请给出最可能的故障模式编号。",
            f"{equipment_id} {scenario_name}，帮忙诊断一下。请给出最可能的故障模式编号。",
        ]
        return templates[seed % len(templates)]

    # ── Skill: quality_analysis ─────────────────────────────────────

    def _build_quality_analysis(self, count: int = 5) -> List[Golden]:
        templates = [
            "{equipment_id} 最近质量异常，帮我分析一下原因。",
            "{equipment_id} 的不良率有点高， defects 主要有哪些？",
            "分析 {equipment_id} 最近 24 小时的质量检测数据。",
            "{equipment_id} 产品缺陷分布如何？风险等级是什么？",
            "{equipment_id} 良品率下降，可能和哪些传感器异常有关？",
        ]
        goldens = []
        for i in range(count):
            eq = EQUIPMENT_IDS[i % len(EQUIPMENT_IDS)]
            tpl = templates[i % len(templates)]
            prompt = tpl.format(equipment_id=eq)
            tools_and_params = [
                (MCP_TOOL["get_equipment_overview"], {"equipment_id": eq}),
                (MCP_TOOL["get_equipment_health"], {"equipment_id": eq}),
                (MCP_TOOL["get_equipment_quality"], {"equipment_id": eq, "hours": 24}),
            ]
            expected_tools = [ToolCall(name=name, input_parameters=dict(params)) for name, params in tools_and_params]
            goldens.append(
                Golden(
                    input=prompt,
                    expected_output=f"{eq} 质量根因分析",
                    expected_tools=expected_tools,
                    additional_metadata={
                        "case_id": f"quality_analysis_{i+1:03d}",
                        "scenario_id": "quality_analysis",
                        "equipment_id": eq,
                        # overview/health 对纯质量查询非必需：调了算对、不调也不算缺失
                        "optional_tool_names": [
                            MCP_TOOL["get_equipment_overview"],
                            MCP_TOOL["get_equipment_health"],
                        ],
                        "expected_tool_chain": [{"tool": name, "params": dict(params)} for name, params in tools_and_params],
                    },
                )
            )
        return goldens

    # ── Skill: workorder ────────────────────────────────────────────

    def _build_workorder(self, count: int = 7) -> List[Golden]:
        templates: List[tuple] = [
            ("{equipment_id} 有哪些待处理工单？", "query_workorders", ["equipment_id"]),
            ("查询 {equipment_id} 已完成的工单。", "query_workorders", ["equipment_id"]),
            ("有哪些高优先级的工单？", "query_workorders", []),
            ("帮我创建一条 {equipment_id} 的预防性维护工单。", "create_workorder", ["equipment_id"]),
            ("工单 WO-001 的详情是什么？", "query_workorders", []),
            ("过去 7 天 {equipment_id} 有哪些工单？", "query_workorders", ["equipment_id"]),
            ("{equipment_id} 最近一条工单是什么？", "query_workorders", ["equipment_id"]),
        ]
        goldens = []
        for i in range(count):
            eq = EQUIPMENT_IDS[i % len(EQUIPMENT_IDS)]
            tpl, tool_key, param_keys = templates[i % len(templates)]
            prompt = tpl.format(equipment_id=eq)
            tool = MCP_TOOL[tool_key]
            params: Dict[str, Any] = {}
            if "equipment_id" in param_keys:
                params["equipment_id"] = eq
            optional_params: List[str] = []
            if tool_key == "create_workorder":
                params.update({
                    "work_type": "maintenance",
                    "description": f"{eq} 预防性维护",
                    "priority": "medium",
                })
                optional_params = ["priority", "description"]
            elif tool_key == "query_workorders":
                # query_workorders 支持 status/start_time/end_time/limit 过滤
                optional_params = ["status", "start_time", "end_time", "limit"]
            chain_item: Dict[str, Any] = {"tool": tool, "params": dict(params)}
            if optional_params:
                chain_item["optional_params"] = optional_params
            goldens.append(
                Golden(
                    input=prompt,
                    expected_output="工单操作结果",
                    expected_tools=[ToolCall(name=tool, input_parameters=dict(params))],
                    additional_metadata={
                        "case_id": f"workorder_{i+1:03d}",
                        "scenario_id": "workorder",
                        "equipment_id": eq,
                        "expected_tool_chain": [chain_item],
                    },
                )
            )
        return goldens

    # ── Skill: spare_part ───────────────────────────────────────────

    def _build_spare_part(self, count: int = 6) -> List[Golden]:
        """备件查询：确定性——设备/备件由索引 i 确定；"能不能互换"接受 2 次调用。"""
        templates: List[tuple] = [
            ("{part_id} 备件库存还有多少？", ["part_id"]),
            ("查询 {part_id} 的备件信息。", ["part_id"]),
            ("{equipment_id} 有哪些兼容备件？", ["equipment_id"]),
            ("{part_id} 可以用在哪些设备上？", ["part_id"]),
            ("{part_id} 和 {part_id_2} 能不能互换？", ["part_id", "part_id_2"]),
            ("哪些备件库存低于安全库存？", []),
        ]
        goldens = []
        for i in range(count):
            eq = EQUIPMENT_IDS[i % len(EQUIPMENT_IDS)]
            part = PART_IDS[i % len(PART_IDS)]
            part2 = PART_IDS[(i + 1) % len(PART_IDS)]
            tpl, param_keys = templates[i % len(templates)]
            fmt_args = {"equipment_id": eq, "part_id": part, "part_id_2": part2}
            prompt = tpl.format(**fmt_args)
            tool = MCP_TOOL["query_spare_parts"]
            params = {k: fmt_args[k] for k in param_keys if k in fmt_args}
            # "能不能互换"需要查两个备件 → 接受 2 次调用，各自传不同 part_id
            if "part_id_2" in param_keys:
                params_1 = {"part_id": fmt_args["part_id"]}
                params_2 = {"part_id": fmt_args["part_id_2"]}
                goldens.append(
                    Golden(
                        input=prompt,
                        expected_output="备件信息查询结果",
                        expected_tools=[
                            ToolCall(name=tool, input_parameters=dict(params_1)),
                            ToolCall(name=tool, input_parameters=dict(params_2)),
                        ],
                        additional_metadata={
                            "case_id": f"spare_part_{i+1:03d}",
                            "scenario_id": "spare_part",
                            "equipment_id": eq,
                            "part_id": part,
                            "expected_tool_chain": [
                                {"tool": tool, "params": dict(params_1)},
                                {"tool": tool, "params": dict(params_2)},
                            ],
                        },
                    )
                )
            else:
                goldens.append(
                    Golden(
                        input=prompt,
                        expected_output="备件信息查询结果",
                        expected_tools=[ToolCall(name=tool, input_parameters=dict(params))],
                        additional_metadata={
                            "case_id": f"spare_part_{i+1:03d}",
                            "scenario_id": "spare_part",
                            "equipment_id": eq,
                            "part_id": part,
                            "expected_tool_chain": [{"tool": tool, "params": dict(params)}],
                        },
                    )
                )
        return goldens

    # ── Skill: report ───────────────────────────────────────────────

    def _build_report(self, count: int = 5) -> List[Golden]:
        templates = [
            "生成今天的工厂运营日报。",
            "给我一份全厂设备状态汇总报告。",
            "今天产线整体情况如何？",
            "生成本周的运营周报。",
            "汇总一下最近的传感器、报警、工单和质量数据。",
        ]
        goldens = []
        for i in range(count):
            tpl = templates[i % len(templates)]
            tool = MCP_TOOL["generate_report"]
            params: Dict[str, Any] = {}
            goldens.append(
                Golden(
                    input=tpl,
                    expected_output="综合运营报告",
                    expected_tools=[ToolCall(name=tool, input_parameters=dict(params))],
                    additional_metadata={
                        "case_id": f"report_{i+1:03d}",
                        "scenario_id": "report",
                        "expected_tool_chain": [{"tool": tool, "params": dict(params)}],
                    },
                )
            )
        return goldens

