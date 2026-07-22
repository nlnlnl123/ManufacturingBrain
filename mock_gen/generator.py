"""Mock 数据生成器主入口

提供一键生成并写入数据库的脚本入口：
- python -m mock_gen.generator --hours 24 --alarms 50 --workorders 20

CLI 参数：
- --hours: 生成最近 N 小时的传感器数据
- --alarms: 生成 N 条报警
- --workorders: 生成 N 条工单
- --maintenance: 生成 N 条维修记录
- --equipment: 限定设备ID列表（逗号分隔），默认使用内置设备列表
- --no-write: 仅生成 JSON 不写入数据库（默认尝试写库，失败自动降级）
- --scenarios: 关联场景数量
- --quality-rate: 质检不合格率
- --seed: 随机种子（保证可复现）
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import psycopg2
import psycopg2.extras

from adapters.energy_adapter import EnergyConsumption
from adapters.quality_adapter import QualityRecord
from adapters.scada_adapter import AlarmEvent, SensorReading

from mock_gen._utils import dump_json_array, dump_jsonl, project_root, reset_counters
from mock_gen.alarms import AlarmGenerator, AlarmProfile, PROFILE_BY_NAME
from mock_gen.energy import EnergyConsumptionGenerator
from mock_gen.quality import QualityRecordGenerator
from mock_gen.scenarios import SCENARIOS, ScenarioGenerator
from mock_gen.sensors import SensorDataGenerator, _build_sensor_id
from mock_gen.workorders import (
    MaintenanceRecordGenerator,
    ProductionRecordGenerator,
    WorkOrderGenerator,
)

logger = logging.getLogger(__name__)

DB_CONFIG = {
    "host": os.getenv("TIMESCALEDB_HOST", "localhost"),
    "port": int(os.getenv("TIMESCALEDB_PORT", "5432")),
    "database": os.getenv("TIMESCALEDB_DB", "manufacturing"),
    "user": os.getenv("TIMESCALEDB_USER", "manufacturing"),
    "password": os.getenv("TIMESCALEDB_PASSWORD", ""),
}


def _check_db_config() -> bool:
    """检查 DB 连接配置是否完整"""
    if not DB_CONFIG["password"]:
        logger.warning("TIMESCALEDB_PASSWORD not set, DB write disabled")
        return False
    return True

# 默认输出目录：项目根 / assets / data（可由 MOCK_OUTPUT_DIR 覆盖）
DEFAULT_OUTPUT_DIR: str = os.getenv(
    "MOCK_OUTPUT_DIR", str(project_root() / "assets" / "data")
)

DEFAULT_EQUIPMENT_LIST: List[Tuple[str, List[str]]] = [
    ("A-01-001", ["temperature", "pressure", "flow_rate"]),
    ("A-02-001", ["temperature", "pressure", "clamping_force"]),
    ("A-03-001", ["temperature", "flow_rate"]),
    ("A-04-001", ["vibration", "current"]),
    ("B-01-001", ["pressure", "current"]),
    ("B-02-001", ["temperature", "vibration", "spindle_load"]),
    ("B-03-001", ["temperature", "vibration", "spindle_load"]),
    ("B-04-001", ["current", "voltage"]),
    ("C-01-001", ["current", "pressure"]),
    ("C-02-001", ["current", "voltage", "pressure"]),
    ("C-03-001", ["current", "voltage"]),
    ("C-04-001", ["vibration", "current"]),
]

PRODUCTION_LINES = {
    "LINE-A": {"name": "注塑产线", "process": ["上料", "注塑", "冷却", "取件"]},
    "LINE-B": {"name": "机加产线", "process": ["装夹", "车削", "铣削", "质检"]},
    "LINE-C": {"name": "装配产线", "process": ["预装", "总装", "测试", "包装"]},
}

EQUIPMENT_META = {
    "A-01-001": {"line": "LINE-A", "process": "上料", "name": "上料机"},
    "A-02-001": {"line": "LINE-A", "process": "注塑", "name": "注塑机"},
    "A-03-001": {"line": "LINE-A", "process": "冷却", "name": "冷却站"},
    "A-04-001": {"line": "LINE-A", "process": "取件", "name": "取件机械臂"},
    "B-01-001": {"line": "LINE-B", "process": "装夹", "name": "装夹台"},
    "B-02-001": {"line": "LINE-B", "process": "车削", "name": "数控车床"},
    "B-03-001": {"line": "LINE-B", "process": "铣削", "name": "加工中心"},
    "B-04-001": {"line": "LINE-B", "process": "质检", "name": "质检台"},
    "C-01-001": {"line": "LINE-C", "process": "预装", "name": "预装工位"},
    "C-02-001": {"line": "LINE-C", "process": "总装", "name": "总装工位"},
    "C-03-001": {"line": "LINE-C", "process": "测试", "name": "测试台"},
    "C-04-001": {"line": "LINE-C", "process": "包装", "name": "包装机"},
}


# ---------------------------------------------------------------------------
# 设备读取
# ---------------------------------------------------------------------------

def get_equipment_ids(conn) -> List[Tuple[str, List[str]]]:
    """从数据库读取设备ID列表"""
    with conn.cursor() as cur:
        cur.execute("SELECT equipment_id, sensors FROM equipment_master")
        rows = cur.fetchall()
    result = []
    for r in rows:
        eid = r[0]
        sensors = r[1]
        if isinstance(sensors, str):
            sensors = json.loads(sensors)
        result.append((eid, sensors or []))
    return result


def try_connect_db(timeout: int = 3):
    """探测 DB 是否可用，失败返回 None"""
    if not _check_db_config():
        return None
    try:
        conn = psycopg2.connect(**DB_CONFIG, connect_timeout=timeout)
        return conn
    except Exception as e:
        logger.warning("DB unavailable (%s), falling back to JSON-only mode", e)
        return None


# ---------------------------------------------------------------------------
# 写库（单连接 + 单事务）
# ---------------------------------------------------------------------------

_INSERT_SENSOR = """
INSERT INTO scada_sensor_data
    (time, equipment_id, sensor_type, sensor_id, value, unit, quality_code)
