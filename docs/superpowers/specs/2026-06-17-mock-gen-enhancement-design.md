# mock_gen 增强设计文档

## 1. 设计目标

在现有 mock_gen 基础上，以**最小改动**实现：

1. **跨系统数据关联**：传感器异常 → 报警 → 工单 → 维修记录的因果链
2. **产线拓扑扩展**：从 8 台设备扩展到 3 条产线 12 台设备
3. **新增业务维度**：质量检测记录 + 能耗数据

保持代码简洁，适合个人简历展示。

---

## 2. 产线拓扑与设备扩展

### 2.1 产线定义

```python
PRODUCTION_LINES = {
    "LINE-A": {
        "name": "注塑产线",
        "process": ["上料", "注塑", "冷却", "取件"],
        "equipment": [
            ("A-01-001", ["temperature", "pressure", "flow_rate"]),           # 上料：温控+液压
            ("A-02-001", ["temperature", "pressure", "clamping_force"]),      # 注塑：核心参数
            ("A-03-001", ["temperature", "flow_rate"]),                       # 冷却
            ("A-04-001", ["vibration", "current"]),                           # 取件机械臂
        ]
    },
    "LINE-B": {
        "name": "机加产线",
        "process": ["装夹", "车削", "铣削", "质检"],
        "equipment": [
            ("B-01-001", ["pressure", "current"]),                            # 装夹
            ("B-02-001", ["temperature", "vibration", "spindle_load"]),       # 车削主轴
            ("B-03-001", ["temperature", "vibration", "spindle_load"]),       # 铣削主轴
            ("B-04-001", ["current", "voltage"]),                             # 质检台
        ]
    },
    "LINE-C": {
        "name": "装配产线",
        "process": ["预装", "总装", "测试", "包装"],
        "equipment": [
            ("C-01-001", ["current", "pressure"]),                            # 预装
            ("C-02-001", ["current", "voltage", "pressure"]),                 # 总装
            ("C-03-001", ["current", "voltage"]),                             # 测试台
            ("C-04-001", ["vibration", "current"]),                           # 包装
        ]
    },
}
```

### 2.2 设备元数据

新增 `equipment_meta` 字典，记录每台设备的产线归属和工位：

```python
EQUIPMENT_META = {
    "A-01-001": {"line": "LINE-A", "process": "上料", "name": "上料机"},
    "A-02-001": {"line": "LINE-A", "process": "注塑", "name": "注塑机"},
    # ...
}
```

---

## 3. 跨系统数据关联（ScenarioGenerator）

### 3.1 核心思想

`ScenarioGenerator` 不替换现有生成器，而是**编排**它们：

1. 选择目标设备和异常类型
2. 调用 `SensorDataGenerator` 生成"带异常模式"的时间序列
3. 根据异常自动生成关联报警
4. 根据报警自动生成工单和维修记录
5. 所有数据通过 `correlation_id` 关联

### 3.2 场景模板

```python
SCENARIOS = {
    "overheat": {
        "name": "设备过热",
        "sensor_type": "temperature",
        "pattern": "gradual_rise",  # 温度逐渐升高
        "threshold": 90,            # 超过90度触发报警
        "alarm_code": "TEMP_HIGH_01",
        "alarm_level": 3,
        "workorder_type": "emergency",
        "maintenance_type": "corrective",
    },
    "vibration_spike": {
        "name": "振动突增",
        "sensor_type": "vibration",
        "pattern": "sudden_spike",  # 突然跳变
        "threshold": 15,
        "alarm_code": "VIB_HIGH_01",
        "alarm_level": 3,
        "workorder_type": "emergency",
        "maintenance_type": "corrective",
    },
    "pressure_drop": {
        "name": "压力下降",
        "sensor_type": "pressure",
        "pattern": "gradual_drop",
        "threshold": 50,
        "alarm_code": "PRES_LOW_01",
        "alarm_level": 2,
        "workorder_type": "planned",
        "maintenance_type": "preventive",
    },
}
```

