# 多故障类型 Alarm Profile 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修改 demo profile，使 4 台设备各有不同的主导故障类型，1 台固定设备保持健康，24h 报警总量 60-100 条。

**Architecture:** 扩展 `mock_gen/alarms.py` 中的 `AlarmProfile`，新增 `distinct_fault_types` 和 `dominant_sensor_ratio` 字段；`generate_batch` 在启用该标志时，固定 1 台健康设备，为其余 4 台热点设备按实际传感器配置分配不同主导传感器类型，并按比例生成对应报警码。

**Tech Stack:** Python 3.11, dataclasses, pytest

## Global Constraints

- 默认 demo profile：总量 60-100，4 台热点设备，1 台固定健康设备。
- 4 台热点设备的主导传感器类型尽量严格不同，若设备配置不足则动态降级。
- 主导类型占比约 75%，其余 25% 保持随机性。
- 不改前端、不改后端统计接口、不新增独立 profile。
- 所有变更必须附带测试并通过 `pytest tests/test_mock_gen_alarms.py tests/test_mock_gen_generator_args.py`。

---

## File Structure

| 文件 | 责任 |
|------|------|
| `mock_gen/alarms.py` | 扩展 `AlarmProfile`，新增 `SENSOR_TO_ALARM_CODES` 映射，改造 `generate_batch` |
| `tests/test_mock_gen_alarms.py` | 更新/新增测试，验证 4 故障 + 1 健康 + 主导类型差异 |
| `scripts/reset-mock-alarms.ps1` | 无需改动，已支持 `--alarm-profile demo` |

---

## Task 1: 扩展 AlarmProfile 数据结构

**Files:**
- Modify: `mock_gen/alarms.py`（`AlarmProfile` dataclass 和 `PROFILE_DEMO`）
- Test: `tests/test_mock_gen_alarms.py`

**Interfaces:**
- Consumes: 无
- Produces:
  - `AlarmProfile.distinct_fault_types: bool`
  - `AlarmProfile.dominant_sensor_ratio: float`
  - 更新后的 `PROFILE_DEMO`

- [ ] **Step 1: 编写失败测试**

```python
# tests/test_mock_gen_alarms.py
def test_demo_profile_has_distinct_fault_types_enabled():
    from mock_gen.alarms import PROFILE_DEMO
    assert PROFILE_DEMO.distinct_fault_types is True
    assert PROFILE_DEMO.dominant_sensor_ratio == 0.75
    assert PROFILE_DEMO.total_alarms == (60, 100)
    assert PROFILE_DEMO.hot_equipment_count == 4
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_mock_gen_alarms.py::test_demo_profile_has_distinct_fault_types_enabled -v`

Expected: FAIL with `AttributeError: 'AlarmProfile' object has no attribute 'distinct_fault_types'`

- [ ] **Step 3: 扩展 AlarmProfile 并更新 PROFILE_DEMO**

```python
# mock_gen/alarms.py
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
    hot_equipment_alarm_ratio=1.0,
    alarm_levels_weights=(1, 3, 6),
    distinct_fault_types=True,
    dominant_sensor_ratio=0.75,
)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_mock_gen_alarms.py::test_demo_profile_has_distinct_fault_types_enabled -v`

Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add mock_gen/alarms.py tests/test_mock_gen_alarms.py
git commit -m "feat(mock): extend AlarmProfile with distinct fault type support"
```

---

## Task 2: 新增传感器到报警码映射

**Files:**
- Modify: `mock_gen/alarms.py`
- Test: `tests/test_mock_gen_alarms.py`

**Interfaces:**
- Consumes: `ALARM_CODES`
- Produces: `SENSOR_TO_ALARM_CODES: Dict[str, List[str]]`

- [ ] **Step 1: 编写失败测试**

```python
# tests/test_mock_gen_alarms.py
def test_sensor_to_alarm_codes_mapping():
    from mock_gen.alarms import SENSOR_TO_ALARM_CODES
    assert "temperature" in SENSOR_TO_ALARM_CODES
    assert "TEMP_HIGH_01" in SENSOR_TO_ALARM_CODES["temperature"]
    assert "vibration" in SENSOR_TO_ALARM_CODES
    assert "pressure" in SENSOR_TO_ALARM_CODES
    assert "current" in SENSOR_TO_ALARM_CODES
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_mock_gen_alarms.py::test_sensor_to_alarm_codes_mapping -v`

Expected: FAIL with `ImportError: cannot import name 'SENSOR_TO_ALARM_CODES'`

- [ ] **Step 3: 新增映射字典**

```python
# mock_gen/alarms.py，放在 ALARM_CODES 定义之后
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

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_mock_gen_alarms.py::test_sensor_to_alarm_codes_mapping -v`

Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add mock_gen/alarms.py tests/test_mock_gen_alarms.py
git commit -m "feat(mock): add sensor-to-alarm-code mapping"
```

