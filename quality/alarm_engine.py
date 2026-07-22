"""quality/alarm_engine.py — 基于阈值和趋势的实时报警规则引擎

支持四种报警条件:
- GREATER_THAN  : 传感器值超过阈值
- LESS_THAN     : 传感器值低于阈值
- TREND_RISING  : 趋势上升斜率超限
- TREND_FALLING : 趋势下降斜率超限
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import List, Optional

import numpy as np

from adapters.scada_adapter import SensorReading

logger = logging.getLogger(__name__)


class AlarmCondition(str, Enum):
    GREATER_THAN = "greater_than"
    LESS_THAN = "less_than"
    TREND_RISING = "trend_rising"
    TREND_FALLING = "trend_falling"


class AlarmSeverity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


@dataclass
class AlarmRule:
    """单条报警规则"""
    name: str
    sensor_type: str
    condition: AlarmCondition
    threshold: float
    severity: AlarmSeverity = AlarmSeverity.WARNING
    message_template: str = ""
    window_minutes: int = 5
    enabled: bool = True

    def format_message(self, value: float, unit: str = "") -> str:
        if self.message_template:
            return self.message_template.format(
                value=value, threshold=self.threshold, unit=unit,
            )
        cn = {
            AlarmCondition.GREATER_THAN: "超过上限",
            AlarmCondition.LESS_THAN: "低于下限",
            AlarmCondition.TREND_RISING: "趋势急速上升",
            AlarmCondition.TREND_FALLING: "趋势急速下降",
        }
        return f"{self.sensor_type} {cn.get(self.condition, '')}: {value:.1f} (阈值: {self.threshold})"


@dataclass
class AlarmEvent:
    """报警事件（与 adapters.scada_adapter.AlarmEvent 兼容）"""
    equipment_id: str
    alarm_type: str
    alarm_level: str
    message: str
    timestamp: datetime


class AlarmEngine:
    """报警规则引擎"""

    def __init__(self, rules: Optional[List[AlarmRule]] = None):
        self._rules: list[AlarmRule] = list(rules) if rules else []
        self._redis_pub = None

    def set_redis_pub(self, redis_client) -> None:
        """设置 Redis 发布客户端（可选，用于实时推送）"""
        self._redis_pub = redis_client

    def add_rule(self, rule: AlarmRule) -> None:
        self._rules.append(rule)

    def remove_rule(self, name: str) -> None:
        self._rules = [r for r in self._rules if r.name != name]

    def evaluate(self, readings: list[SensorReading]) -> list[AlarmEvent]:
        """评估一组传感器读数，返回触发的报警事件"""
        alarms: list[AlarmEvent] = []

        # 按 (equipment_id, sensor_type) 分组
        grouped: dict[tuple[str, str], list[SensorReading]] = {}
        for r in readings:
            key = (r.equipment_id, r.sensor_type)
            grouped.setdefault(key, []).append(r)

        for (equipment_id, sensor_type), group in grouped.items():
            group.sort(key=lambda x: x.timestamp)

            for rule in self._rules:
                if not rule.enabled or rule.sensor_type != sensor_type:
                    continue

                latest = group[-1]
                value = latest.value
                unit = getattr(latest, "unit", "")

                triggered = False
                if rule.condition == AlarmCondition.GREATER_THAN:
                    triggered = value > rule.threshold
                elif rule.condition == AlarmCondition.LESS_THAN:
                    triggered = value < rule.threshold
                elif rule.condition in (AlarmCondition.TREND_RISING, AlarmCondition.TREND_FALLING):
                    triggered = self._check_trend(group, rule)

                if triggered:
                    alarms.append(AlarmEvent(
                        equipment_id=equipment_id,
                        alarm_type=rule.name,
                        alarm_level=rule.severity.value,
                        message=rule.format_message(value, unit),
                        timestamp=latest.timestamp,
                    ))

        # 发布到 Redis（实时推送）
        if self._redis_pub and alarms:
            import json
            for alarm in alarms:
                try:
                    self._redis_pub.publish("alarm:triggered", json.dumps({
                        "equipment_id": alarm.equipment_id,
                        "alarm_type": alarm.alarm_type,
                        "alarm_level": alarm.alarm_level,
                        "message": alarm.message,
                        "timestamp": alarm.timestamp.isoformat() if hasattr(alarm.timestamp, "isoformat") else str(alarm.timestamp),
                    }))
                except Exception as e:
                    logger.warning("Failed to publish alarm to Redis: %s", e)

        return alarms

    def _check_trend(self, readings: list[SensorReading], rule: AlarmRule) -> bool:
        """用 np.polyfit 检测趋势斜率"""
        if len(readings) < 3:
            return False

        import datetime
        window_start = readings[-1].timestamp - datetime.timedelta(minutes=rule.window_minutes)
        window = [r for r in readings if r.timestamp >= window_start]
        if len(window) < 3:
            return False

        x = np.array([
            (r.timestamp - window[0].timestamp).total_seconds() / 60.0
            for r in window
        ])
        y = np.array([r.value for r in window])

        if np.std(x) < 1e-6:
            return False

        slope = np.polyfit(x, y, 1)[0]

        if rule.condition == AlarmCondition.TREND_RISING:
            return slope > rule.threshold
        return slope < -rule.threshold

    def load_default_rules(self) -> None:
        """基于 SENSOR_THRESHOLDS 自动生成 32 条默认规则"""
        from adapters.scada_adapter import SENSOR_THRESHOLDS

        for sensor_type, cfg in SENSOR_THRESHOLDS.items():
            self.add_rule(AlarmRule(
                name=f"{sensor_type}_critical_high",
                sensor_type=sensor_type,
                condition=AlarmCondition.GREATER_THAN,
                threshold=float(cfg["critical_high"]),
                severity=AlarmSeverity.CRITICAL,
                message_template=f"{sensor_type} 严重超标: {{value:.1f}}{cfg['unit']} (阈值: {{threshold}}{cfg['unit']})",
            ))
            self.add_rule(AlarmRule(
                name=f"{sensor_type}_warning_high",
                sensor_type=sensor_type,
                condition=AlarmCondition.GREATER_THAN,
                threshold=float(cfg["warning_high"]),
                severity=AlarmSeverity.WARNING,
                message_template=f"{sensor_type} 警告偏高: {{value:.1f}}{cfg['unit']}",
            ))
            self.add_rule(AlarmRule(
                name=f"{sensor_type}_warning_low",
                sensor_type=sensor_type,
                condition=AlarmCondition.LESS_THAN,
                threshold=float(cfg["warning_low"]),
                severity=AlarmSeverity.WARNING,
                message_template=f"{sensor_type} 警告偏低: {{value:.1f}}{cfg['unit']}",
            ))
            self.add_rule(AlarmRule(
                name=f"{sensor_type}_critical_low",
                sensor_type=sensor_type,
                condition=AlarmCondition.LESS_THAN,
                threshold=float(cfg["critical_low"]),
                severity=AlarmSeverity.CRITICAL,
                message_template=f"{sensor_type} 严重偏低: {{value:.1f}}{cfg['unit']}",
            ))
