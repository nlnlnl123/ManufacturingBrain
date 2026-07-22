> ⚠️ **已弃用：启动脚本已删除（2026-07-21）**：本文档引用的 `scripts/start-all.ps1` / `scripts/start-all.sh` 已删除。服务现通过 `docker compose -p 6 -f docker-compose.dev.yml --profile full restart` 拉起；mock 数据由 `data-producer` 容器（`PRODUCER_MODE=daemon`）自动生成，文档中的 `mock_gen.generator` 本地调用步骤已不再适用。
>
> # Alarm Mock Profile 设计文档

## 背景

每次打开设备概览页面，24h 报警数显示约 492 次，5 台设备全部为"故障"状态。该数据由 `scripts/start-all.ps1` 调用 `mock_gen.generator` 生成，默认 `--alarms 50` 在少量设备上被反复计算或叠加 scenario alarms，导致报警密度过高、页面视觉压力大、无法体现健康设备与风险设备的对比。

## 目标

- 让 mock 报警数据更贴近演示场景：24h 总量控制在 **30-80 条**。
- 报警集中在 **1-2 台设备**，其余 **2-3 台设备保持 0 报警**。
- 保留高压力场景能力，支持通过 profile 切换。
- 提供一键重置脚本，改完逻辑后能立即清表重跑。

## 非目标

- 不改前端展示逻辑。
- 不改后端统计接口。
- 不改动真实 SCADA 接入逻辑。

## 方案

### 1. Alarm Profile 定义

在 `mock_gen/alarms.py` 中新增 `AlarmProfile` 数据类：

```python
@dataclass
class AlarmProfile:
    name: str
    total_alarms: Tuple[int, int]      # 24h 报警总数范围 (min, max)
    hot_equipment_count: int           # 集中产生报警的设备数
    hot_equipment_alarm_ratio: float   # 这些设备承担的报警比例 (如 0.8)
    alarm_levels_weights: Tuple[int, ...]  # 报警级别权重，控制 critical/warning 比例
```

内置三个 profile：

| Profile | 24h 总量 | 热点设备数 | 热点占比 | 用途 |
|---------|---------|-----------|---------|------|
| `demo`  | 50±20   | 1-2       | 100%    | 默认演示：报警 100% 集中在热点设备，其余设备 0 报警 |
| `normal`| 0-10    | 0-2       | 50%     | 健康产线演示 |
| `noisy` | 400±100 | 全部      | 100%    | 压力测试 / 保留原行为 |

### 2. 生成逻辑调整

`AlarmGenerator.generate_batch` 接收 `profile: AlarmProfile`：

1. 根据 `total_alarms` 随机确定总数 `N`。
2. 按 `hot_equipment_count` 选出热点设备。
3. 热点设备分配 `N * hot_equipment_alarm_ratio` 条报警，剩余均匀或随机分给非热点设备。
4. `normal` profile 下非热点设备强制 0 报警。
5. 报警时间戳在 24h 窗口内随机分布。
6. 报警级别按权重随机生成，确保 critical 不会过多导致所有设备都变 fault。

### 3. CLI 参数

`mock_gen/generator.py` 新增参数：

```python
parser.add_argument(
    "--alarm-profile",
    choices=["demo", "normal", "noisy"],
    default="demo",
    help="报警分布模式（默认 demo）",
)
```

该参数会转换为 `AlarmProfile` 传给 `AlarmGenerator`。

### 4. 启动脚本

- `scripts/start-all.ps1` 第 241 行改为：
  ```powershell
  & $python -m mock_gen.generator --hours 24 --alarm-profile demo --workorders 20 --maintenance 30 --scenarios 0 --quality-rate 0.01
  ```
- `scripts/start-all.sh` 第 163 行做同样修改。

### 5. 一键重置脚本

新增 `scripts/reset-mock-alarms.ps1`：

```powershell
# 1. 清空 scada_alarms 表
# 2. 重新运行 mock_gen.generator --alarm-profile demo
# 3. 输出各设备 24h 报警数
```

实现细节：
- 从环境变量读取 `TIMESCALEDB_HOST/PORT/DB/USER/PASSWORD`。
- 使用 `psycopg2` 执行 `TRUNCATE TABLE scada_alarms RESTART IDENTITY;`。
- 调用 `python -m mock_gen.generator --alarm-profile demo`。
- 生成后查询 `SELECT equipment_id, COUNT(*) FROM scada_alarms GROUP BY equipment_id ORDER BY 2 DESC;` 打印分布。

## 数据流

```
start-all.ps1
    └── python -m mock_gen.generator --alarm-profile demo
            └── AlarmGenerator.generate_batch(profile=PROFILE_DEMO)
                    └── 写入 scada_alarms
                            └── backend /api/v1/equipments/overview 统计 24h 报警
                                    └── EquipmentPage 展示
```

## 预期效果

- 设备概览页面 24h 报警总数约 30-80。
- 1-2 台设备报警较密集（如 40-60 条），显示为 fault/idle。
- 2-3 台设备 0 报警，健康分接近 100，显示为 running。
- 风险排行和重点关注卡片有明确对比。

## 兼容性

- 新增 `--alarm-profile` 为可选参数，默认 `demo`，不影响显式传入 `--alarms` 的老用法。
- 若同时传入 `--alarms` 和 `--alarm-profile`，以 `--alarm-profile` 为准（或报错），需在实现时明确。

## 测试计划

1. 本地运行 `python -m mock_gen.generator --alarm-profile demo --no-write`，检查生成报警数是否在 30-80 之间。
2. 运行 `scripts/reset-mock-alarms.ps1`，清表后重跑，检查页面 24h 报警数。
3. 切换 `--alarm-profile normal` 和 `--alarm-profile noisy`，验证分布差异。

## 文件变更

- `mock_gen/alarms.py`：新增 `AlarmProfile` 和调整 `generate_batch`。
- `mock_gen/generator.py`：新增 CLI 参数 `--alarm-profile`。
- `scripts/start-all.ps1`：mock_gen 调用改用 `--alarm-profile demo`。
- `scripts/start-all.sh`：同上。
- `scripts/reset-mock-alarms.ps1`：新增重置脚本。
