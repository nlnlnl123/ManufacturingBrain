# Mock 数据生成器（mock_gen）完整指南

## 概述

`mock_gen` 是项目的假数据生成模块，用于在没有真实产线数据的情况下，生成符合工业场景物理规律的模拟数据。生成的数据涵盖 **SCADA（传感器/报警）**、**MES（工单/生产记录）**、**ERP（维修记录）** 三大系统，支持直接写入 TimescaleDB 或仅生成不写库。

---

## 1. 模块结构

```
mock_gen/
├── __init__.py        # 模块入口，统一导出所有生成器
├── generator.py       # 主入口：一键生成 + CLI + 数据库写入
├── sensors.py         # 传感器时间序列数据生成器
├── alarms.py          # 设备报警事件生成器
└── workorders.py      # 工单 / 生产记录 / 维修记录生成器
```

### 依赖关系

```
mock_gen
├── adapters.scada_adapter  → SensorReading, AlarmEvent 数据模型 + SENSOR_RANGES 传感器范围定义
├── adapters.mes_adapter    → WorkOrder, ProductionRecord 数据模型
├── adapters.erp_adapter    → MaintenanceRecord 数据模型
└── psycopg2                → 数据库写入（可选）
```

---

## 2. 五大生成器详解

### 2.1 SensorDataGenerator — 传感器数据

**文件**：`mock_gen/sensors.py`

**功能**：生成符合物理规律的传感器时间序列读数，包含基线值、高斯噪声、工作周期波动和偶尔的异常值。

**数据模型 `SensorReading`**：

| 字段 | 类型 | 说明 |
|---|---|---|
| `timestamp` | datetime | 时间戳 |
| `equipment_id` | str | 设备ID |
| `sensor_id` | str | 传感器ID，格式：`{TYPE}-{设备后3位}`，如 `TEMPERATURE-001` |
| `sensor_type` | str | 传感器类型 |
| `value` | float | 读数值（保留3位小数） |
| `unit` | str | 单位 |
| `quality_code` | int | 质量码：0=good, 1=uncertain, 2=bad |

**支持的8种传感器类型及合理范围**（定义在 `SCADAAdapter.SENSOR_RANGES`）：

| 传感器类型 | 最小值 | 最大值 | 单位 | 典型场景 |
|---|---|---|---|---|
| `temperature` | 0 | 120 | °C | 主轴/模具温度 |
| `vibration` | 0 | 20 | mm/s | 设备振动 |
| `pressure` | 0 | 200 | MPa | 注塑/液压压力 |
| `current` | 0 | 100 | A | 电机电流 |
| `voltage` | 0 | 500 | V | 供电电压 |
| `spindle_load` | 0 | 100 | % | 主轴负载率 |
| `flow_rate` | 0 | 100 | L/min | 冷却液流量 |
| `clamping_force` | 0 | 5000 | kN | 合模力 |

**生成策略**：

1. **基线值** = 传感器范围中点
2. **周期波动** = 基于小时数的周期项（08:00-18:00 工作时段波动更大，系数0.3；非工作时段系数0.09）
3. **高斯噪声** = N(0, spread × 0.3)
4. **异常注入** = 2% 概率注入异常值（`anomaly_rate=0.02`）：
   - 50% 概率为高异常（最大值 × 1.2）
   - 50% 概率为低异常（最小值 - 10）
   - 异常数据的 `quality_code` 设为 2（bad）

**示例代码**：

```python
from mock_gen import SensorDataGenerator
from datetime import datetime, timedelta, timezone

gen = SensorDataGenerator(anomaly_rate=0.02)
end = datetime.now(timezone.utc)
start = end - timedelta(hours=6)

# 为某台设备生成 temperature 传感器的6小时数据，每60秒一个点
readings = gen.generate_timeseries(
    equipment_id="A-03-001",
    sensor_type="temperature",
    start=start,
    end=end,
    interval_seconds=60,
)
# 生成约 361 个数据点
```

---

### 2.2 AlarmGenerator — 报警事件

**文件**：`mock_gen/alarms.py`

**功能**：生成设备报警事件，支持严重度偏好调节。

**数据模型 `AlarmEvent`**：

| 字段 | 类型 | 说明 |
|---|---|---|
| `timestamp` | datetime | 报警时间 |
| `equipment_id` | str | 设备ID |
| `alarm_code` | str | 报警码 |
| `alarm_level` | int | 严重等级：1=info, 2=warning, 3=critical |
| `description` | str | 报警描述 |
| `status` | str | 状态：active / acknowledged / cleared |

**10种预定义报警码**：