### 3.3 异常模式注入

在 `SensorDataGenerator` 中新增 `inject_pattern` 方法：

```python
def inject_pattern(
    self,
    readings: List[SensorReading],
    pattern: str,           # "gradual_rise" | "sudden_spike" | "gradual_drop"
    start_index: int,
    duration: int,          # 持续点数
    severity: float = 1.0,  # 严重程度系数
) -> List[SensorReading]:
    """在指定位置注入异常模式，返回被修改的读数列表"""
```

**模式实现**：
- `gradual_rise`：从基线开始，每点增加 `severity * 2`，直到超过阈值
- `sudden_spike`：单点突增到 `max * 1.5`，然后缓慢回落
- `gradual_drop`：从基线开始，每点减少 `severity * 3`

### 3.4 关联数据生成流程

```python
class ScenarioGenerator:
    def generate_scenario(
        self,
        equipment_id: str,
        scenario_type: str,
        start_time: datetime,
    ) -> ScenarioResult:
        """生成一个完整的异常场景及其关联数据"""
        # 1. 获取场景模板
        template = SCENARIOS[scenario_type]
        correlation_id = f"SC-{uuid.uuid4().hex[:8]}"

        # 2. 生成带异常的传感器数据
        sensor_gen = SensorDataGenerator()
        readings = sensor_gen.generate_timeseries(...)
        # 在末尾注入异常模式
        modified_readings = sensor_gen.inject_pattern(readings, template["pattern"], ...)

        # 3. 找到第一个超过阈值的点，生成报警
        alarm_time = first_exceeding_point.timestamp
        alarm = AlarmEvent(
            timestamp=alarm_time,
            equipment_id=equipment_id,
            alarm_code=template["alarm_code"],
            alarm_level=template["alarm_level"],
            correlation_id=correlation_id,  # 关联ID
        )

        # 4. 根据报警生成工单（2小时后）
        workorder = WorkOrder(
            workorder_id=f"WO-{correlation_id}-01",
            equipment_id=equipment_id,
            status="completed",
            correlation_id=correlation_id,
        )

        # 5. 根据工单生成维修记录
        maintenance = MaintenanceRecord(
            record_id=f"MR-{correlation_id}-01",
            equipment_id=equipment_id,
            maintenance_type=template["maintenance_type"],
            correlation_id=correlation_id,
        )

        return ScenarioResult(
            correlation_id=correlation_id,
            readings=modified_readings,
            alarm=alarm,
            workorder=workorder,
            maintenance=maintenance,
        )
```

### 3.5 关联ID设计

所有关联数据共享同一个 `correlation_id`：

| 数据类型 | correlation_id 示例 | 说明 |
|---------|-------------------|------|
| 传感器读数 | `SC-a1b2c3d4` | 异常段的所有读数都带此ID |
| 报警 | `SC-a1b2c3d4` | 触发报警 |
| 工单 | `SC-a1b2c3d4` | `WO-SC-a1b2c3d4-01` |
| 维修记录 | `SC-a1b2c3d4` | `MR-SC-a1b2c3d4-01` |

---

## 4. 新增业务维度

### 4.1 质量检测记录（QualityRecord）

**数据模型**：

```python
class QualityRecord:
    record_id: str          # Q-20260617-001
    workorder_id: str       # 关联工单
    equipment_id: str       # 质检设备
    inspection_type: str    # dimension | appearance | function
    result: str             # pass | fail
    defect_type: Optional[str]  # 缺陷类型（fail时有）
    inspector_id: str       # 检验员
    record_time: datetime
```

**生成规则**：
- 与生产记录 1:1 关联
- 结果 90% pass，10% fail
- fail 时随机选择缺陷类型：尺寸超差、表面划伤、功能失效

### 4.2 能耗数据（EnergyConsumption）

**数据模型**：

```python
class EnergyConsumption:
    record_id: str
    equipment_id: str
    record_time: datetime
    power_kwh: float        # 电力消耗
    compressed_air_m3: float  # 压缩空气
    cooling_water_l: float  # 冷却水
    status: str             # running | idle | fault
```