---

## Task 3: 改造 generate_batch 支持固定健康设备 + 不同主导传感器

**Files:**
- Modify: `mock_gen/alarms.py`
- Test: `tests/test_mock_gen_alarms.py`

**Interfaces:**
- Consumes: `AlarmProfile.distinct_fault_types`, `AlarmProfile.dominant_sensor_ratio`, `SENSOR_TO_ALARM_CODES`
- Produces: 更新后的 `AlarmGenerator.generate_batch(...)` 行为

- [ ] **Step 1: 编写失败测试**

```python
# tests/test_mock_gen_alarms.py
def test_demo_profile_generates_four_distinct_fault_types():
    from mock_gen.alarms import AlarmGenerator, PROFILE_DEMO

    equipment_ids = ["A-03-001", "A-03-002", "A-03-003", "B-01-001", "B-01-002"]
    sensors_by_eq = {
        "A-03-001": ["temperature", "vibration", "spindle_load", "current"],
        "A-03-002": ["temperature", "vibration", "spindle_load"],
        "A-03-003": ["temperature", "pressure", "flow_rate"],
        "B-01-001": ["temperature", "pressure", "clamping_force"],
        "B-01-002": ["temperature", "pressure", "clamping_force"],
    }
    gen = AlarmGenerator(seed=42)
    from datetime import datetime, timedelta, timezone
    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=24)

    alarms = gen.generate_batch(
        equipment_ids, PROFILE_DEMO, start, end, sensors_by_eq=sensors_by_eq
    )

    total = len(alarms)
    assert 60 <= total <= 100, f"total alarms {total} out of range"

    counts = {}
    for a in alarms:
        counts[a.equipment_id] = counts.get(a.equipment_id, 0) + 1

    # 4 台设备有报警，1 台健康
    assert len(counts) == 4, f"expected 4 equipments with alarms, got {len(counts)}"
    healthy = [eid for eid in equipment_ids if eid not in counts]
    assert len(healthy) == 1, f"expected 1 healthy equipment, got {healthy}"
    # 固定最后一台为健康设备（按字母顺序最后一名）
    assert healthy[0] == sorted(equipment_ids)[-1]

    # 验证主导类型差异：每台设备的报警码主要来自不同传感器
    # 简单检查：4 台设备的 top alarm code 集合至少包含 3 种不同传感器前缀
    def _sensor_prefix(code: str) -> str:
        for prefix in ["TEMP", "VIB", "PRES", "CUR", "LOAD", "FLOW", "CLAMP"]:
            if code.startswith(prefix):
                return prefix
        return "OTHER"

    top_codes = []
    for eid in counts:
        eq_alarms = [a for a in alarms if a.equipment_id == eid]
        code_counts = {}
        for a in eq_alarms:
            code_counts[a.alarm_code] = code_counts.get(a.alarm_code, 0) + 1
        top_code = max(code_counts, key=code_counts.get)
        top_codes.append(top_code)

    prefixes = {_sensor_prefix(c) for c in top_codes}
    assert len(prefixes) >= 3, f"expected at least 3 distinct sensor prefixes, got {prefixes}"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_mock_gen_alarms.py::test_demo_profile_generates_four_distinct_fault_types -v`