VALUES %s
ON CONFLICT (time, equipment_id, sensor_id) DO NOTHING
"""

_INSERT_ALARM = """
INSERT INTO scada_alarms
    (time, equipment_id, alarm_code, alarm_level, description, status, correlation_id)
VALUES %s
ON CONFLICT DO NOTHING
"""

_INSERT_WORKORDER = """
INSERT INTO mes_workorders (
    workorder_id, equipment_id, product_code,
    planned_start_time, planned_end_time,
    actual_start_time, actual_end_time,
    status, priority, assigned_to, description, correlation_id
) VALUES %s
ON CONFLICT (workorder_id) DO NOTHING
"""

_INSERT_PRODUCTION = """
INSERT INTO mes_production_records
    (workorder_id, equipment_id, shift_id,
     planned_quantity, actual_quantity, defect_quantity,
     oee_percent, record_time)
VALUES %s
"""

_INSERT_MAINTENANCE = """
INSERT INTO maintenance_records
    (record_id, equipment_id, maintenance_type, fault_pattern_id,
     alarm_codes, description, root_cause, solution,
     started_at, completed_at, technician_id, parts_used, status, correlation_id)
VALUES %s
ON CONFLICT (record_id) DO NOTHING
"""

_INSERT_QUALITY = """
INSERT INTO quality_records
    (record_id, workorder_id, equipment_id, inspection_type,
     result, defect_type, inspector_id, record_time)
VALUES %s
ON CONFLICT (record_id, record_time) DO NOTHING
"""

_INSERT_ENERGY = """
INSERT INTO energy_consumption
    (record_id, equipment_id, record_time, power_kwh,
     compressed_air_m3, cooling_water_l, status)