**生成规则**：
- 根据设备状态决定能耗基线：
  - `running`：power = baseline × 1.0
  - `idle`：power = baseline × 0.3
  - `fault`：power = baseline × 1.3（异常高）
- 基线按设备类型预设（注塑机高，质检台低）

---

## 5. 主流程改造

### 5.1 新的生成流程

```python
async def run_generation(...):
    result = {...}

    # 1. 生成"正常"数据（保持现有逻辑）
    normal_readings = sensor_gen.generate_timeseries(...)
    normal_alarms = alarm_gen.generate_batch(...)
    normal_workorders = wo_gen.generate_batch(...)
    ...

    # 2. 生成"场景"数据（新增）
    scenario_gen = ScenarioGenerator()
    scenarios = []
    for _ in range(scenario_count):  # 默认生成 3 个场景
        eq = random.choice(equipment_ids)
        scenario_type = random.choice(list(SCENARIOS.keys()))
        scenario = scenario_gen.generate_scenario(eq, scenario_type, ...)
        scenarios.append(scenario)

    # 3. 合并数据
    all_readings = normal_readings + [r for s in scenarios for r in s.readings]
    all_alarms = normal_alarms + [s.alarm for s in scenarios]
    all_workorders = normal_workorders + [s.workorder for s in scenarios]
    all_maintenance = normal_maintenance + [s.maintenance for s in scenarios]

    # 4. 生成质量检测和能耗（新增）
    quality_records = generate_quality_records(all_workorders)
    energy_records = generate_energy_consumption(equipment_ids, hours)

    # 5. 输出（JSON + DB）
    _write_json(..., "quality_records.json", quality_records)
    _write_json(..., "energy_consumption.json", energy_records)
```

### 5.2 CLI 参数扩展

```python
parser.add_argument("--scenarios", type=int, default=3, help="生成的关联场景数量")
parser.add_argument("--quality-rate", type=float, default=0.1, help="质检不合格率")
```

---

## 6. 输出文件

新增两个 JSON 输出文件：

```
assets/data/
├── sensor_data.json
├── alarms.json
├── workorders.json
├── production_records.json
├── maintenance_records.json
├── quality_records.json       # 新增
└── energy_consumption.json    # 新增
```

---

## 7. 数据库表扩展

如需写入数据库，新增两张表：

```sql
-- 质量检测记录
CREATE TABLE quality_records (
    record_id TEXT PRIMARY KEY,
    workorder_id TEXT REFERENCES mes_workorders(workorder_id),
    equipment_id TEXT,
    inspection_type TEXT,
    result TEXT,
    defect_type TEXT,
    inspector_id TEXT,
    record_time TIMESTAMPTZ
);

-- 能耗数据
CREATE TABLE energy_consumption (
    record_id TEXT PRIMARY KEY,
    equipment_id TEXT,
    record_time TIMESTAMPTZ,
    power_kwh DOUBLE PRECISION,
    compressed_air_m3 DOUBLE PRECISION,
    cooling_water_l DOUBLE PRECISION,
    status TEXT
);
```

---

## 8. 实现顺序

1. **Phase 1**：扩展设备列表和产线拓扑（修改 `generator.py` 中的 `DEFAULT_EQUIPMENT_LIST`）
2. **Phase 2**：新增 `ScenarioGenerator` 和异常模式注入
3. **Phase 3**：新增质量检测和能耗生成器
4. **Phase 4**：更新 CLI 参数和 JSON 输出
5. **Phase 5**：可选的数据库表和写入逻辑

---

## 9. 简历描述建议

> 设计了工业制造场景的跨系统数据关联生成方案，实现传感器异常→报警→工单→维修记录的因果链模拟；扩展至3条产线12台设备的拓扑结构；新增质量检测与能耗维度，支持一键生成具有业务逻辑一致性的Mock数据。
