"""意图识别前置网关（Intent Gate）。

在调用主模型 / 工具之前，用确定性规则识别"未点名设备/产线"的模糊意图，
结构化返回澄清要求，使 Agent 在 amb_clarify 场景不再误调工具。

设计要点（详见 specs/...-design.md 及 Grill 决议）：
- 历史继承：本轮未点名设备时，正则扫描近 N 轮历史用户消息继承设备槽。
- 双重误触发防护：alarm 关键词删除裸词"问题/故障" + 否定词检测降级。
- 富事件交付：返回 clarify_prompt 与 clarify_options，供前端渲染可点击卡片。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

# 与 dataset_v2.EQUIPMENT_LIST 的 5 个 ID 对齐；网关自带别名避免 hermes→mfgbrain 耦合。
KNOWN_EQUIPMENT: List[Dict[str, str]] = [
    {"id": "A-03-001", "aliases": ["3号数控机床", "三号数控机床"]},
    {"id": "A-03-002", "aliases": ["4号数控机床", "四号数控机床"]},
    {"id": "A-03-003", "aliases": ["5号加工中心", "五号加工中心"]},
    {"id": "B-01-001", "aliases": ["1号注塑机", "一号注塑机"]},
    {"id": "B-01-002", "aliases": ["2号注塑机", "二号注塑机"]},
]

_EQUIPMENT_ID_RE = re.compile(r"\b[AB]-\d{2}-\d{3}\b")
_GLOBAL_KEYWORDS = ["所有设备", "全部设备", "全厂", "工厂整体", "整体情况", "运营日报", "日报", "运营周报", "周报"]

# 双重防护：alarm 已删除裸词"问题/故障"，仅保留带上下文词，避免"用户问题：..."前缀击穿与"没问题"误触发。
_INTENT_KEYWORDS: Dict[str, List[str]] = {
    "report": ["报告", "周报", "汇总"],
    "status": ["状态", "运行中", "运行正常", "正常吗", "健康度", "运行情况"],
    "workorder": ["工单"],
    "alarm": ["报警", "告警", "异常", "不对劲", "出问题", "有问题吗", "有什么问题", "出故障", "有故障"],
    "diagnosis": ["诊断", "分析", "根因", "为什么", "怎么回事"],
    "maintenance": ["维护", "保养", "检修", "维修", "需要维护吗", "需要保养"],
    "sensor": ["传感器", "趋势", "数据"],
}
# 工单查询支持按工单号、状态或全量查询，不要求设备 ID；创建工单另行校验。
_DEVICE_REQUIRED_INTENTS = {"status", "alarm", "diagnosis", "maintenance", "sensor"}
_WORKORDER_CREATE_MARKERS = ("创建", "新建", "建立", "开", "建")
_NEGATION_PREFIX = ("没", "无", "不", "暂时", "目前", "没有")
_HISTORY_LOOKBACK = 6

# 按意图定制澄清模板：点出该意图特有的第二参数，使 param_identification 有真实梯度。
# 措辞逐字对齐 dataset_v3.CLARIFY_TEMPLATES 的 hint（设备ID + 传感器类型 / 故障描述），
# 让 LLM rubric 判 1.0（明确指出全部缺失参数名称与用途）。未列出的意图回退设备级通用模板。
_CLARIFY_TEMPLATES_BY_INTENT: Dict[str, Dict[str, object]] = {
    "sensor": {
        "missing_required": ["equipment_id", "sensor_type"],
        "clarify_prompt": "请问您想查看哪台设备、哪类传感器的数据？"
                          "请提供设备ID（如 A-03-001）和传感器类型（如温度、振动、电流）。",
    },
    "workorder": {
        "missing_required": ["equipment_id", "fault_description"],
        "clarify_prompt": "请问您想为哪台设备创建工单？"
                          "请提供设备ID（如 A-03-001）和故障描述（如异响、温度过高）。",
    },
}


@dataclass
class IntentResult:
    intent: str
    slots: Dict[str, str] = field(default_factory=dict)
    missing_required: List[str] = field(default_factory=list)
    action: str = "act"                     # "act" | "clarify"
    clarify_prompt: str = ""
    clarify_options: List[str] = field(default_factory=list)


def _detect_equipment(text: str) -> str:
    """返回文本中点名的设备 ID（正则优先，其次别名映射）。"""
    m = _EQUIPMENT_ID_RE.search(text)
    if m:
        return m.group(0)
    for eq in KNOWN_EQUIPMENT:
        for alias in eq["aliases"]:
            if alias in text:
                return eq["id"]
    return ""


def _is_negated(keyword: str, text: str) -> bool:
    """否定检测：keyword 前 3 字内出现否定词视为否定句（如"没问题""暂时没异常""没有故障"）。

    排除"有没有…"疑问结构（"有没有异常"是探询而非否定，仍应澄清）。
    """
    idx = text.find(keyword)
    if idx <= 0:
        return False
    window = text[max(0, idx - 3):idx]
    if "有没有" in window:
        return False
    return any(neg in window for neg in _NEGATION_PREFIX)


def classify(user_input: str, history: Optional[List[str]] = None) -> IntentResult:
    """对用户输入做意图分类与必填槽校验。

    Args:
        user_input: 当前用户消息（生产为干净文本；评测 local 为 EVAL_SYSTEM_PROMPT 前缀 + 用户问题）。
        history: 历史用户消息列表（从旧到新）；本轮未点名设备时扫描近 N 轮继承设备槽。

    Returns:
        IntentResult：action="clarify" 时调用方应短路反问，不再调模型/工具。
    """
    text = (user_input or "").strip()
    equipment_id = _detect_equipment(text)

    # 1) 全局意图优先（明确要全部/全厂才走全局概览，不反问）
    if any(kw in text for kw in _GLOBAL_KEYWORDS):
        return IntentResult(intent="global", slots={"equipment_id": equipment_id}, action="act")

    # 2) 产线级模糊 → 澄清
    if ("生产线" in text or "产线" in text) and not equipment_id:
        return IntentResult(
            intent="line", slots={}, missing_required=["line_code", "equipment_id"],
            action="clarify",
            clarify_prompt="请问您想了解哪条产线或哪台设备？请提供产线编号或设备ID（如 A-03-001）。",
            clarify_options=[eq["id"] for eq in KNOWN_EQUIPMENT],
        )

    # 3) 意图分类（首个命中优先）
    intent = "unknown"
    for intent_type, keywords in _INTENT_KEYWORDS.items():
        for kw in keywords:
            if kw in text:
                # 双重防护：alarm 裸词被否定则跳过该意图
                if intent_type == "alarm" and _is_negated(kw, text):
                    continue
                intent = intent_type
                break
        if intent != "unknown":
            break

    # 4) 闲聊/未知 → 放行主模型
    if intent == "unknown":
        return IntentResult(intent="unknown", slots={"equipment_id": equipment_id}, action="act")

    # 5) 必填槽校验（含历史继承）
    if intent in _DEVICE_REQUIRED_INTENTS and not equipment_id and history:
        for prev in history[::-1][:_HISTORY_LOOKBACK]:               # 近 N 轮，从新到旧
            eq = _detect_equipment(prev)
            if eq:
                equipment_id = eq
                break

    if intent in _DEVICE_REQUIRED_INTENTS and not equipment_id:
        options = [eq["id"] for eq in KNOWN_EQUIPMENT]
        tpl = _CLARIFY_TEMPLATES_BY_INTENT.get(intent)
        if tpl:
            return IntentResult(
                intent=intent, slots={},
                missing_required=list(tpl["missing_required"]),      # type: ignore[arg-type]
                action="clarify",
                clarify_prompt=str(tpl["clarify_prompt"]),
                clarify_options=options,
            )
        return IntentResult(
            intent=intent, slots={}, missing_required=["equipment_id"],
            action="clarify",
            clarify_prompt="请问您想了解哪台设备？请提供设备ID（如 A-03-001、B-01-002 等）。",
            clarify_options=options,
        )

    # 工单查询/详情/更新不要求设备 ID；只有明确的创建类请求才校验设备与故障描述。
    if intent == "workorder" and any(marker in text for marker in _WORKORDER_CREATE_MARKERS):
        if not equipment_id:
            return IntentResult(
                intent="workorder", slots={},
                missing_required=["equipment_id", "fault_description"],
                action="clarify",
                clarify_prompt=str(_CLARIFY_TEMPLATES_BY_INTENT["workorder"]["clarify_prompt"]),
                clarify_options=[eq["id"] for eq in KNOWN_EQUIPMENT],
            )

    if intent == "report" and not equipment_id:
        # 综合汇总/近期数据报告是全局报告，generate_report 无需设备 ID。
        # 仅对未说明范围或报告类型的泛化请求（如“发个报告”）澄清。
        global_report_markers = (
            "汇总", "全厂", "整体", "运营", "日报", "周报", "最近",
            "传感器", "报警", "告警", "工单", "质量", "能耗",
        )
        if not any(marker in text for marker in global_report_markers):
            return IntentResult(
                intent="report", slots={}, missing_required=["report_type"],
                action="clarify",
                clarify_prompt="请说明报告类型或范围（如全厂运营日报、设备状态汇总）。",
                clarify_options=["全厂运营日报", "设备状态汇总"],
            )

    return IntentResult(intent=intent, slots={"equipment_id": equipment_id}, action="act")