VALUES %s
ON CONFLICT (record_id, record_time) DO NOTHING
"""


def _bulk_insert(conn, sql: str, rows: List[Tuple], page_size: int = 500) -> int:
    """通用批量 insert 辅助"""
    if not rows:
        return 0
    with conn.cursor() as cur:
        psycopg2.extras.execute_values(cur, sql, rows, page_size=page_size)
    return len(rows)


def write_all_to_db(
    conn,
    *,
    sensors: List[SensorReading],
    alarms: List[AlarmEvent],
    workorders,
    production,
    maintenance,
    quality: List[QualityRecord],
    energy: List[EnergyConsumption],
) -> Dict[str, int]:
    """单连接 + 单事务写入所有表；任一异常回滚"""
    counts: Dict[str, int] = {}
    try:
        counts["sensors"] = _bulk_insert(conn, _INSERT_SENSOR, [
            (r.timestamp, r.equipment_id, r.sensor_type, r.sensor_id,
             r.value, r.unit, r.quality_code) for r in sensors
        ])
        counts["alarms"] = _bulk_insert(conn, _INSERT_ALARM, [
            (a.timestamp, a.equipment_id, a.alarm_code, a.alarm_level,
             a.description, a.status, a.correlation_id) for a in alarms
        ])
        counts["workorders"] = _bulk_insert(conn, _INSERT_WORKORDER, [
            (wo.workorder_id, wo.equipment_id, wo.product_code,
             wo.planned_start_time, wo.planned_end_time,
             wo.actual_start_time, wo.actual_end_time,
             wo.status, wo.priority, wo.assigned_to, wo.description, wo.correlation_id) for wo in workorders
        ])
        counts["production"] = _bulk_insert(conn, _INSERT_PRODUCTION, [
            (r.workorder_id, r.equipment_id, r.shift_id,
             r.planned_quantity, r.actual_quantity, r.defect_quantity,
             r.oee_percent, r.record_time) for r in production
        ])
        counts["maintenance"] = _bulk_insert(conn, _INSERT_MAINTENANCE, [
            (r.record_id, r.equipment_id, r.maintenance_type, r.fault_pattern_id,
             psycopg2.extras.Json(r.alarm_codes or []),
             r.description, r.root_cause, r.solution,
             r.started_at, r.completed_at, r.technician_id,
             psycopg2.extras.Json(r.parts_used or []),
             r.status, r.correlation_id) for r in maintenance
        ])
        counts["quality"] = _bulk_insert(conn, _INSERT_QUALITY, [
            (q.record_id, q.workorder_id, q.equipment_id, q.inspection_type,
             q.result, q.defect_type, q.inspector_id, q.record_time) for q in quality
        ])
        counts["energy"] = _bulk_insert(conn, _INSERT_ENERGY, [
            (e.record_id, e.equipment_id, e.record_time, e.power_kwh,
             e.compressed_air_m3, e.cooling_water_l, e.status) for e in energy
        ])
        conn.commit()
        return counts
    except Exception:
        conn.rollback()
        raise


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def run_generation(
    hours: int = 24,
    alarm_count: int = 10,
    alarm_profile: Optional[AlarmProfile] = None,
    workorder_count: int = 5,
    maintenance_count: int = 5,
    production_per_wo: int = 1,
    equipment_filter: Optional[List[str]] = None,
    sample_interval_seconds: int = 60,
    write_db: bool = True,
    verbose: bool = True,
    output_dir: Optional[str] = None,
    scenario_count: int = 1,
    quality_defect_rate: float = 0.1,
    seed: Optional[int] = None,
) -> Dict[str, int]:
    """执行一轮 Mock 数据生成

    默认尝试写入数据库，DB 不可用时自动降级为仅 JSON 输出。
    alarm_profile 优先级高于 alarm_count；当 alarm_profile 为 None 时，使用 alarm_count 并均分。
    """
    # 0. 参数校验
    if hours <= 0:
        raise ValueError(f"hours must be positive, got {hours}")
    if scenario_count < 0:
        raise ValueError(f"scenario_count must be >= 0, got {scenario_count}")

    if seed is not None:
        random.seed(seed)
        reset_counters()
        if verbose:
            logger.info("Random seed set to %d", seed)

    result: Dict[str, int] = {
        "sensors": 0, "alarms": 0, "workorders": 0,
        "production": 0, "maintenance": 0, "quality": 0, "energy": 0,
    }

    # 1. 设备清单：DB > 内置
    db_available = False
    eq_list: List[Tuple[str, List[str]]] = list(DEFAULT_EQUIPMENT_LIST)
    if write_db:
        conn = try_connect_db()
        if conn is not None:
            try:
                db_eq = get_equipment_ids(conn)
                if db_eq:
                    eq_list = db_eq
                db_available = True
            finally:
                conn.close()

    if equipment_filter:
        eq_list = [(e, s) for e, s in eq_list if e in equipment_filter]
    if not eq_list:
        logger.warning("No equipment found, aborting")
        return result

    equipment_ids = [e for e, _ in eq_list]
    sensors_map = {e: s for e, s in eq_list}

    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=hours)

    # 1.5 规划设备健康/故障分布，使传感器数据与报警分布一致
    alarm_gen = AlarmGenerator()
    alarm_input = alarm_profile if alarm_profile is not None else alarm_count
    hot_equipment, healthy_equipment, dominant_by_eq = alarm_gen.plan_distribution(
        equipment_ids, alarm_input, sensors_by_eq=sensors_map
    )
    hot_set = set(hot_equipment)
    healthy_set = set(healthy_equipment)
    if verbose:
        logger.info("Hot equipment: %s", hot_equipment)
        logger.info("Healthy equipment: %s", healthy_equipment)
        logger.info("Dominant sensors: %s", dominant_by_eq)

    # 2. 场景生成（按 sensor_type 过滤设备 → 真正的因果链）
    scenario_gen = ScenarioGenerator()
    scenarios = []
    fault_windows: set = set()  # {(equipment_id, start, end)}
    scenario_types = list(SCENARIOS.keys())
    for i in range(scenario_count):
        stype = scenario_types[i % len(scenario_types)]
        target_sensor = SCENARIOS[stype]["sensor_type"]
        eq = ScenarioGenerator.pick_equipment(equipment_ids, sensors_map, target_sensor)
        if eq is None:
            logger.warning("No equipment with sensor %s, skip scenario %s", target_sensor, stype)
            continue
        scenario = scenario_gen.generate_scenario(
            equipment_id=eq,
            scenario_type=stype,
            start_time=start,
            end_time=end,
            sample_interval_seconds=sample_interval_seconds,
        )
        scenarios.append(scenario)
        # 故障窗口：报警时间 ± 30 分钟
        fs = scenario.alarm.timestamp - timedelta(minutes=30)
        fe = scenario.alarm.timestamp + timedelta(minutes=30)
        fault_windows.add((eq, fs, fe))
    if verbose:
        logger.info("Generated %d scenarios", len(scenarios))

    # 3. 传感器数据（正常 + 场景异常段），用 injected_range 精确跳过异常区间
    # 健康设备无随机异常；热点设备有随机异常且主导传感器会被注入异常模式
    all_readings: List[SensorReading] = []
    skip_map: Dict[Tuple[str, str], List[Tuple[datetime, datetime]]] = defaultdict(list)
    for sc in scenarios:
        # 用 injected_range（而非逐点遍历）标记需要跳过的异常区间
        eq = sc.readings[0].equipment_id if sc.readings else sc.alarm.equipment_id
        sid = sc.readings[0].sensor_id if sc.readings else f"SENSOR-{eq}-UNK"
        skip_map[(eq, sid)].append(sc.injected_range)

    def _anomaly_rate_for(eid: str, stype: str) -> float:
        if eid in healthy_set:
            return 0.0
        if eid in hot_set:
            # 只有主导传感器会出现随机异常，其他传感器保持正常
            return 0.03 if stype == dominant_by_eq.get(eid) else 0.0
        return 0.005

    for eid, sensor_types in eq_list:
        for stype in sensor_types:
            rate = _anomaly_rate_for(eid, stype)
            sensor_gen = SensorDataGenerator(anomaly_rate=rate)
            sid = _build_sensor_id(eid, stype)
            skip_ranges = skip_map.get((eid, sid), [])
            readings = sensor_gen.generate_timeseries(
                eid, stype, start, end, sample_interval_seconds,
                skip_ranges=skip_ranges,
            )
            # 对热点设备的主导传感器注入持续异常模式，使趋势图明显看出故障
            if eid in hot_set and stype == dominant_by_eq.get(eid) and len(readings) >= 60:
                start_idx = random.randint(len(readings) // 4, len(readings) // 2)
                duration = min(random.randint(30, 90), len(readings) - start_idx)
                pattern = random.choice(["gradual_rise", "sudden_spike", "gradual_drop"])
                readings = sensor_gen.inject_pattern(readings, pattern, start_idx, duration, severity=1.0)
            all_readings.extend(readings)
    # 只追加场景的异常段 readings（全时段正常段已由正常生成器产出）
    for sc in scenarios:
        all_readings.extend(sc.readings)
    if verbose:
        logger.info("Generated %d sensor readings (normal + scenarios)", len(all_readings))

    # 4. 报警（正常 + 场景）
    normal_alarms = alarm_gen.generate_batch(
        equipment_ids, alarm_input, start, end, sensors_by_eq=sensors_map
    )
    scenario_alarms = [sc.alarm for sc in scenarios]
    all_alarms = normal_alarms + scenario_alarms
    if verbose:
        logger.info("Generated %d alarms (%d normal + %d scenario)",
                    len(all_alarms), len(normal_alarms), len(scenario_alarms))

    # 5. 工单（正常 + 场景）
    wo_gen = WorkOrderGenerator()
    normal_workorders = wo_gen.generate_batch(equipment_ids, workorder_count, start)
    scenario_workorders = [sc.workorder for sc in scenarios]
    all_workorders = normal_workorders + scenario_workorders
    if verbose:
        logger.info("Generated %d workorders (%d normal + %d scenario)",
                    len(all_workorders), len(normal_workorders), len(scenario_workorders))

    # 6. 生产记录（用新 generate_batch，时间跟随工单）
    pr_gen = ProductionRecordGenerator()
    prod_records = pr_gen.generate_batch(all_workorders, production_per_wo)
    if verbose:
        logger.info("Generated %d production records", len(prod_records))

    # 7. 维修记录（正常 + 场景，用新 generate_batch）
    mr_gen = MaintenanceRecordGenerator()
    normal_maint = mr_gen.generate_batch(equipment_ids, maintenance_count)
    scenario_maint = [sc.maintenance for sc in scenarios]
    all_maint = normal_maint + scenario_maint
    if verbose:
        logger.info("Generated %d maintenance records (%d normal + %d scenario)",
                    len(all_maint), len(normal_maint), len(scenario_maint))

    # 8. 质量检测（时间跟随工单完成）
    quality_gen = QualityRecordGenerator(defect_rate=quality_defect_rate)
    quality_records = quality_gen.generate_batch(all_workorders)
    if verbose:
        logger.info("Generated %d quality records", len(quality_records))

    # 9. 能耗（状态机联动工单窗口 + 故障窗口）
    energy_gen = EnergyConsumptionGenerator()
    workorders_by_equipment: Dict[str, list] = defaultdict(list)
    for wo in all_workorders:
        workorders_by_equipment[wo.equipment_id].append(wo)
    energy_records: List[EnergyConsumption] = []
    for eid in equipment_ids:
        records = energy_gen.generate_timeseries(
            eid, start, end, interval_seconds=300,
            workorders=workorders_by_equipment.get(eid, []),
            fault_windows=fault_windows,
        )
        energy_records.extend(records)
    if verbose:
        logger.info("Generated %d energy consumption records", len(energy_records))

    # 10. JSON 输出（流式 + 紧凑）
    json_output_dir = output_dir or DEFAULT_OUTPUT_DIR
    Path(json_output_dir).mkdir(parents=True, exist_ok=True)
    result["sensors"] = _write_records(json_output_dir, "sensor_data.json", all_readings, verbose, jsonl=True)
    result["alarms"] = _write_records(json_output_dir, "alarms.json", all_alarms, verbose, jsonl=True)
    result["workorders"] = _write_records(json_output_dir, "workorders.json", all_workorders, verbose, jsonl=True)
    result["production"] = _write_records(json_output_dir, "production_records.json", prod_records, verbose, jsonl=True)
    result["maintenance"] = _write_records(json_output_dir, "maintenance_records.json", all_maint, verbose, jsonl=True)
    result["quality"] = _write_records(json_output_dir, "quality_records.json", quality_records, verbose, jsonl=True)
    result["energy"] = _write_records(json_output_dir, "energy_consumption.json", energy_records, verbose, jsonl=True)

    # 11. 写库（单连接单事务）
    if write_db and db_available:
        conn = try_connect_db(timeout=10)
        if conn is not None:
            try:
                counts = write_all_to_db(
                    conn,
                    sensors=all_readings,
                    alarms=all_alarms,
                    workorders=all_workorders,
                    production=prod_records,
                    maintenance=all_maint,
                    quality=quality_records,
                    energy=energy_records,
                )
                result.update(counts)
                if verbose:
                    for k, v in counts.items():
                        logger.info("  → wrote %d to %s", v, k)
            except Exception as e:
                logger.error("DB write failed: %s", e)
            finally:
                conn.close()
    elif write_db and not db_available:
        logger.info("Data generated successfully (JSON only, DB not available)")

    return result


def _write_records(
    output_dir: str, filename: str, records: List[Any],
    verbose: bool, jsonl: bool = True,
) -> int:
    """将记录列表写入 JSON 文件（默认 JSONL 流式）"""
    filepath = Path(output_dir) / filename
    if jsonl:
        n = dump_jsonl(records, filepath)
    else:
        n = dump_json_array(records, filepath)
    if verbose:
        logger.info("  → wrote %d records to %s", n, filepath)
    return n


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _validate_positive(value: str, name: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{name} must be an integer")
    if n < 0:
        raise argparse.ArgumentTypeError(f"{name} must be >= 0")
    return n


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Hermes Mock 数据生成器")
    parser.add_argument("--hours", type=lambda v: _validate_positive(v, "hours"), default=24,
                        help="传感器回溯小时数")
    parser.add_argument("--alarms", type=lambda v: _validate_positive(v, "alarms"), default=50,
                        help="报警条数（与 --alarm-profile 互斥，profile 优先级高）")
    parser.add_argument("--alarm-profile", choices=list(PROFILE_BY_NAME.keys()), default="demo",
                        help="报警分布模式（默认 demo）")
    parser.add_argument("--workorders", type=lambda v: _validate_positive(v, "workorders"), default=20,
                        help="工单条数")
    parser.add_argument("--maintenance", type=lambda v: _validate_positive(v, "maintenance"), default=30,
                        help="维修记录条数")
    parser.add_argument("--production-per-wo", type=lambda v: _validate_positive(v, "production-per-wo"),
                        default=1, help="每工单对应的生产记录数")
    parser.add_argument("--equipment", type=str, default=None,
                        help="限定设备ID（逗号分隔）")
    parser.add_argument("--interval", type=lambda v: _validate_positive(v, "interval"), default=60,
                        help="传感器采样间隔(秒)")
    parser.add_argument("--output", type=str, default=None,
                        help=f"JSON 输出目录（默认: {DEFAULT_OUTPUT_DIR}）")
    parser.add_argument("--no-write", action="store_true", help="仅生成 JSON 不写入数据库")
    parser.add_argument("--scenarios", type=lambda v: _validate_positive(v, "scenarios"), default=3,
                        help="生成的关联场景数量")
    parser.add_argument("--quality-rate", type=float, default=0.1, help="质检不合格率")
    parser.add_argument("--seed", type=int, default=None, help="随机种子（可复现）")
    parser.add_argument("--log-level", default="INFO")
    return parser.parse_args(argv)


def main():
    args = parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    eq_filter = args.equipment.split(",") if args.equipment else None
    result = run_generation(
        hours=args.hours,
        alarm_count=args.alarms,
        alarm_profile=PROFILE_BY_NAME[args.alarm_profile],
        workorder_count=args.workorders,
        maintenance_count=args.maintenance,
        production_per_wo=args.production_per_wo,
        equipment_filter=eq_filter,
        sample_interval_seconds=args.interval,
        write_db=not args.no_write,
        output_dir=args.output,
        scenario_count=args.scenarios,
        quality_defect_rate=args.quality_rate,
        seed=args.seed,
    )

    print("\n=== Mock 数据生成完成 ===")
    for k, v in result.items():
        print(f"  {k:12s}: {v}")
    print()


if __name__ == "__main__":
    main()
