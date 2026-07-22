> ⚠️ **已弃用：启动脚本已删除（2026-07-21）**：本文档引用的 `scripts/start-all.ps1` / `scripts/start-all.sh` 已删除。服务现通过 `docker compose -p 6 -f docker-compose.dev.yml --profile full restart` 拉起；mock 数据由 `data-producer` 容器（`PRODUCER_MODE=daemon`）自动生成，文档中的 `mock_gen.generator` 本地调用步骤已不再适用。
>
> # Alarm Mock Profile 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 通过 `AlarmProfile` 控制 mock 报警分布，让设备概览页面 24h 报警总数降到 30-80 条，并集中在 1-2 台设备上，同时提供一键重置脚本。

**Architecture:** 在 `mock_gen/alarms.py` 中定义 `AlarmProfile` 和内置 profile（demo/normal/noisy），`AlarmGenerator.generate_batch` 按 profile 分配报警数量和设备分布；`mock_gen/generator.py` 新增 `--alarm-profile` CLI 参数；启动脚本改用 demo profile；新增 `scripts/reset-mock-alarms.ps1` 清表并重跑。

**Tech Stack:** Python 3.12, psycopg2, PowerShell 7, TimescaleDB

## Global Constraints

- 默认 profile 为 `demo`，24h 报警总数 50±20，集中在 1-2 台设备。
- `noisy` profile 保留当前高密度行为，用于压力测试。
- 不改前端展示逻辑、不改后端统计接口、不改真实 SCADA 接入逻辑。
- 启动脚本 `scripts/start-all.ps1` 和 `scripts/start-all.sh` 统一改用 `--alarm-profile demo`。
- 新增脚本需从环境变量读取 `TIMESCALEDB_HOST/PORT/DB/USER/PASSWORD`。

---

## File Structure

| 文件 | 责任 |
|------|------|
| `mock_gen/alarms.py` | 定义 `AlarmProfile`，调整 `AlarmGenerator.generate_batch` 按 profile 分配报警 |
| `mock_gen/generator.py` | 新增 `--alarm-profile` CLI 参数，解析后传给 `AlarmGenerator` |
| `scripts/start-all.ps1` | mock_gen 调用改用 `--alarm-profile demo` |
| `scripts/start-all.sh` | mock_gen 调用改用 `--alarm-profile demo` |
| `scripts/reset-mock-alarms.ps1` | 新增：清表、重跑 demo profile、打印报警分布 |

---

## Task 1: 在 mock_gen/alarms.py 中实现 AlarmProfile

**Files:**
- Modify: `mock_gen/alarms.py`
- Test: `tests/test_mock_gen_alarms.py`（新建）

**Interfaces:**
- Consumes: 无
- Produces:
  - `class AlarmProfile`
  - `PROFILE_DEMO: AlarmProfile`
  - `PROFILE_NORMAL: AlarmProfile`
  - `PROFILE_NOISY: AlarmProfile`
  - `AlarmGenerator.generate_batch(equipment_ids, alarm_count_or_profile, start, end, ...) -> List[AlarmEvent]`

- [ ] **Step 1: 编写失败测试**

```python
# tests/test_mock_gen_alarms.py
import pytest
from datetime import datetime, timezone, timedelta
from mock_gen.alarms import AlarmProfile, PROFILE_DEMO, AlarmGenerator


def test_alarm_profile_demo_properties():
    assert PROFILE_DEMO.name == "demo"
    assert PROFILE_DEMO.total_alarms == (30, 70)
    assert PROFILE_DEMO.hot_equipment_count == 2
    assert PROFILE_DEMO.hot_equipment_alarm_ratio == 0.8


def test_generate_batch_with_profile_concentrates_on_hot_equipment():
    gen = AlarmGenerator(seed=42)
    equipment_ids = ["A-03-001", "A-03-002", "A-03-003", "B-01-001", "B-01-002"]
    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=24)
    alarms = gen.generate_batch(equipment_ids, PROFILE_DEMO, start, end)

    total = len(alarms)
    assert 30 <= total <= 70

    counts = {}
    for a in alarms:
        counts[a.equipment_id] = counts.get(a.equipment_id, 0) + 1

    sorted_counts = sorted(counts.values(), reverse=True)
    top_two = sum(sorted_counts[:2])
    assert top_two == total, f"all alarms should be on hot equipment, got {top_two / total:.2%}"
    zero_count = len(equipment_ids) - len(counts)
    assert zero_count >= 2, f"expected at least 2 healthy equipments, got {zero_count}"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_mock_gen_alarms.py -v`