| 报警码 | 等级 | 描述 |
|---|---|---|
| `TEMP_HIGH_01` | 3 | 主轴温度超过安全阈值 |
| `TEMP_HIGH_02` | 2 | 主轴温度超过预警阈值 |
| `VIB_WARN_01` | 2 | 振动值超过预警阈值 |
| `VIB_HIGH_01` | 3 | 振动值严重超限 |
| `PRES_LOW_01` | 3 | 注塑压力低于设定值 |
| `PRES_HIGH_01` | 3 | 压力超过安全阈值 |
| `CUR_OVER_01` | 2 | 电流过载 |
| `LOAD_HIGH_01` | 2 | 主轴负载过高 |
| `FLOW_LOW_01` | 1 | 冷却液流量偏低 |
| `CLAMP_LOW_01` | 3 | 合模力不足 |

**严重等级分布**：

| 等级 | 名称 | 默认权重 |
|---|---|---|
| 1 | info（信息） | 55% |
| 2 | warning（预警） | 30% |
| 3 | critical（严重） | 15% |

> 可通过 `severity_bias` 参数调整：>1 增加严重报警比例，<1 减少。

**状态分布**：active(30%), acknowledged(30%), cleared(40%)

**示例代码**：

```python
from mock_gen import AlarmGenerator

# severity_bias=1.5 表示增加严重报警的生成比例
gen = AlarmGenerator(severity_bias=1.5)
alarms = gen.generate_batch(
    equipment_ids=["A-03-001", "A-03-002", "B-01-001"],
    count=100,
)
# 生成100条随机报警事件
```

---

### 2.3 WorkOrderGenerator — 工单

**文件**：`mock_gen/workorders.py`

**功能**：生成 MES 工单数据，模拟计划、执行、完成等全生命周期。

**数据模型 `WorkOrder`**：

| 字段 | 类型 | 说明 |
|---|---|---|
| `workorder_id` | str | 工单ID，格式 `WO-20260617-001` |
| `equipment_id` | str | 关联设备ID |
| `product_code` | str | 产品编码（6种预定义） |
| `planned_start_time` | datetime | 计划开始时间 |
| `planned_end_time` | datetime | 计划结束时间 |
| `actual_start_time` | datetime | 实际开始时间（可能为 None） |
| `actual_end_time` | datetime | 实际结束时间（可能为 None） |
| `status` | str | 工单状态 |
| `priority` | int | 优先级 1-5 |
| `assigned_to` | str | 负责师傅 |
| `description` | str | 描述 |

**工单状态分布**：

| 状态 | 权重 | 说明 |
|---|---|---|
| `planned` | 15% | 已计划未开始 |
| `in_progress` | 35% | 进行中 |
| `completed` | 40% | 已完成 |
| `delayed` | 7% | 延期 |
| `cancelled` | 3% | 已取消 |

> **逻辑规则**：只有 `in_progress`、`completed`、`delayed` 状态才有 `actual_start_time`；只有 `completed` 才有 `actual_end_time`。

**产品编码**：`P-2024-A001` ~ `P-2024-C001`（共6种）

**负责人员**：张师傅、李师傅、王师傅、赵师傅、陈师傅

**示例代码**：

```python
from mock_gen import WorkOrderGenerator

gen = WorkOrderGenerator()
workorders = gen.generate_batch(
    equipment_ids=["A-03-001", "B-01-001"],
    count=20,
)
# 生成20条工单，设备轮流分配
```

---

### 2.4 ProductionRecordGenerator — 生产记录

**文件**：`mock_gen/workorders.py`

**功能**：基于工单生成对应的生产记录，模拟产量、废品率和OEE。

**数据模型 `ProductionRecord`**：

| 字段 | 类型 | 说明 |
|---|---|---|
| `record_id` | int | 记录ID（由数据库自动生成，固定为0） |
| `workorder_id` | str | 关联工单ID |
| `equipment_id` | str | 关联设备ID |
| `shift_id` | str | 班次：`DAY-A` / `DAY-B` / `NIGHT` |
| `planned_quantity` | int | 计划产量（默认100） |
| `actual_quantity` | int | 实际产量 |
| `defect_quantity` | int | 废品数量 |
| `oee_percent` | float | OEE综合效率 60-95% |
| `record_time` | datetime | 记录时间 |

**生成逻辑**：

1. OEE = random(60, 95)%
2. 实际产量 ≈ planned × OEE / 100 × random(0.9, 1.05)
3. 废品数 = 实际产量 × random(0, 5)%

**示例代码**：

```python
from mock_gen import ProductionRecordGenerator

gen = ProductionRecordGenerator()
record = gen.generate_one(
    workorder_id="WO-20260617-001",
    equipment_id="A-03-001",
    planned_quantity=200,
)
# record.actual_quantity ≈ 130-190, record.defect_quantity ≈ 0-9
```

---

### 2.5 MaintenanceRecordGenerator — 维修记录

**文件**：`mock_gen/workorders.py`

**功能**：生成 ERP 系统中的设备维修记录。

**数据模型 `MaintenanceRecord`**：

