"""Mock 数据生成器 - 传感器读数

生成策略基于 SENSOR_THRESHOLDS：
- 正常读数落在 warning_low ~ warning_high 区间内
- 异常注入故意跨越 warning_high/critical_high 或 warning_low/critical_low
"""

from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from adapters.scada_adapter import SENSOR_THRESHOLDS
from adapters.scada_adapter import SensorReading

logger = logging.getLogger(__name__)


# 周期系数：日班 1.0、周末 0.3、夜班 0.6
_SHIFT_FACTOR = {
    "DAY": 1.0,
    "NIGHT": 0.6,
    "WEEKEND_DAY": 0.4,
    "WEEKEND_NIGHT": 0.3,
}


def _shift_factor(ts: datetime) -> float:
    """根据时间戳计算周期系数

    工作日 08-20 为 DAY，20-08 为 NIGHT；
    周末全天按 0.3~0.4 衰减。
    """
    is_weekend = ts.weekday() >= 5
    hour = ts.hour
    is_day = 8 <= hour < 20
    if is_weekend and is_day:
        return _SHIFT_FACTOR["WEEKEND_DAY"]
    if is_weekend and not is_day:
        return _SHIFT_FACTOR["WEEKEND_NIGHT"]
    if is_day:
        return _SHIFT_FACTOR["DAY"]
    return _SHIFT_FACTOR["NIGHT"]


# 传感器类型 → 固定短码（避免前3字符冲突，如 torque 与 temperature）
_SENSOR_SHORT_CODES: Dict[str, str] = {
    "temperature": "TEM",
    "vibration": "VIB",
    "pressure": "PRE",
    "current": "CUR",
    "voltage": "VOL",
    "spindle_load": "LOD",
    "flow_rate": "FLW",
    "clamping_force": "CLF",
}


def _build_sensor_id(equipment_id: str, sensor_type: str) -> str:
    """生成可追溯的 sensor_id

    例：A-01-001 + temperature -> SENSOR-A-01-001-TEM
    """
    short = _SENSOR_SHORT_CODES.get(sensor_type, sensor_type[:3].upper())
    return f"SENSOR-{equipment_id}-{short}"


# 默认阈值兜底（匹配 api.py 中的兜底值）
_DEFAULT_THRESHOLDS: Dict[str, float | str] = {
    "critical_high": 100.0,
    "warning_high": 80.0,
    "warning_low": 20.0,
    "critical_low": 0.0,
    "unit": "",
}


def _get_thresholds(sensor_type: str) -> Dict[str, float | str]:
    """从 SENSOR_THRESHOLDS 获取阈值，不存在时返回兜底"""
    return SENSOR_THRESHOLDS.get(sensor_type, _DEFAULT_THRESHOLDS)