Expected: FAIL with `AlarmProfile not defined` 或 `generate_batch does not accept profile`

- [ ] **Step 3: 实现 AlarmProfile 并改造 generate_batch**

```python
# mock_gen/alarms.py 顶部新增
from dataclasses import dataclass
from typing import Tuple
import random


@dataclass(frozen=True)
class AlarmProfile:
    name: str
    total_alarms: Tuple[int, int]
    hot_equipment_count: int
    hot_equipment_alarm_ratio: float
    alarm_levels_weights: Tuple[int, ...]


PROFILE_DEMO = AlarmProfile(
    name="demo",
    total_alarms=(30, 70),
    hot_equipment_count=2,
    hot_equipment_alarm_ratio=1.0,  # 100% 集中在热点设备，其余设备 0 报警
    alarm_levels_weights=(1, 3, 6),  # level 1(info) : 2(warning) : 3(critical)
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
    hot_equipment_count=0,  # 0 表示全部设备均分
    hot_equipment_alarm_ratio=1.0,
    alarm_levels_weights=(2, 4, 8),
)

PROFILE_BY_NAME = {
    "demo": PROFILE_DEMO,
    "normal": PROFILE_NORMAL,
    "noisy": PROFILE_NOISY,
}
```

改造 `AlarmGenerator.generate_batch` 签名：

```python
def generate_batch(
    self,
    equipment_ids: List[str],
    alarm_count_or_profile: Union[int, AlarmProfile],
    start: datetime,
    end: datetime,
) -> List[AlarmEvent]:
    if isinstance(alarm_count_or_profile, AlarmProfile):
        profile = alarm_count_or_profile
        total = self._rand.randint(*profile.total_alarms)
    else:
        profile = PROFILE_NOISY._replace(total_alarms=(alarm_count_or_profile, alarm_count_or_profile))
        total = alarm_count_or_profile

    if total <= 0 or not equipment_ids:
        return []

    n_eq = len(equipment_ids)
    hot_count = min(profile.hot_equipment_count or n_eq, n_eq)

    if hot_count >= n_eq or hot_count <= 0:
        hot_equipment = list(equipment_ids)
        others = []
    else:
        hot_equipment = self._rand.sample(equipment_ids, hot_count)
        others = [eid for eid in equipment_ids if eid not in hot_equipment]

    hot_target = int(round(total * profile.hot_equipment_alarm_ratio))
    hot_target = max(0, min(hot_target, total))
    remaining = total - hot_target

    def _split(total_count: int, buckets: int) -> List[int]:
        if buckets <= 0:
            return []
        if total_count == 0:
            return [0] * buckets
        # 随机切分：生成 buckets-1 个切点
        cuts = sorted(self._rand.sample(range(1, total_count), min(buckets - 1, total_count - 1)))
        sizes = []
        prev = 0
        for c in cuts:
            sizes.append(c - prev)
            prev = c
        sizes.append(total_count - prev)
        while len(sizes) < buckets:
            sizes.append(0)
        return sizes

    eq_counts: Dict[str, int] = {}
    if hot_equipment:
        for eid, cnt in zip(hot_equipment, _split(hot_target, len(hot_equipment))):
            eq_counts[eid] = cnt
    if others:
        for eid, cnt in zip(others, _split(remaining, len(others))):
            eq_counts[eid] = eq_counts.get(eid, 0) + cnt

    # 用 weights 随机选择报警级别
    levels = list(range(1, len(profile.alarm_levels_weights) + 1))
    alarms: List[AlarmEvent] = []
    for eid, cnt in eq_counts.items():
        for _ in range(cnt):
            level = self._rand.choices(levels, weights=profile.alarm_levels_weights)[0]
            alarms.append(self._generate_one(eid, level, start, end))
    return alarms
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_mock_gen_alarms.py -v`

Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add mock_gen/alarms.py tests/test_mock_gen_alarms.py
git commit -m "feat(mock): add AlarmProfile and device-concentrated alarm distribution"
```

---

## Task 2: mock_gen/generator.py 新增 --alarm-profile 参数

**Files:**
- Modify: `mock_gen/generator.py`
- Test: `tests/test_mock_gen_generator_args.py`（新建，仅测参数解析）

**Interfaces:**
- Consumes: `AlarmProfile`, `PROFILE_BY_NAME` from `mock_gen.alarms`
- Produces: CLI argument `--alarm-profile {demo,normal,noisy}`

- [ ] **Step 1: 编写失败测试**

```python
# tests/test_mock_gen_generator_args.py
import sys
from unittest import mock
import pytest


