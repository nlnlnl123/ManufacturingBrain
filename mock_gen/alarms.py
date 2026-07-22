"""Mock 数据生成器 - 报警事件"""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Dict, List, NamedTuple, Tuple, Union

from adapters.scada_adapter import AlarmEvent

logger = logging.getLogger(__name__)


class AlarmCode(NamedTuple):
    """报警码模板：每个码自带严重等级"""
    code: str
    level: int
    description: str


# 严重等级由 alarm_code 决定，不再随机
ALARM_CODES: List[AlarmCode] = [
    AlarmCode("TEMP_HIGH_01", 3, "主轴温度超过安全阈值"),
    AlarmCode("TEMP_HIGH_02", 2, "主轴温度超过预警阈值"),
    AlarmCode("VIB_WARN_01", 2, "振动值超过预警阈值"),
    AlarmCode("VIB_HIGH_01", 3, "振动值严重超限"),
    AlarmCode("PRES_LOW_01", 3, "注塑压力低于设定值"),
    AlarmCode("PRES_HIGH_01", 3, "压力超过安全阈值"),
    AlarmCode("CUR_OVER_01", 2, "电流过载"),
    AlarmCode("LOAD_HIGH_01", 2, "主轴负载过高"),
    AlarmCode("FLOW_LOW_01", 1, "冷却液流量偏低"),
    AlarmCode("CLAMP_LOW_01", 3, "合模力不足"),
]

# 等级 -> 权重（仅用于未指定 alarm_code 时的随机等级）
LEVEL_WEIGHTS = {1: 0.55, 2: 0.30, 3: 0.15}

SENSOR_TO_ALARM_CODES: Dict[str, List[str]] = {
    "temperature": ["TEMP_HIGH_01", "TEMP_HIGH_02"],
    "vibration": ["VIB_WARN_01", "VIB_HIGH_01"],
    "pressure": ["PRES_LOW_01", "PRES_HIGH_01"],
    "current": ["CUR_OVER_01"],
    "spindle_load": ["LOAD_HIGH_01"],
    "flow_rate": ["FLOW_LOW_01"],
    "clamping_force": ["CLAMP_LOW_01"],
}


@dataclass(frozen=True)
class AlarmProfile:
    """报警分布模式：控制 24h 总量、热点设备数、热点占比、报警级别权重。"""

    name: str
    total_alarms: Tuple[int, int]
    hot_equipment_count: int
    hot_equipment_alarm_ratio: float
    alarm_levels_weights: Tuple[int, ...]
    distinct_fault_types: bool = False
    dominant_sensor_ratio: float = 0.75


PROFILE_DEMO = AlarmProfile(
    name="demo",
    total_alarms=(60, 100),
    hot_equipment_count=4,
    hot_equipment_alarm_ratio=1.0,  # 100% 集中在热点设备，其余设备 0 报警
    alarm_levels_weights=(1, 3, 6),  # level 1(info) : 2(warning) : 3(critical)
    distinct_fault_types=True,
    dominant_sensor_ratio=0.75,
)

PROFILE_NORMAL = AlarmProfile(
    name="normal",
    total_alarms=(0, 10),
    hot_equipment_count=1,
    hot_equipment_alarm_ratio=0.6,
    alarm_levels_weights=(1, 2, 4),
)

PROFILE_NOISY = AlarmProfile(
    name="noisy",
    total_alarms=(350, 550),
    hot_equipment_count=0,  # 0 表示均分到全部设备
    hot_equipment_alarm_ratio=1.0,
    alarm_levels_weights=(2, 4, 8),
)

PROFILE_BY_NAME: Dict[str, AlarmProfile] = {
    "demo": PROFILE_DEMO,
    "normal": PROFILE_NORMAL,
    "noisy": PROFILE_NOISY,
}