Expected: FAIL with `TypeError: generate_batch() got an unexpected keyword argument 'sensors_by_eq'`

- [ ] **Step 3: 改造 generate_batch**

修改 `AlarmGenerator.generate_batch` 签名：

```python
def generate_batch(
    self,
    equipment_ids: List[str],
    alarm_count_or_profile: Union[int, AlarmProfile],
    start: datetime = None,
    end: datetime = None,
    sensors_by_eq: Optional[Dict[str, List[str]]] = None,
) -> List[AlarmEvent]:
```

在 profile 处理之后、生成事件之前，增加健康设备和主导传感器分配逻辑：

```python
# 固定健康设备：按字母顺序最后一台
sorted_eq = sorted(equipment_ids)
healthy_equipment = sorted_eq[-1] if sorted_eq else None
active_equipment = [eid for eid in equipment_ids if eid != healthy_equipment]

# 选出热点设备
n_active = len(active_equipment)
hot_count = min(profile.hot_equipment_count, n_active)
if hot_count <= 0:
    return []

if hot_count >= n_active:
    hot_equipment = list(active_equipment)
else:
    hot_equipment = self._rand.sample(active_equipment, hot_count)

# 为每台热点设备分配主导传感器类型
used_sensors: set = set()
dominant_by_eq: Dict[str, str] = {}

# 第一轮：尽量分配不同传感器
for eid in hot_equipment:
    available = set(sensors_by_eq.get(eid, [])) if sensors_by_eq else set()
    if not available:
        available = set(SENSOR_TO_ALARM_CODES.keys())
    candidates = list(available - used_sensors)
    if candidates:
        chosen = self._rand.choice(candidates)
        used_sensors.add(chosen)
        dominant_by_eq[eid] = chosen

# 第二轮：未分配的设备复用已有类型或全局随机
for eid in hot_equipment:
    if eid in dominant_by_eq:
        continue
    available = set(sensors_by_eq.get(eid, [])) if sensors_by_eq else set()
    if not available:
        available = set(SENSOR_TO_ALARM_CODES.keys())
    candidates = list(available) or list(SENSOR_TO_ALARM_CODES.keys())
    dominant_by_eq[eid] = self._rand.choice(candidates)
```

然后按热点设备分配报警数量（保持现有 _split 逻辑，但基于 hot_equipment 而非 equipment_ids）。生成每条报警时：

```python
dominant_sensor = dominant_by_eq.get(eid)
dominant_codes = SENSOR_TO_ALARM_CODES.get(dominant_sensor, [])
for _ in range(cnt):
    if dominant_codes and self._rand.random() < profile.dominant_sensor_ratio:
        code = self._rand.choice(dominant_codes)
        # 根据 code 反查 level
        level = next((c.level for c in ALARM_CODES if c.code == code), 1)
    else:
        level = self._rand.choices(levels, weights=profile.alarm_levels_weights)[0]
    ts = start + timedelta(seconds=self._rand.randint(0, total_seconds))
    events.append(self.generate_one(eid, ts, code=self.pick_code(level)))
```

注意：这里 `pick_code(level)` 会从对应 level 的所有报警码中随机选，不一定是我们想要的 dominant code。需要让 generate_one 支持传入具体 code。当前 generate_one 已支持 `code` 参数，所以可以直接构造 `AlarmCode`：

```python
from adapters.scada_adapter import AlarmEvent  # 已有
# 找到对应的 AlarmCode
code_obj = next((c for c in ALARM_CODES if c.code == code), None)
events.append(self.generate_one(eid, ts, code=code_obj))
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_mock_gen_alarms.py -v`

Expected: PASS（包括新增测试和之前测试）

- [ ] **Step 5: 提交**

```bash
git add mock_gen/alarms.py tests/test_mock_gen_alarms.py
git commit -m "feat(mock): generate distinct fault types across 4 equipments in demo profile"
```

---

