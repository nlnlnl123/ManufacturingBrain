"""SCADA ETL Pipeline

将 SCADA 传感器实时数据 / 报警事件抽取并写入 TimescaleDB。
支持两种模式：
- Batch：从 SCADA Adapter 拉取批量数据（回填 / 调度）
- Streaming：监听报警流，写入报警表
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import psycopg2
import psycopg2.extras

from adapters.base import AdapterMode, ConnectionConfig
from adapters.scada_adapter import SCADAAdapter, SensorReading, AlarmEvent
from etl.pipeline import (
    BaseETLPipeline,
    ETLContext,
    ExtractError,
    LoadError,
    TransformError,
)

logger = logging.getLogger(__name__)


class SCADASensorETL(BaseETLPipeline):
    """SCADA 传感器数据 ETL"""

    def __init__(
        self,
        scada_adapter: SCADAAdapter,
        db_config: Dict[str, Any],
        lookback_seconds: int = 300,
        batch_size: int = 500,
    ):
        super().__init__(name="scada_sensor_etl", batch_size=batch_size)
        self.adapter = scada_adapter
        self.db_config = db_config
        self.lookback_seconds = lookback_seconds

    async def extract(self, ctx: ETLContext) -> List[SensorReading]:
        """从 SCADA Adapter 提取当前所有设备的实时传感器数据"""
        try:
            await self.adapter.ensure_connected()
            equipment_ids = list(self.adapter._equipment_cache.keys())
            all_readings: List[SensorReading] = []
            for eid in equipment_ids:
                readings = await self.adapter.read_realtime(eid)
                all_readings.extend(readings)
            return all_readings
        except Exception as e:
            raise ExtractError(f"SCADA extract failed: {e}") from e

    async def transform(self, raw_data: List[SensorReading], ctx: ETLContext) -> List[Dict[str, Any]]:
        """转换 Pydantic 模型 → 数据库行 dict"""
        try:
            rows = []
            for r in raw_data:
                # 跳过质量码为 bad 的数据
                if r.quality_code == 2:
                    continue
                # 跳过 NaN / Inf
                if not (-1e12 < r.value < 1e12):
                    ctx.metadata.setdefault("dropped_invalid", 0)
                    ctx.metadata["dropped_invalid"] += 1
                    continue
                rows.append({
                    "time": r.timestamp,
                    "equipment_id": r.equipment_id,
                    "sensor_type": r.sensor_type,
                    "sensor_id": r.sensor_id,
                    "value": float(r.value),
                    "unit": r.unit,
                    "quality_code": r.quality_code,
                })
            return rows
        except Exception as e:
            raise TransformError(f"SCADA transform failed: {e}") from e

    async def load(self, data: List[Dict[str, Any]], ctx: ETLContext) -> int:
        """使用 COPY 方式批量写入 scada_sensor_data"""
        if not data:
            return 0
        try:
            conn = psycopg2.connect(
                host=self.db_config["host"],
                port=self.db_config.get("port", 5432),
                dbname=self.db_config.get("database", "manufacturing"),
                user=self.db_config.get("username", "manufacturing"),
                password=self.db_config.get("password", "devpassword"),
            )
            with conn.cursor() as cur:
                # 使用 INSERT ON CONFLICT 实现幂等
                psycopg2.extras.execute_values(
                    cur,
                    """
                    INSERT INTO scada_sensor_data
                        (time, equipment_id, sensor_type, sensor_id, value, unit, quality_code)
                    VALUES %s
                    ON CONFLICT (time, equipment_id, sensor_id) DO NOTHING
                    """,
                    [(
                        r["time"], r["equipment_id"], r["sensor_type"], r["sensor_id"],
                        r["value"], r["unit"], r["quality_code"]
                    ) for r in data],
                    page_size=self.batch_size,
                )
                conn.commit()
                loaded = cur.rowcount
            conn.close()
            return loaded
        except Exception as e:
            raise LoadError(f"SCADA load failed: {e}") from e


class SCADAAlarmETL(BaseETLPipeline):
    """SCADA 报警事件 ETL（基于 active alarm 扫描）"""

    def __init__(
        self,
        scada_adapter: SCADAAdapter,
        db_config: Dict[str, Any],
        batch_size: int = 200,
    ):
        super().__init__(name="scada_alarm_etl", batch_size=batch_size)
        self.adapter = scada_adapter
        self.db_config = db_config

    async def extract(self, ctx: ETLContext) -> List[AlarmEvent]:
        """从 SCADA Adapter 读取最近24h 的 active 报警"""
        try:
            await self.adapter.ensure_connected()
            events: List[AlarmEvent] = []
            async for alarm in self.adapter._mock_subscribe_alarms():
                events.append(alarm)
            return events
        except Exception as e:
            raise ExtractError(f"SCADA alarm extract failed: {e}") from e

    async def transform(self, raw_data: List[AlarmEvent], ctx: ETLContext) -> List[Dict[str, Any]]:
        try:
            return [
                {
                    "time": e.timestamp,
                    "equipment_id": e.equipment_id,
                    "alarm_code": e.alarm_code,
                    "alarm_level": e.alarm_level,
                    "description": e.description,
                    "status": e.status,
                }
                for e in raw_data
            ]
        except Exception as e:
            raise TransformError(f"SCADA alarm transform failed: {e}") from e

    async def load(self, data: List[Dict[str, Any]], ctx: ETLContext) -> int:
        if not data:
            return 0
        try:
            conn = psycopg2.connect(
                host=self.db_config["host"],
                port=self.db_config.get("port", 5432),
                dbname=self.db_config.get("database", "manufacturing"),
                user=self.db_config.get("username", "manufacturing"),
                password=self.db_config.get("password", "devpassword"),
            )
            with conn.cursor() as cur:
                psycopg2.extras.execute_values(
                    cur,
                    """
                    INSERT INTO scada_alarms
                        (time, equipment_id, alarm_code, alarm_level, description, status)
                    VALUES %s
                    ON CONFLICT DO NOTHING
                    """,
                    [(r["time"], r["equipment_id"], r["alarm_code"],
                      r["alarm_level"], r["description"], r["status"]) for r in data],
                    page_size=self.batch_size,
                )
                conn.commit()
                loaded = cur.rowcount
            conn.close()
            return loaded
        except Exception as e:
            raise LoadError(f"SCADA alarm load failed: {e}") from e