class SensorDataGenerator:
    """生成符合物理规律的传感器读数

    特性：
    - 基线位于 warning_low ~ warning_high 之间，带高斯噪声 + 班次周期波动
    - 偶尔注入异常值（跨越 warning_high 进入 critical 区间）
    - 异常注入（gradual_rise / sudden_spike / gradual_drop）以 critical_high 为极限
    """

    def __init__(self, anomaly_rate: float = 0.02):
        self.anomaly_rate = anomaly_rate

    def generate_baseline(
        self,
        equipment_id: str,
        sensor_type: str,
        timestamp: datetime,
    ) -> SensorReading:
        """生成单条基线读数（正常值落在 warning_low ~ warning_high 区间内）"""
        th = _get_thresholds(sensor_type)
        warning_high = float(th["warning_high"])
        warning_low = float(th["warning_low"])
        band = warning_high - warning_low  # 正常波动带宽度

        if band <= 0:
            # 兜底：使用固定基线
            mid = 50.0
            spread = 10.0
        else:
            mid = (warning_high + warning_low) / 2    # 带中心
            spread = band / 4                         # 使 99.7% 正常值落在带内

        cycle = 0.3 * spread * _shift_factor(timestamp)
        value = mid + cycle + random.gauss(0, spread * 0.3)
        # 基线必须落在正常区间内；异常只通过场景/注入模式产生
        value = max(warning_low, min(warning_high, value))

        quality_code = 0
        if random.random() < self.anomaly_rate:
            # 异常：跨越 warning_high 进入 critical 区间
            if random.random() < 0.5:
                value = warning_high + spread * random.uniform(1.0, 2.5)
            else:
                value = warning_low - spread * random.uniform(0.5, 1.5)
            quality_code = 2

        return SensorReading(
            timestamp=timestamp,
            equipment_id=equipment_id,
            sensor_id=_build_sensor_id(equipment_id, sensor_type),
            sensor_type=sensor_type,
            value=round(value, 3),
            unit=str(th.get("unit", "")),
            quality_code=quality_code,
        )

    def generate_timeseries(
        self,
        equipment_id: str,
        sensor_type: str,
        start: datetime,
        end: datetime,
        interval_seconds: int = 60,
        skip_ranges: list[tuple[datetime, datetime]] | None = None,
    ) -> List[SensorReading]:
        """生成时间范围内的连续读数

        skip_ranges: 可选的 [(start, end), ...] 跳过区间，用于避免与场景注入重叠。
        """
        if end <= start:
            return []
        if skip_ranges is None:
            skip_ranges = []

        total_seconds = (end - start).total_seconds()
        n_points = int(total_seconds // interval_seconds) + 1
        readings: List[SensorReading] = []
        for i in range(n_points):
            ts = start + timedelta(seconds=i * interval_seconds)
            if ts > end:
                break
            if any(s <= ts <= e for s, e in skip_ranges):
                continue
            readings.append(self.generate_baseline(equipment_id, sensor_type, ts))
        return readings

    def inject_pattern(
        self,
        readings: List[SensorReading],
        pattern: str,
        start_index: int,
        duration: int,
        severity: float = 1.0,
    ) -> List[SensorReading]:
        """在指定位置注入异常模式

        Args:
            readings: 原始读数列表
            pattern: "gradual_rise" | "sudden_spike" | "gradual_drop"
            start_index: 异常起始索引
            duration: 异常持续点数
            severity: 严重程度系数（越大越容易跨越 critical 阈值）
        """
        if not readings or start_index >= len(readings):
            return readings

        th = _get_thresholds(readings[0].sensor_type)
        critical_high = float(th["critical_high"])
        warning_high = float(th["warning_high"])
        warning_low = float(th["warning_low"])
        critical_low = float(th["critical_low"])

        modified = list(readings)
        end_index = min(start_index + duration, len(modified))

        for i in range(start_index, end_index):
            r = modified[i]
            if pattern == "gradual_rise":
                # 从 warning_high 逐步升至 critical_high 以上
                progress = (i - start_index) / max(duration - 1, 1)
                target = critical_high + (critical_high - warning_high) * severity * 0.5
                new_value = warning_high + (target - warning_high) * progress
                modified[i] = r.model_copy(update={"value": round(new_value, 3), "quality_code": 2})
            elif pattern == "sudden_spike":
                if i == start_index:
                    # 瞬间暴跌到 warning_high 以上
                    new_value = critical_high + (critical_high - warning_high) * severity * 1.5
                else:
                    # 逐渐回落至 warning_high 附近
                    decay = (i - start_index) * severity * 0.3 * (critical_high - warning_high)
                    new_value = (critical_high + (critical_high - warning_high) * 1.5) - decay
                modified[i] = r.model_copy(update={"value": round(max(new_value, warning_high), 3), "quality_code": 2})
            elif pattern == "gradual_drop":
                # 从 warning_low 逐步降至 critical_low 以下
                progress = (i - start_index) / max(duration - 1, 1)
                target = critical_low - (warning_low - critical_low) * severity * 0.5
                new_value = warning_low - (warning_low - target) * progress
                modified[i] = r.model_copy(update={"value": round(new_value, 3), "quality_code": 2})

        return modified

    @staticmethod
    def find_first_exceeding(readings: List[SensorReading], threshold: float) -> int:
        """返回首个 value >= threshold 的索引；不存在则返回 -1"""
        for i, r in enumerate(readings):
            if r.value >= threshold:
                return i
        return -1


__all__ = ["SensorDataGenerator"]