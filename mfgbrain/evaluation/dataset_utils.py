"""dataset_utils — 数据集生成辅助函数

提供设备和传感器选择的共享工具函数，供多个数据集版本复用。
"""

from __future__ import annotations

import random
from typing import Dict, List

from .dataset_v2 import EQUIPMENT_IDS, EQUIPMENT_LIST

# 设备 -> 传感器映射（从 EQUIPMENT_LIST 派生）
_SENSOR_MAP: Dict[str, List[str]] = {e["id"]: e["sensors"] for e in EQUIPMENT_LIST}


def pick_equipment(rng: random.Random, required_sensor: str = "") -> str:
    """随机选一台设备。若指定 required_sensor，则只选配备该传感器的设备。"""
    if required_sensor:
        candidates = [eid for eid, sensors in _SENSOR_MAP.items() if required_sensor in sensors]
    else:
        candidates = list(EQUIPMENT_IDS)
    return rng.choice(candidates)


def pick_sensor(rng: random.Random, equipment_id: str, exclude: List[str] = ()) -> str:
    """为指定设备随机选一个传感器（排除 exclude 中的）。"""
    sensors = [s for s in _SENSOR_MAP.get(equipment_id, []) if s not in set(exclude)]
    return rng.choice(sensors) if sensors else "temperature"


def pick_sensors(rng: random.Random, equipment_id: str, count: int) -> List[str]:
    """为指定设备随机选 count 个不同传感器。"""
    available = list(_SENSOR_MAP.get(equipment_id, ["temperature"]))
    rng.shuffle(available)
    return available[:count]