class AlarmGenerator:
    """报警事件生成器

    - 严重等级 3（critical）占比约 15%
    - 等级 2（warning）约 30%
    - 等级 1（info）约 55%
    - 报警码与等级绑定，不允许 alarm_code=TEMP_HIGH_01 配 level=1
    """

    def __init__(self, seed: int | None = None, severity_bias: float = 1.0):
        """severity_bias: >1 增加严重报警比例，<1 减少。
        bias 同时反向作用在 level1，>1 时会显著拉高 level2/3 占比。
        """
        self._rand = random.Random(seed)
        self.severity_bias = severity_bias

    def pick_code(self, level: int | None = None) -> AlarmCode:
        """按等级选取报警码；level=None 时按 LEVEL_WEIGHTS + severity_bias 抽取"""
        if level is None:
            bias = self.severity_bias
            adjusted = [
                LEVEL_WEIGHTS[1] / bias,
                LEVEL_WEIGHTS[2] * bias,
                LEVEL_WEIGHTS[3] * bias,
            ]
            total = sum(adjusted)
            adjusted = [w / total for w in adjusted]
            level = self._rand.choices([1, 2, 3], weights=adjusted)[0]
        candidates = [c for c in ALARM_CODES if c.level == level]
        if not candidates:
            candidates = ALARM_CODES
        return self._rand.choice(candidates)

    def generate_one(
        self,
        equipment_id: str,
        timestamp: datetime = None,
        code: AlarmCode | None = None,
    ) -> AlarmEvent:
        """生成单条报警

        code: 指定报警码时严重等级随之确定；None 时按 severity_bias 抽取
        """
        if timestamp is None:
            timestamp = datetime.now(timezone.utc)
        chosen = code or self.pick_code()
        return AlarmEvent(
            timestamp=timestamp,
            equipment_id=equipment_id,
            alarm_code=chosen.code,
            alarm_level=chosen.level,
            description=chosen.description,
            status=self._rand.choices(
                ["active", "acknowledged", "cleared"], weights=[0.3, 0.3, 0.4]
            )[0],
        )

    def plan_distribution(
        self,
        equipment_ids: List[str],
        alarm_count_or_profile: Union[int, AlarmProfile],
        sensors_by_eq: Optional[Dict[str, List[str]]] = None,
    ) -> Tuple[List[str], List[str], Dict[str, str]]:
        """规划报警分布，返回 (热点设备列表, 健康设备列表, 设备主导传感器映射)。

        该逻辑与 generate_batch 保持一致，便于上游在生成传感器数据前就知道
        哪些设备应该表现得像故障/健康。
        """
        if not equipment_ids:
            return [], [], {}

        if isinstance(alarm_count_or_profile, AlarmProfile):
            profile = alarm_count_or_profile
            total = self._rand.randint(*profile.total_alarms)
        else:
            profile = replace(
                PROFILE_NOISY,
                total_alarms=(int(alarm_count_or_profile), int(alarm_count_or_profile)),
                hot_equipment_count=0,
            )

        sorted_eq = sorted(equipment_ids)
        healthy_equipment = sorted_eq[-1]
        active_equipment = [eid for eid in equipment_ids if eid != healthy_equipment]

        n_active = len(active_equipment)
        hot_count = profile.hot_equipment_count
        if hot_count is None or hot_count <= 0 or hot_count >= n_active:
            hot_equipment = list(active_equipment)
        else:
            hot_equipment = self._rand.sample(active_equipment, hot_count)

        dominant_by_eq: Dict[str, str] = {}
        if profile.distinct_fault_types and sensors_by_eq:
            used_sensors: set = set()
            for eid in hot_equipment:
                available = set(sensors_by_eq.get(eid, []))
                if not available:
                    available = set(SENSOR_TO_ALARM_CODES.keys())
                candidates = list(available - used_sensors)
                if candidates:
                    chosen = self._rand.choice(candidates)
                    used_sensors.add(chosen)
                    dominant_by_eq[eid] = chosen
            for eid in hot_equipment:
                if eid in dominant_by_eq:
                    continue
                available = set(sensors_by_eq.get(eid, []))
                if not available:
                    available = set(SENSOR_TO_ALARM_CODES.keys())
                candidates = list(available) or list(SENSOR_TO_ALARM_CODES.keys())
                dominant_by_eq[eid] = self._rand.choice(candidates)

        return hot_equipment, [healthy_equipment], dominant_by_eq

    def generate_batch(
        self,
        equipment_ids: List[str],
        alarm_count_or_profile: Union[int, AlarmProfile],
        start: datetime = None,
        end: datetime = None,
        sensors_by_eq: Optional[Dict[str, List[str]]] = None,
    ) -> List[AlarmEvent]:
        """批量生成报警事件

        alarm_count_or_profile: 传入整数时保持旧行为（均分）；传入 AlarmProfile 时按 profile 分布。
        sensors_by_eq: 每台设备实际配置的传感器类型，用于 distinct_fault_types 模式分配主导传感器。
        """
        if end is None:
            end = datetime.now(timezone.utc)
        if start is None:
            start = end - timedelta(hours=24)

        if not equipment_ids:
            return []

        if isinstance(alarm_count_or_profile, AlarmProfile):
            profile = alarm_count_or_profile
            total = self._rand.randint(*profile.total_alarms)
        else:
            total = int(alarm_count_or_profile)
            profile = replace(
                PROFILE_NOISY,
                total_alarms=(total, total),
                hot_equipment_count=0,
            )

        if total <= 0:
            return []

        hot_equipment, healthy_list, dominant_by_eq = self.plan_distribution(
            equipment_ids, alarm_count_or_profile, sensors_by_eq
        )
        healthy_equipment = healthy_list[0] if healthy_list else ""
        active_equipment = [eid for eid in equipment_ids if eid != healthy_equipment]
        others = [eid for eid in active_equipment if eid not in hot_equipment]

        hot_target = int(round(total * profile.hot_equipment_alarm_ratio))
        hot_target = max(0, min(hot_target, total))
        remaining = total - hot_target

        def _split(total_count: int, buckets: int) -> List[int]:
            if buckets <= 0:
                return []
            if total_count <= 0:
                return [0] * buckets
            if buckets == 1:
                return [total_count]
            cuts = sorted(
                self._rand.sample(range(1, total_count), min(buckets - 1, total_count - 1))
            )
            sizes: List[int] = []
            prev = 0
            for c in cuts:
                sizes.append(c - prev)
                prev = c
            sizes.append(total_count - prev)
            while len(sizes) < buckets:
                sizes.append(0)
            return sizes

        eq_counts: Dict[str, int] = {}
        for eid, cnt in zip(hot_equipment, _split(hot_target, len(hot_equipment))):
            eq_counts[eid] = cnt
        if others:
            for eid, cnt in zip(others, _split(remaining, len(others))):
                eq_counts[eid] = eq_counts.get(eid, 0) + cnt

        # 过滤掉健康设备的 0 条报警，避免出现在结果中
        eq_counts = {eid: cnt for eid, cnt in eq_counts.items() if cnt > 0}

        levels = list(range(1, len(profile.alarm_levels_weights) + 1))
        total_seconds = int((end - start).total_seconds())
        events: List[AlarmEvent] = []
        for eid, cnt in eq_counts.items():
            dominant_sensor = dominant_by_eq.get(eid)
            dominant_codes = SENSOR_TO_ALARM_CODES.get(dominant_sensor, [])
            code_by_name = {c.code: c for c in ALARM_CODES}
            for _ in range(cnt):
                if dominant_codes and self._rand.random() < profile.dominant_sensor_ratio:
                    chosen_code = self._rand.choice(dominant_codes)
                    chosen = code_by_name[chosen_code]
                else:
                    level = self._rand.choices(levels, weights=profile.alarm_levels_weights)[0]
                    chosen = self.pick_code(level)
                ts = start + timedelta(seconds=self._rand.randint(0, total_seconds))
                events.append(self.generate_one(eid, ts, code=chosen))
        return events


__all__ = [
    "AlarmGenerator",
    "ALARM_CODES",
    "AlarmCode",
    "LEVEL_WEIGHTS",
    "AlarmProfile",
    "PROFILE_DEMO",
    "PROFILE_NORMAL",
    "PROFILE_NOISY",
    "PROFILE_BY_NAME",
]