## Task 4: 更新 mock_gen/generator.py 传入 sensors_by_eq

**Files:**
- Modify: `mock_gen/generator.py`
- Test: `tests/test_mock_gen_generator_args.py`（无需新增，确保不破坏）

**Interfaces:**
- Consumes: `sensors_by_eq` dict from `run_generation`
- Produces: `alarm_gen.generate_batch(..., sensors_by_eq=sensors_by_eq)`

- [ ] **Step 1: 定位调用点**

在 `mock_gen/generator.py` 的 `run_generation` 中找到：

```python
alarm_gen = AlarmGenerator()
alarm_input = alarm_profile if alarm_profile is not None else alarm_count
normal_alarms = alarm_gen.generate_batch(equipment_ids, alarm_input, start, end)
```

- [ ] **Step 2: 传入 sensors_by_eq**

```python
normal_alarms = alarm_gen.generate_batch(
    equipment_ids, alarm_input, start, end, sensors_by_eq=sensors_by_eq
)
```

`sensors_by_eq` 在 `run_generation` 中已有定义：

```python
sensors_by_eq: Dict[str, List[str]] = {}
for r in meta_rows:
    sc = r["sensors"]
    if isinstance(sc, str):
        sc = json.loads(sc)
    sensors_by_eq[r["equipment_id"]] = sc or []
```

- [ ] **Step 3: 运行相关测试**

Run: `pytest tests/test_mock_gen_alarms.py tests/test_mock_gen_generator_args.py -v`

Expected: PASS

- [ ] **Step 4: 提交**

```bash
git add mock_gen/generator.py
git commit -m "feat(mock): pass sensors_by_eq to alarm generator"
```

---

## Task 5: 端到端验证

**Files:**
- 无代码改动
- 验证对象：数据库 `scada_alarms`、backend API、前端页面

**Interfaces:**
- Consumes: 前面任务完成的脚本和 generator
- Produces: 验证结果

- [ ] **Step 1: 运行重置脚本**

```powershell
$env:TIMESCALEDB_HOST="localhost"; $env:TIMESCALEDB_PORT="5432"; $env:TIMESCALEDB_DB="manufacturing"; $env:TIMESCALEDB_USER="postgres"; $env:TIMESCALEDB_PASSWORD="devpassword"; .\scripts\reset-mock-alarms.ps1
```

Expected:
- 24h 总计在 60-100 之间
- 4 台设备有报警，1 台设备 0 报警

- [ ] **Step 2: 调用 backend API 验证**

```python
import requests
resp = requests.get('http://localhost:8002/api/v1/equipments/overview')
data = resp.json()
print(data['summary'])
print(data['risk_ranking'])
```

Expected:
- `summary['alarms_24h']` 在 60-100 之间
- `summary['total']` == 5
- 4 台设备有 `alarms_24h > 0`
- 1 台设备 `alarms_24h == 0` 且 `health_score` 接近 100

- [ ] **Step 3: 刷新前端页面**

访问 http://localhost:5173/equipment

Expected:
- 24h 报警卡片数字在 60-100 之间
- 风险排行中 4 台设备，top_alarm 各不相同
- 1 台设备显示健康（绿色、0 报警）

- [ ] **Step 4: 提交验证备注（可选）**

如果验证通过，无需额外提交；如有调整则回到 Task 3 修复。

---

## Self-Review

- [x] Spec coverage: 4 故障 + 1 健康、不同主导传感器、动态降级、总量 60-100、只改 demo profile 均已覆盖。
- [x] Placeholder scan: 无 TBD/TODO。
- [x] Type consistency: `AlarmProfile` 新增字段在 Task 1 定义，Task 3 使用；`sensors_by_eq` 在 Task 4 传入，类型一致。

---

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-07-05-multi-fault-alarm-profile.md`. Two execution options:

1. **Subagent-Driven (recommended)** - I dispatch a fresh subagent per task, review between tasks, fast iteration
2. **Inline Execution** - Execute tasks in this session using executing-plans, batch execution with checkpoints

Which approach?
