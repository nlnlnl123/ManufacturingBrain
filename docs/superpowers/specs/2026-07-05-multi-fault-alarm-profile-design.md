# 多故障类型 Alarm Profile 设计文档

## 背景

上一版 demo profile 把 100% 报警集中在 2 台设备，导致页面只有 1-2 台风险设备、3 台健康设备。用户希望演示更丰富的故障场景：4 台设备各呈现一种不同的故障类型，1 台设备保持健康，便于展示多样化的诊断能力。

## 目标

- 24h 报警总量控制在 **60-100 条**。
- **4 台设备有报警，1 台固定设备 0 报警**（健康对比设备）。
- 4 台故障设备的主导传感器类型尽量严格不同（如温度、振动、压力、电流）。
- 同一设备内允许少量其他类型报警，保持一定随机性；主导类型占比约 75%。
- 严重程度自然分布，不强制 4 台都进入 fault/idle 状态，混合即可。

## 非目标

- 不改前端展示逻辑。
- 不改后端统计接口。
- 不新增独立 profile（直接修改 demo profile）。

## 方案

### 1. 扩展 AlarmProfile

在 `mock_gen/alarms.py` 的 `AlarmProfile` 中新增可选字段：

```python
@dataclass(frozen=True)
class AlarmProfile:
    name: str
    total_alarms: Tuple[int, int]
    hot_equipment_count: int
    hot_equipment_alarm_ratio: float
    alarm_levels_weights: Tuple[int, ...]
    # 新增：是否为每台热点设备强制分配不同的主导传感器
    distinct_fault_types: bool = False
    # 新增：主导类型占比（仅 distinct_fault_types=True 时生效）
    dominant_sensor_ratio: float = 0.7
```

### 2. 定义传感器类型到报警码的映射

```python
SENSOR_TO_ALARM_CODES: Dict[str, List[str]] = {
    "temperature": ["TEMP_HIGH_01", "TEMP_HIGH_02"],
    "vibration": ["VIB_WARN_01", "VIB_HIGH_01"],
    "pressure": ["PRES_LOW_01", "PRES_HIGH_01"],
    "current": ["CUR_OVER_01"],
    "spindle_load": ["LOAD_HIGH_01"],
    "flow_rate": ["FLOW_LOW_01"],
    "clamping_force": ["CLAMP_LOW_01"],
}
```

`generate_batch` 为每台热点设备从设备实际配置的传感器列表中随机选一种作为主导类型，并确保不同热点设备的主导类型不重复（如果可选类型足够）。

### 3. 改造 generate_batch

当 `profile.distinct_fault_types=True` 时：

1. 固定 1 台健康设备：从 `equipment_ids` 中按字母顺序或固定索引（如最后一名）选出 1 台作为健康设备，不分配报警。
2. 从剩余设备中选出 `hot_equipment_count` 台热点设备（默认 4 台，若设备不足则取全部剩余）。
3. 对每台热点设备：
   - 收集该设备实际配置的传感器类型。
   - 优先从设备配置中挑选尚未被其他热点设备使用的主导传感器类型，确保 4 台设备尽量各不相同。
   - 如果该设备所有可用传感器类型都已被占用，则动态降级：复用已被占用类型或从全局补充。
4. 为该设备生成报警时：
   - `dominant_sensor_ratio` 比例的报警从主导类型对应的报警码中抽取。
   - 剩余报警按全局 `alarm_levels_weights` 随机抽取其他报警码。
5. 报警级别仍按 `alarm_levels_weights` 控制，不强制与传感器绑定。

### 4. 更新 PROFILE_DEMO

```python
PROFILE_DEMO = AlarmProfile(
    name="demo",
    total_alarms=(60, 100),
    hot_equipment_count=4,
    hot_equipment_alarm_ratio=1.0,
    alarm_levels_weights=(1, 3, 6),
    distinct_fault_types=True,
    dominant_sensor_ratio=0.75,
)
```

### 5. 影响文件

- `mock_gen/alarms.py`：新增 `SENSOR_TO_ALARM_CODES`、扩展 `AlarmProfile`、改造 `generate_batch`。
- `tests/test_mock_gen_alarms.py`：更新断言，验证 4 台设备有报警、主导类型各不相同。
- `scripts/reset-mock-alarms.ps1`：无需改动，已支持 `--alarm-profile demo`。
- `docs/superpowers/plans/2026-07-05-alarm-mock-profile.md`：同步更新。

## 预期效果

- 数据库 5 台设备中，4 台有报警，1 台 0 报警。
- 24h 报警总数 60-100。
- 风险排行中 4 台设备的 `top_alarm` 各不相同（如温度过高、振动异常、压力不足、电流过载）。
- 4 台设备的健康分均较低（critical/warning 混合），呈现不同严重度。

## 测试计划

1. 运行 `pytest tests/test_mock_gen_alarms.py -v`，验证总量、设备数、主导类型差异。
2. 运行 `scripts/reset-mock-alarms.ps1`，验证数据库分布。
3. 刷新前端页面，验证风险排行和重点关注卡片展示 4 种不同故障。

## 兼容性

- `distinct_fault_types` 默认 `False`，不影响 `normal` / `noisy` profile。
- 旧版整数 `alarm_count` 调用不受影响。
