"""Quality Adapter - 质量检测数据模型

质量检测记录，与生产记录 1:1 关联。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel


class QualityRecord(BaseModel):
    """质量检测记录"""
    record_id: str
    workorder_id: str
    equipment_id: str
    inspection_type: str  # dimension | appearance | function
    result: str  # pass | fail
    defect_type: Optional[str] = None  # 缺陷类型（fail时有）
    inspector_id: str
    record_time: datetime
