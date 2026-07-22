"""Data Producer — 持续数据生产服务

支持两种运行模式：
1. 单次模式（默认）：同原有 run_generation，生成一批数据后退出
2. daemon 模式：持续运行，每隔 interval 秒增量写入新数据到数据库

用法：
  # 单次生成 24 小时数据
  python -m mock_gen.producer --hours 24

  # daemon 模式，每 60 秒增量写入
  python -m mock_gen.producer --daemon --interval 60

  # 仅生成最近 N 秒的增量数据（不回溯历史）
  python -m mock_gen.producer --delta 300
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from mock_gen._utils import reset_counters
from mock_gen.generator import (
    DB_CONFIG,
    DEFAULT_EQUIPMENT_LIST,
    _write_records,
    try_connect_db,
    write_all_to_db,
)
from mock_gen.sensors import SensorDataGenerator, _build_sensor_id
from mock_gen.alarms import AlarmGenerator
from mock_gen.workorders import WorkOrderGenerator, ProductionRecordGenerator, MaintenanceRecordGenerator
from mock_gen.quality import QualityRecordGenerator
from mock_gen.energy import EnergyConsumptionGenerator
from mock_gen.scenarios import SCENARIOS, ScenarioGenerator

import psycopg2
import psycopg2.extras

logger = logging.getLogger(__name__)


# 用于 daemon 模式去重的水位线表（取时间戳最大的超表）
_WATERMARK_TABLES = [
    "scada_sensor_data",
    "scada_alarms",
    "energy_consumption",
]


def _get_latest_table_time(conn) -> Optional[datetime]:
    """查询各超表最新时间戳，返回最大值；无数据返回 None"""
    latest: Optional[datetime] = None
    with conn.cursor() as cur:
        for table in _WATERMARK_TABLES:
            try:
                cur.execute(f"SELECT MAX(time) FROM {table}")
                row = cur.fetchone()
                ts = row[0] if row else None
                if ts is not None and (latest is None or ts > latest):
                    latest = ts
            except Exception as e:
                logger.debug("Could not read watermark from %s: %s", table, e)
    return latest


def run_incremental(
    delta_seconds: int = 300,
    equipment_filter: Optional[list] = None,
    scenario_probability: float = 0.1,
    alarm_rate: float = 0.01,
    quality_defect_rate: float = 0.05,
    seed: Optional[int] = None,
    resume_from_db: bool = True,
) -> dict:
    """增量写入最近 delta_seconds 秒的新数据

    只生成当前时间窗口内的新数据，写入数据库，不重复生成历史数据。
    当 resume_from_db=True 时，会查询 DB 最新时间戳作为实际起始点，避免 daemon 模式重复插入。
    """
    if seed is not None:
        import random
        random.seed(seed)
        reset_counters()

    now = datetime.now(timezone.utc)
    requested_start = now - timedelta(seconds=delta_seconds)

    # 获取设备列表，同时探测 DB 并读取水位线
    eq_list = list(DEFAULT_EQUIPMENT_LIST)
    db_latest: Optional[datetime] = None
    conn = try_connect_db(timeout=5)
    if conn is not None:
        try:
            from mock_gen.generator import get_equipment_ids
            db_eq = get_equipment_ids(conn)
            if db_eq:
                eq_list = db_eq
            if resume_from_db:
                db_latest = _get_latest_table_time(conn)
        finally:
            conn.close()

    start = max(requested_start, db_latest) if (resume_from_db and db_latest) else requested_start
    end = now
    if start >= end:
        logger.info("No new time window to produce (latest=%s, now=%s)", db_latest, now)
        return {"readings": 0, "alarms": 0, "energy": 0, "scenarios": 0}

    if equipment_filter:
        eq_list = [(e, s) for e, s in eq_list if e in equipment_filter]

    equipment_ids = [e for e, _ in eq_list]
    sensors_map = {e: s for e, s in eq_list}

    # 1. 随机场景
    import random
    scenarios = []
    fault_windows: set = set()
    if random.random() < scenario_probability:
        scenario_types = list(SCENARIOS.keys())
        stype = random.choice(scenario_types)
        target_sensor = SCENARIOS[stype]["sensor_type"]
        eq = ScenarioGenerator.pick_equipment(equipment_ids, sensors_map, target_sensor)
        if eq:
            gen = ScenarioGenerator()
            sc = gen.generate_scenario(eq, stype, start, end, 60)
            scenarios.append(sc)
            fs = sc.alarm.timestamp - timedelta(minutes=30)
            fe = sc.alarm.timestamp + timedelta(minutes=30)
            fault_windows.add((eq, fs, fe))

    # 2. 传感器增量数据
    sensor_gen = SensorDataGenerator(anomaly_rate=0.02)
    skip_map = {}
    for sc in scenarios:
        eq = sc.readings[0].equipment_id if sc.readings else sc.alarm.equipment_id
        sid = sc.readings[0].sensor_id if sc.readings else f"SENSOR-{eq}-UNK"
        skip_map[(eq, sid)] = [sc.injected_range]

    all_readings = []
    for eid, sensor_types in eq_list:
        for stype in sensor_types:
            sid = _build_sensor_id(eid, stype)
            skip_ranges = skip_map.get((eid, sid), [])
            readings = sensor_gen.generate_timeseries(
                eid, stype, start, end, 60, skip_ranges=skip_ranges,
            )
            all_readings.extend(readings)
    for sc in scenarios:
        all_readings.extend(sc.readings)

    # 3. 随机报警
    alarm_gen = AlarmGenerator()
    alarm_count = max(1, int(len(equipment_ids) * alarm_rate))
    alarms = alarm_gen.generate_batch(equipment_ids, alarm_count, start, end)
    scenario_alarms = [sc.alarm for sc in scenarios]
    all_alarms = alarms + scenario_alarms

    # 4. 能耗增量
    energy_gen = EnergyConsumptionGenerator()
    energy_records = []
    for eid in equipment_ids:
        records = energy_gen.generate_timeseries(
            eid, start, end, interval_seconds=300,
            fault_windows=fault_windows,
        )
        energy_records.extend(records)

    # 5. 写入数据库
    counts = {}
    conn = try_connect_db(timeout=10)
    if conn is not None:
        try:
            counts = write_all_to_db(
                conn,
                sensors=all_readings,
                alarms=all_alarms,
                workorders=[sc.workorder for sc in scenarios],
                production=[],
                maintenance=[sc.maintenance for sc in scenarios],
                quality=[],
                energy=energy_records,
            )
            logger.info("Incremental write: %s", counts)
        except Exception as e:
            logger.error("Incremental write failed: %s", e)
        finally:
            conn.close()
    else:
        logger.warning("DB not available, skipping incremental write")

    counts["readings"] = len(all_readings)
    counts["alarms"] = len(all_alarms)
    counts["energy"] = len(energy_records)
    counts["scenarios"] = len(scenarios)
    return counts


async def run_daemon(
    interval: int = 60,
    delta_seconds: int = 300,
    equipment_filter: Optional[list] = None,
    scenario_probability: float = 0.3,
    seed: Optional[int] = None,
) -> None:
    """Daemon 模式：持续运行，每隔 interval 秒增量写入新数据"""
    logger.info("Starting Data Producer daemon (interval=%ds, delta=%ds)",
                 interval, delta_seconds)

    stop_event = asyncio.Event()

    def _signal_handler(sig, frame):
        logger.info("Received signal %s, stopping...", sig)
        stop_event.set()

    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    cycle = 0
    while not stop_event.is_set():
        cycle += 1
        try:
            counts = await asyncio.to_thread(
                run_incremental,
                delta_seconds=delta_seconds,
                equipment_filter=equipment_filter,
                scenario_probability=scenario_probability,
                seed=seed,
                resume_from_db=True,
            )
            logger.info("[cycle %d] produced: %s", cycle, counts)
        except Exception as e:
            logger.error("[cycle %d] error: %s", cycle, e)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass  # 正常超时，继续下一轮

    logger.info("Data Producer daemon stopped after %d cycles", cycle)


def main():
    parser = argparse.ArgumentParser(description="Hermes Data Producer")
    parser.add_argument("--daemon", action="store_true", help="持续运行模式")
    parser.add_argument("--interval", type=int, default=60, help="daemon 模式间隔秒数")
    parser.add_argument("--delta", type=int, default=300, help="增量数据回溯秒数")
    parser.add_argument("--hours", type=int, default=None, help="单次模式：回溯小时数（优先于 --delta）")
    parser.add_argument("--equipment", type=str, default=None, help="限定设备ID（逗号分隔）")
    parser.add_argument("--scenario-prob", type=float, default=0.3, help="每轮场景触发概率")
    parser.add_argument("--seed", type=int, default=None, help="随机种子")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    eq_filter = args.equipment.split(",") if args.equipment else None

    if args.daemon:
        asyncio.run(run_daemon(
            interval=args.interval,
            delta_seconds=args.delta,
            equipment_filter=eq_filter,
            scenario_probability=args.scenario_prob,
            seed=args.seed,
        ))
    else:
        # 单次模式：用 run_generation 或增量模式
        if args.hours is not None:
            from mock_gen.generator import run_generation
            result = run_generation(
                hours=args.hours,
                equipment_filter=eq_filter,
                write_db=True,
                seed=args.seed,
            )
        else:
            result = run_incremental(
                delta_seconds=args.delta,
                equipment_filter=eq_filter,
                scenario_probability=args.scenario_prob,
                seed=args.seed,
            )
        print("\n=== Data Producer 完成 ===")
        for k, v in result.items():
            print(f"  {k:12s}: {v}")
        print()


if __name__ == "__main__":
    main()