| 字段 | 类型 | 说明 |
|---|---|---|
| `record_id` | str | 维修记录ID，格式 `MR-20260617-0001` |
| `equipment_id` | str | 设备ID |
| `maintenance_type` | str | 维修类型 |
| `fault_pattern_id` | str/None | 关联故障模式ID（60%概率有值） |
| `alarm_codes` | list[str] | 关联报警码列表 |
| `description` | str | 描述 |
| `root_cause` | str/None | 根因分析 |
| `solution` | str | 解决方案 |
| `started_at` | datetime | 开始时间 |
| `completed_at` | datetime | 完成时间 |
| `technician_id` | str | 技术员ID |
| `parts_used` | list[dict] | 使用备件列表 |
| `status` | str | 状态（固定为 completed） |

**维修类型分布**：

| 类型 | 权重 | 说明 |
|---|---|---|
| `preventive` | 50% | 预防性维修（无报警码、无根因、无备件） |
| `corrective` | 35% | 纠正性维修 |
| `emergency` | 15% | 紧急维修 |

**根因选项**：轴承磨损、密封圈老化、润滑油污染、传感器漂移、电路接触不良、冷却系统堵塞

**备件选项**：`SP-BEARING-001`（轴承）、`SP-PUMP-001`（泵）、`SP-BELT-001`（皮带）、`SP-HEATER-001`（加热器）

**技术员**：T001 ~ T004

**示例代码**：

```python
from mock_gen import MaintenanceRecordGenerator

gen = MaintenanceRecordGenerator()
record = gen.generate_one(
    equipment_id="A-03-001",
    days_ago=5,  # 5天前的维修
)
```

---

## 3. 一键生成与运行

### 默认输出目录

**默认输出到 `D:\6月项目\assets\data` 目录**，生成 5 个 JSON 文件：

| 输出文件 | 内容 |
|---|---|
| `sensor_data.json` | 传感器时间序列读数 |
| `alarms.json` | 设备报警事件 |
| `workorders.json` | MES 工单 |
| `production_records.json` | 生产记录 |
| `maintenance_records.json` | 维修记录 |

> **无需数据库连接**：默认模式使用内置的 8 台设备列表（`DEFAULT_EQUIPMENT_LIST`），无需 TimescaleDB 运行即可生成数据。

### CLI 命令行运行

```powershell
cd D:\6月项目

# 默认参数：尝试写库，DB 未启动时自动降级为 JSON 输出到 assets/data/
python -m mock_gen.generator

# 自定义参数
python -m mock_gen.generator --hours 48 --alarms 100 --workorders 50 --maintenance 20

# 指定自定义输出目录
python -m mock_gen.generator --output ./my_data

# 仅生成 JSON 不写入数据库
python -m mock_gen.generator --no-write

# 指定设备
python -m mock_gen.generator --equipment "A-03-001,A-03-002"

# 自定义采样间隔（30秒）
python -m mock_gen.generator --interval 30
```

**完整 CLI 参数表**：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--hours` | 24 | 传感器数据回溯小时数 |
| `--alarms` | 50 | 报警条数 |
| `--workorders` | 20 | 工单条数 |
| `--maintenance` | 30 | 维修记录条数 |
| `--production-per-wo` | 1 | 每条工单对应的生产记录数 |
| `--equipment` | 无 | 限定设备ID（逗号分隔） |
| `--interval` | 60 | 传感器采样间隔（秒） |
| `--output` | `D:\6月项目\assets\data` | JSON 输出目录 |
| `--no-write` | false | 仅生成 JSON 不写入数据库 |
| `--log-level` | INFO | 日志级别 |

### Python API 调用

```python
from mock_gen import run_generation

result = run_generation(
    hours=24,
    alarm_count=50,
    workorder_count=20,
    maintenance_count=30,
    production_per_wo=1,
    sample_interval_seconds=60,
    output_dir="D:/6月项目/assets/data",  # 默认值
    write_db=True,   # 设为 False 则仅生成 JSON
    verbose=True,
)
print(result)
# {'sensors': 4320, 'alarms': 50, 'workorders': 20, 'production': 20, 'maintenance': 30}
```

### 单独使用生成器

```python
from mock_gen import (
    SensorDataGenerator,
    AlarmGenerator,
    WorkOrderGenerator,
    ProductionRecordGenerator,
    MaintenanceRecordGenerator,
)