def test_generator_accepts_alarm_profile():
    with mock.patch.object(sys, "argv", ["generator", "--alarm-profile", "demo", "--no-write"]):
        from mock_gen import generator
        args = generator.parse_args()
        assert args.alarm_profile == "demo"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_mock_gen_generator_args.py -v`

Expected: FAIL with `unrecognized arguments: --alarm-profile`

- [ ] **Step 3: 添加 CLI 参数并传递 profile**

在 `mock_gen/generator.py` 的 `main()` 中新增参数：

```python
parser.add_argument(
    "--alarm-profile",
    choices=["demo", "normal", "noisy"],
    default="demo",
    help="报警分布模式（默认 demo）",
)
```

在 `run_generation` 调用处，将 `alarm_count=args.alarms` 改为 profile：

```python
from mock_gen.alarms import PROFILE_BY_NAME

profile = PROFILE_BY_NAME[args.alarm_profile]
```

并调整 `run_generation` 签名：

```python
def run_generation(
    hours: int = 24,
    alarm_count: int = 50,
    alarm_profile: Optional[AlarmProfile] = None,
    ...
) -> Dict[str, Any]:
```

在 `run_generation` 内部：

```python
if alarm_profile is None:
    alarm_profile = PROFILE_NOISY._replace(total_alarms=(alarm_count, alarm_count))
```

调用 `alarm_gen.generate_batch(equipment_ids, alarm_profile, start, end)`。

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_mock_gen_generator_args.py -v`

Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add mock_gen/generator.py tests/test_mock_gen_generator_args.py
git commit -m "feat(mock): add --alarm-profile CLI argument"
```

---

## Task 3: 更新启动脚本使用 demo profile

**Files:**
- Modify: `scripts/start-all.ps1:241`
- Modify: `scripts/start-all.sh:163`

**Interfaces:**
- Consumes: `mock_gen.generator --alarm-profile demo`
- Produces: 无

- [ ] **Step 1: 修改 PowerShell 启动脚本**

```powershell
# scripts/start-all.ps1 第 241 行
& $python -m mock_gen.generator --hours 24 --alarm-profile demo --workorders 20 --maintenance 30 --scenarios 0 --quality-rate 0.01
```

- [ ] **Step 2: 修改 Bash 启动脚本**

```bash
# scripts/start-all.sh 第 163 行
$PYTHON -m mock_gen.generator --hours 24 --alarm-profile demo --workorders 20 --maintenance 30 --scenarios 0 --quality-rate 0.01
```

- [ ] **Step 3: 运行语法/参数校验**

Run:
```powershell
python -m mock_gen.generator --help
```

Expected: 输出包含 `--alarm-profile {demo,normal,noisy}`

- [ ] **Step 4: 提交**

```bash
git add scripts/start-all.ps1 scripts/start-all.sh
git commit -m "chore(start): use --alarm-profile demo in startup scripts"
```

---

## Task 4: 新增 reset-mock-alarms.ps1 一键重置脚本

**Files:**
- Create: `scripts/reset-mock-alarms.ps1`

**Interfaces:**
- Consumes: 环境变量 `TIMESCALEDB_HOST/PORT/DB/USER/PASSWORD`
- Produces: 清空的 `scada_alarms` 表 + 新生成的 demo profile 报警 + 分布打印

- [ ] **Step 1: 编写重置脚本**

```powershell
# scripts/reset-mock-alarms.ps1
<#
.SYNOPSIS
    清空 scada_alarms 表并重新生成 demo profile 报警数据。
.DESCRIPTION
    用于在调整 mock 报警分布后，一键重置数据库并立即查看效果。
