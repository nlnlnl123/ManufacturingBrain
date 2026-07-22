"""Energy Adapter - 能耗数据模型

设备能耗记录，与设备运行状态联动。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class EnergyConsumption(BaseModel):
    """能耗记录"""
    record_id: str
    equipment_id: str
    record_time: datetime
    power_kwh: float
    compressed_air_m3: float
    cooling_water_l: float
    status: str  # running | idle | fault