# 按需单独使用任一生成器
sensor_gen = SensorDataGenerator(anomaly_rate=0.05)
alarm_gen = AlarmGenerator(severity_bias=1.2)
wo_gen = WorkOrderGenerator()
prod_gen = ProductionRecordGenerator()
maint_gen = MaintenanceRecordGenerator()
```

---

## 4. 输出方式

### 4.1 JSON 文件输出（默认）

默认输出到 `D:\6月项目\assets\data` 目录，无需任何数据库依赖：

```
assets/data/
├── sensor_data.json          # 传感器时间序列
├── alarms.json               # 报警事件
├── workorders.json           # 工单
├── production_records.json   # 生产记录
└── maintenance_records.json  # 维修记录
```

**内置默认设备列表**（8台设备，定义在 `generator.py` 的 `DEFAULT_EQUIPMENT_LIST`）：

| 设备ID | 传感器类型 |
|---|---|
| A-03-001 | temperature, vibration, spindle_load, current |
| A-03-002 | temperature, vibration, pressure |
| A-03-003 | temperature, current, voltage |
| B-01-001 | temperature, pressure, flow_rate |
| B-01-002 | temperature, vibration, clamping_force |
| B-02-001 | pressure, current, flow_rate |
| C-01-001 | temperature, vibration, spindle_load |
| C-01-002 | temperature, pressure, current |

### 4.2 数据库写入（可选 --write-db）

使用 `--write-db` 参数时，数据会**同时**写入 TimescaleDB：

| 数据类型 | 目标表 | 冲突策略 |
|---|---|---|
| 传感器读数 | `scada_sensor_data` | `ON CONFLICT (time, equipment_id, sensor_id) DO NOTHING` |
| 报警事件 | `scada_alarms` | `ON CONFLICT DO NOTHING` |
| 工单 | `mes_workorders` | `ON CONFLICT (workorder_id) DO NOTHING` |
| 生产记录 | `mes_production_records` | 无冲突处理 |
| 维修记录 | `maintenance_records` | `ON CONFLICT (record_id) DO NOTHING` |

**数据库连接配置**（通过环境变量或 `.env` 文件设置）：

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `TIMESCALEDB_HOST` | localhost | 数据库主机 |
| `TIMESCALEDB_PORT` | 5432 | 端口 |
| `TIMESCALEDB_DB` | manufacturing | 数据库名 |
| `TIMESCALEDB_USER` | manufacturing | 用户名 |
| `TIMESCALEDB_PASSWORD` | devpassword | 密码 |

---

## 5. 数据流向总览

```
                          ┌─────────────────────┐
                          │   mock_gen/generator │  ← CLI 入口 / Python API
                          └──────────┬──────────┘
                                     │
              ┌──────────────────────┼──────────────────────┐
              │                      │                      │
    ┌─────────▼──────────┐ ┌────────▼─────────┐ ┌─────────▼──────────┐
    │  SensorDataGenerator│ │  AlarmGenerator   │ │ WorkOrderGenerator │
    │  (传感器时间序列)    │ │  (报警事件)       │ │  (工单)             │
    └─────────┬──────────┘ └────────┬──────────┘ └─────────┬──────────┘
              │                      │                      │
              │              ┌───────▼──────────┐  ┌────────▼──────────────┐
              │              │ProductionRecGen  │  │MaintenanceRecordGen   │
              │              │(生产记录)         │  │(维修记录)              │
              │              └───────┬──────────┘  └────────┬──────────────┘
              │                      │                      │
    ┌─────────▼──────────────────────▼──────────────────────▼──────────┐
    │                         JSON 文件输出（默认）                      │
    │                    D:\6月项目\assets\data\*.json                        │
    │  sensor_data.json | alarms.json | workorders.json |              │
    │  production_records.json | maintenance_records.json               │
    └──────────────────────────────────────────────────────────────────┘
                                    │
                          --write-db 可选
                                    ▼
    ┌──────────────────────────────────────────────────────────────────┐
    │                    TimescaleDB 数据库（可选）                      │
    │  scada_sensor_data | scada_alarms | mes_workorders |             │
    │  mes_production_records | maintenance_records                     │
    └──────────────────────────────────────────────────────────────────┘
```

---

## 6. 前置条件

### 默认模式（自动降级）

直接运行即可，行为如下：

```powershell
python -m mock_gen.generator
```

- **DB 可用时**：数据同时写入 TimescaleDB + 输出 JSON 到 `assets/data/`
- **DB 不可用时**：自动降级，仅输出 JSON 到 `D:\6月项目\assets\data` 目录
- 使用内置的 8 台设备列表（`DEFAULT_EQUIPMENT_LIST`）

### 纯 JSON 模式（--no-write）

强制不连接数据库，仅生成 JSON：

```powershell
python -m mock_gen.generator --no-write
```

### 数据库前置条件（写库时）

1. **TimescaleDB 运行中**（Docker 容器 `timescaledb` 已启动）
2. **数据库 schema 已初始化**（`init-scripts/timescaledb/01-init-schema.sql` 已执行）
3. **`equipment_master` 表已有设备数据**（如有则从 DB 读取，否则回退到内置设备列表）
4. **Python 依赖已安装**：`psycopg2`, `pydantic`（包含在项目 requirements 中）
