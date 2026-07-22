"""语义缓存辅助函数"""

from __future__ import annotations

import re
from typing import Optional


# 支持两种设备 ID 格式：A-03-001（真实系统）和 EQ-001（示例/别名）
# 注意：中文字符与英文字母之间没有 word boundary，因此不使用 \b
EQUIPMENT_ID_RE = re.compile(r"([A-Z]{1,2}-\d{2,4}|[A-Z]-\d{2}-\d{3})")


def extract_equipment_id(text: str) -> Optional[str]:
    match = EQUIPMENT_ID_RE.search(text)
    return match.group(0) if match else None


def infer_scenario(text: str) -> Optional[str]:
    """从用户输入推断语义场景（覆盖 dataset.py 全部 8 个场景）

    技能建议：用 custom attributes 做更精确的缓存隔离
    """
    lowered = text.lower()

    # 设备状态（注意排序：先精确后通用）
    if any(k in lowered for k in ["状态", "健康", "健康度", "健康分",
                                   "在线", "离线", "运行中", "待机",
                                   "当前状态"]):
        return "equipment_status"

    # 故障诊断（子类检测：过热 / 振动 / 压力 / 通用）
    if any(k in lowered for k in ["异常", "故障", "诊断", "原因", "排查",
                                   "不对劲", "怎么", "error", "fault"]):
        if any(k in lowered for k in ["温度", "高温", "过热", "发热",
                                       "temperature", "overheat"]):
            return "overheat"
        if any(k in lowered for k in ["振动", "震动", "抖动",
                                       "vibration"]):
            return "vibration"
        if any(k in lowered for k in ["压力", "液压", "压强",
                                       "压力下降", "pressure"]):
            return "pressure"
        return "fault_diagnosis"

    # 质量分析
    if any(k in lowered for k in ["质量", "良品", "良品率", "不良品",
                                   "缺陷", "缺陷率", "不合格",
                                   "quality", "defect"]):
        return "quality_analysis"

    # 工单管理
    if any(k in lowered for k in ["工单", "workorder", "wo-"]):
        return "workorder"

    # 备件查询
    if any(k in lowered for k in ["备件", "库存", "零件", "部件",
                                   "spare", "part", "配件", "兼容"]):
        return "spare_part"

    # 报告生成
    if any(k in lowered for k in ["日报", "周报", "报告", "汇总",
                                   "整体情况", "report", "summary"]):
        return "report"

    # 复杂任务（包含步骤连接词）
    if any(k in lowered for k in ["然后", "并且", "而且", "再",
                                   "之后", "接着"]):
        return "complex_task"

    return None