#>
param(
    [string]$Profile = "demo",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$dbHost = $env:TIMESCALEDB_HOST
$dbPort = if ($env:TIMESCALEDB_PORT) { [int]$env:TIMESCALEDB_PORT } else { 5432 }
$dbName = $env:TIMESCALEDB_DB
$dbUser = $env:TIMESCALEDB_USER
$dbPass = $env:TIMESCALEDB_PASSWORD

if (-not $dbHost) { $dbHost = "localhost" }
if (-not $dbName) { $dbName = "manufacturing" }
if (-not $dbUser) { $dbUser = "manufacturing" }
if (-not $dbPass) {
    Write-Error "TIMESCALEDB_PASSWORD 环境变量未设置"
    exit 1
}

$python = if (Get-Command python -ErrorAction SilentlyContinue) { "python" } else { "python3" }

if ($DryRun) {
    Write-Host "[DryRun] 将清空 scada_alarms 并重新生成 --alarm-profile $Profile"
    exit 0
}

Write-Host "正在清空 scada_alarms 表..."
$truncateSql = "TRUNCATE TABLE scada_alarms RESTART IDENTITY;"

# 使用 python 执行清表，避免依赖 psql CLI
$truncateScript = @"
import psycopg2
conn = psycopg2.connect(
    host='$dbHost', port=$dbPort, dbname='$dbName', user='$dbUser', password='$dbPass'
)
cur = conn.cursor()
cur.execute("""$truncateSql""")
conn.commit()
cur.close()
conn.close()
print('scada_alarms truncated')
"@

& $python -c $truncateScript

Write-Host "正在重新生成 mock 报警数据（profile=$Profile）..."
& $python -m mock_gen.generator --hours 24 --alarm-profile $Profile --workorders 20 --maintenance 30 --scenarios 0 --quality-rate 0.01

Write-Host ""
Write-Host "当前报警分布："
$distributionScript = @"
import psycopg2
conn = psycopg2.connect(
    host='$dbHost', port=$dbPort, dbname='$dbName', user='$dbUser', password='$dbPass'
)
cur = conn.cursor()
cur.execute("""
    SELECT equipment_id, COUNT(*) AS cnt
    FROM scada_alarms
    WHERE time >= NOW() - INTERVAL '24 hours'
    GROUP BY equipment_id
    ORDER BY cnt DESC;
""")
for row in cur.fetchall():
    print(f'  {row[0]}: {row[1]}')
cur.execute("""SELECT COUNT(*) FROM scada_alarms WHERE time >= NOW() - INTERVAL '24 hours';""")
print(f'  24h 总计: {cur.fetchone()[0]}')
cur.close()
conn.close()
"@

& $python -c $distributionScript
```

- [ ] **Step 2: 验证脚本可加载**

Run:
```powershell
Get-Help scripts/reset-mock-alarms.ps1 -Full
```

Expected: 显示 SYNOPSIS/DESCRIPTION

- [ ] **Step 3: 提交**

```bash
git add scripts/reset-mock-alarms.ps1
git commit -m "feat(scripts): add reset-mock-alarms.ps1 for one-click alarm reset"
```

---

## Task 5: 端到端验证

**Files:**
- 无代码改动
- 验证对象：`scada_alarms` 表、设备概览页面

**Interfaces:**
- Consumes: 前面任务完成的脚本和 generator
- Produces: 验证结果

- [ ] **Step 1: 运行重置脚本**

Run:
```powershell
.\scripts\reset-mock-alarms.ps1
```

Expected:
- 显示 `scada_alarms truncated`
- 显示生成完成
- 显示 24h 总计在 30-80 之间
- 显示 1-2 台设备报警较多，其余较少或为 0

- [ ] **Step 2: 打开前端页面验证**

访问 http://localhost:5173/equipment

Expected:
- 24h 报警卡片数字在 30-80 之间
- 风险排行中 1-2 台设备报警密集
- 2-3 台设备健康分接近 100、0 报警

- [ ] **Step 3: 提交验证备注（可选）**

如果验证通过，无需额外提交；如有调整则回到 Task 1/2 修复。

---

## Self-Review

- [x] Spec coverage: demo profile、normal/noisy、CLI 参数、启动脚本、重置脚本均已覆盖。
- [x] Placeholder scan: 无 TBD/TODO。
- [x] Type consistency: `AlarmProfile` 在 Task 1 定义，Task 2 通过 `PROFILE_BY_NAME` 使用，Task 3/4 通过 CLI 字符串使用，一致。

---

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-07-05-alarm-mock-profile.md`. Two execution options:

1. **Subagent-Driven (recommended)** - I dispatch a fresh subagent per task, review between tasks, fast iteration
2. **Inline Execution** - Execute tasks in this session using executing-plans, batch execution with checkpoints

Which approach?
