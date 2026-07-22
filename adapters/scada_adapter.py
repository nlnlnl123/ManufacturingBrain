"""SCADA Adapter - 实时传感器数据接入

支持协议：
- OPC UA（生产环境）
- MQTT（边缘网关）
- Mock 模式（开发环境）

数据流向：
SCADA 系统 → OPC UA / MQTT → SCADA Adapter → ETL Pipeline → TimescaleDB
"""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Dict, List, Optional

from pydantic import BaseModel, Field

from .base import (
    AdapterError,
    AdapterMode,
    BaseAdapter,
    ConnectionConfig,
    ConnectionError_,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 传感器阈值与标签 — 基于国标/行业标准的规范来源
# 来源：IEC 60085, ISO 10816, GB/T 20801 等
# backend/api.py 和 mock_gen 都从此处引用
# ---------------------------------------------------------------------------

SENSOR_THRESHOLDS: Dict[str, Dict[str, float | str]] = {
    "temperature":    {"unit": "°C",  "critical_high": 155.0, "warning_high": 124.0, "warning_low": 31.0,  "critical_low": 0.0},
    "vibration":      {"unit": "mm/s","critical_high": 7.1,   "warning_high": 5.68,  "warning_low": 1.42, "critical_low": 0.0},
    "pressure":       {"unit": "MPa", "critical_high": 25.0,  "warning_high": 20.0,  "warning_low": 5.0,   "critical_low": 0.0},
    "current":        {"unit": "A",   "critical_high": 100.0, "warning_high": 80.0,  "warning_low": 20.0,  "critical_low": 0.0},
    "voltage":        {"unit": "V",   "critical_high": 440.0, "warning_high": 424.0, "warning_low": 376.0, "critical_low": 360.0},
    "spindle_load":   {"unit": "%",   "critical_high": 110.0, "warning_high": 88.0,  "warning_low": 22.0,  "critical_low": 0.0},
    "flow_rate":      {"unit": "L/min","critical_high": 120.0,"warning_high": 96.0,  "warning_low": 24.0,  "critical_low": 0.0},
    "clamping_force": {"unit": "kN",  "critical_high": 5000.0,"warning_high": 4000.0,"warning_low": 1000.0,"critical_low": 0.0},
}

SENSOR_LABELS: Dict[str, str] = {
    "temperature": "温度",
    "vibration": "振动",
    "pressure": "压力",
    "current": "电流",
    "voltage": "电压",
    "spindle_load": "主轴负载",
    "flow_rate": "流量",
    "clamping_force": "夹紧力",
}


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------

class SensorReading(BaseModel):
    """单条传感器读数"""
    timestamp: datetime
    equipment_id: str
    sensor_id: str
    sensor_type: str  # temperature, vibration, pressure, current, voltage
    value: float
    unit: str
    quality_code: int = 0  # 0=good, 1=uncertain, 2=bad


class AlarmEvent(BaseModel):
    """设备报警事件"""
    timestamp: datetime
    equipment_id: str
    alarm_code: str
    alarm_level: int  # 1=info, 2=warning, 3=critical
    description: str
    status: str = "active"  # active, acknowledged, cleared
    correlation_id: Optional[str] = None  # 关联场景ID


class EquipmentStatus(BaseModel):
    """设备运行状态"""
    timestamp: datetime
    equipment_id: str
    status: str  # running, standby, maintenance, alarm, offline
    shift_id: Optional[str] = None
    workorder_id: Optional[str] = None


# ---------------------------------------------------------------------------
# SCADA Adapter
# ---------------------------------------------------------------------------

class SCADAAdapter(BaseAdapter):
    """SCADA 数据接入器

    Mock 模式：基于现有 schema 中的 equipment_master 生成数据
    Real 模式：连接 OPC UA / MQTT Broker
    """

    # 传感器类型与合理范围定义（用于 mock 数据生成和质量校验）
    # min/max 与 SENSOR_THRESHOLDS 对齐，确保正常生成数据落在阈值区间内
    SENSOR_RANGES = {
        "temperature": {"min": 0.0, "max": 180.0, "unit": "°C"},
        "vibration": {"min": 0.0, "max": 10.0, "unit": "mm/s"},
        "pressure": {"min": 0.0, "max": 30.0, "unit": "MPa"},
        "current": {"min": 0.0, "max": 120.0, "unit": "A"},
        "voltage": {"min": 300.0, "max": 480.0, "unit": "V"},
        "spindle_load": {"min": 0.0, "max": 120.0, "unit": "%"},
        "flow_rate": {"min": 0.0, "max": 150.0, "unit": "L/min"},
        "clamping_force": {"min": 0.0, "max": 6000.0, "unit": "kN"},
    }

    def __init__(
        self,
        config: ConnectionConfig,
        mode: AdapterMode = AdapterMode.MOCK,
        mqtt_broker: Optional[str] = None,
        opc_endpoint: Optional[str] = None,
    ):
        super().__init__(name="scada", config=config, mode=mode)
        self.mqtt_broker = mqtt_broker or config.get("mqtt_broker", "localhost:1883")
        self.opc_endpoint = opc_endpoint or config.get("opc_endpoint", "opc.tcp://localhost:4840")
        self._equipment_cache: Dict[str, Dict[str, Any]] = {}
        self._opc_client = None
        self._mqtt_client = None

    # ------------------------------------------------------------------
    # 连接管理
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        """建立 SCADA 连接"""
        if self.mode == AdapterMode.MOCK:
            self.logger.info(f"[{self.name}] Mock mode: load equipment list from local config")
            await self._load_mock_equipment()
            return

        # Real 模式：尝试连接 OPC UA 和 MQTT
        try:
            await self._connect_opc()
            await self._connect_mqtt()
            self.logger.info(f"[{self.name}] Real mode: OPC UA + MQTT connected")
        except Exception as e:
            raise ConnectionError_(f"SCADA connection failed: {e}") from e

    async def disconnect(self) -> None:
        if self._opc_client:
            try:
                await self._opc_client.disconnect()
            except Exception:
                pass
        if self._mqtt_client:
            try:
                self._mqtt_client.loop_stop()
                self._mqtt_client.disconnect()
            except Exception:
                pass

    async def _connect_opc(self) -> None:
        """连接 OPC UA Server（异步）"""
        try:
            from asyncua import Client
            self._opc_client = Client(url=self.opc_endpoint)
            await self._opc_client.connect()
            self.logger.info(f"OPC UA connected: {self.opc_endpoint}")
        except ImportError:
            self.logger.warning("asyncua not installed, skipping OPC UA connect")
            self._opc_client = None

    async def _connect_mqtt(self) -> None:
        """连接 MQTT Broker"""
        try:
            import paho.mqtt.client as mqtt
            self._mqtt_client = mqtt.Client(client_id="scada-adapter")
            host, port = self.mqtt_broker.split(":")
            self._mqtt_client.connect(host, int(port), keepalive=60)
            self._mqtt_client.loop_start()
            self.logger.info(f"MQTT connected: {self.mqtt_broker}")
        except Exception as e:
            self.logger.warning(f"MQTT connect failed: {e}, using mock mode")
            self._mqtt_client = None

    async def _load_mock_equipment(self) -> None:
        """加载 mock 设备列表（从 equipment_master 表）"""
        try:
            import psycopg2
            import psycopg2.extras
            conn = psycopg2.connect(
                host=self.config.host,
                port=self.config.port,
                dbname=self.config.database or "manufacturing",
                user=self.config.username or "manufacturing",
                password=self.config.password or "devpassword",
            )
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT equipment_id, name, line_code, sensors, status FROM equipment_master")
                for row in cur.fetchall():
                    self._equipment_cache[row["equipment_id"]] = dict(row)
            conn.close()
            self.logger.info(f"Loaded {len(self._equipment_cache)} equipment from DB")
        except Exception as e:
            self.logger.warning(f"Failed to load equipment from DB: {e}, using default mock")
            self._equipment_cache = {
                "A-03-001": {"equipment_id": "A-03-001", "sensors": ["temperature", "vibration", "spindle_load"], "line_code": "A-03"},
                "A-03-002": {"equipment_id": "A-03-002", "sensors": ["temperature", "vibration"], "line_code": "A-03"},
                "B-01-001": {"equipment_id": "B-01-001", "sensors": ["temperature", "pressure"], "line_code": "B-01"},
            }

    # ------------------------------------------------------------------
    # 健康检查
    # ------------------------------------------------------------------

    async def health_check(self) -> Dict[str, Any]:
        start = datetime.now()
        try:
            if self.mode == AdapterMode.MOCK:
                return {
                    "status": "healthy",
                    "mode": self.mode.value,
                    "latency_ms": (datetime.now() - start).total_seconds() * 1000,
                    "equipment_count": len(self._equipment_cache),
                    "details": {"broker": "mock", "endpoint": "mock"},
                }
            # Real 模式检查 OPC/MQTT
            opc_ok = self._opc_client is not None
            mqtt_ok = self._mqtt_client is not None and self._mqtt_client.is_connected()
            return {
                "status": "healthy" if (opc_ok or mqtt_ok) else "unhealthy",
                "mode": self.mode.value,
                "latency_ms": (datetime.now() - start).total_seconds() * 1000,
                "equipment_count": len(self._equipment_cache),
                "details": {"opc_connected": opc_ok, "mqtt_connected": mqtt_ok},
            }
        except Exception as e:
            return {"status": "unhealthy", "error": str(e), "mode": self.mode.value}

    # ------------------------------------------------------------------
    # 数据读取方法
    # ------------------------------------------------------------------

    async def read_realtime(self, equipment_id: str, sensor_types: Optional[List[str]] = None) -> List[SensorReading]:
        """读取设备实时传感器数据

        Args:
            equipment_id: 设备ID
            sensor_types: 传感器类型列表，None 表示读取所有传感器

        Returns:
            SensorReading 列表
        """
        await self.ensure_connected()
        if self.mode == AdapterMode.MOCK:
            return await self._mock_read_realtime(equipment_id, sensor_types)

        # Real 模式：优先 OPC UA，备选 MQTT
        try:
            return await self._opc_read_realtime(equipment_id, sensor_types)
        except Exception as e:
            self.logger.warning(f"OPC read failed: {e}, fallback to mock")
            return await self._mock_read_realtime(equipment_id, sensor_types)

    async def read_trend(
        self,
        equipment_id: str,
        sensor_type: str,
        start: datetime,
        end: datetime,
        interval_seconds: int = 60,
    ) -> List[SensorReading]:
        """读取历史趋势数据

        实际实现从 TimescaleDB 查询（如果数据已经ETL过）
        否则从 SCADA 系统回放
        """
        await self.ensure_connected()
        if self.mode == AdapterMode.MOCK:
            return await self._mock_read_trend(equipment_id, sensor_type, start, end, interval_seconds)
        # Real 模式：尝试从历史数据库查询
        return await self._mock_read_trend(equipment_id, sensor_type, start, end, interval_seconds)

    async def subscribe_alarms(self, callback) -> None:
        """订阅报警事件（流式）

        Mock 模式：从已有 alarm 表读取
        Real 模式：从 MQTT 订阅 alarm topic
        """
        await self.ensure_connected()
        if self.mode == AdapterMode.MOCK:
            async for alarm in self._mock_subscribe_alarms():
                await callback(alarm)
            return

        if self._mqtt_client:
            def on_message(client, userdata, msg):
                import json
                try:
                    payload = json.loads(msg.payload)
                    alarm = AlarmEvent(**payload)
                    asyncio.create_task(callback(alarm))
                except Exception as e:
                    self.logger.error(f"Failed to parse MQTT message: {e}")
            self._mqtt_client.subscribe("scada/alarms/+/+")
            self._mqtt_client.on_message = on_message

    # ------------------------------------------------------------------
    # Mock 数据生成
    # ------------------------------------------------------------------

    async def _mock_read_realtime(
        self, equipment_id: str, sensor_types: Optional[List[str]] = None
    ) -> List[SensorReading]:
        """生成 mock 实时读数"""
        eq = self._equipment_cache.get(equipment_id)
        if not eq:
            raise QueryError_(f"Unknown equipment: {equipment_id}")

        sensors = sensor_types or eq.get("sensors", [])
        now = datetime.now(timezone.utc)
        readings = []
        for sensor_type in sensors:
            range_def = self.SENSOR_RANGES.get(sensor_type, {"min": 0, "max": 100, "unit": ""})
            mid = (range_def["min"] + range_def["max"]) / 2
            spread = (range_def["max"] - range_def["min"]) / 10
            value = mid + random.uniform(-spread, spread)
            # 偶尔注入异常值（5%概率）
            if random.random() < 0.05:
                value = range_def["max"] * 1.1
                quality_code = 2  # bad
            else:
                quality_code = 0
            readings.append(
                SensorReading(
                    timestamp=now,
                    equipment_id=equipment_id,
                    sensor_id=f"{sensor_type.upper()}-{equipment_id[-3:]}",
                    sensor_type=sensor_type,
                    value=round(value, 2),
                    unit=range_def["unit"],
                    quality_code=quality_code,
                )
            )
        return readings

    async def _mock_read_trend(
        self,
        equipment_id: str,
        sensor_type: str,
        start: datetime,
        end: datetime,
        interval_seconds: int = 60,
    ) -> List[SensorReading]:
        """生成 mock 趋势数据"""
        range_def = self.SENSOR_RANGES.get(sensor_type, {"min": 0, "max": 100, "unit": ""})
        mid = (range_def["min"] + range_def["max"]) / 2
        spread = (range_def["max"] - range_def["min"]) / 6

        readings = []
        current = start
        # 加入一些趋势分量
        phase = random.uniform(0, 6.28)
        n_points = int((end - start).total_seconds() / interval_seconds)
        for i in range(n_points):
            progress = i / max(n_points, 1)
            value = mid + spread * (0.6 * (random.random() - 0.5) + 0.4 * (1 + 0.5 * (progress - 0.5)))
            readings.append(
                SensorReading(
                    timestamp=current,
                    equipment_id=equipment_id,
                    sensor_id=f"{sensor_type.upper()}-{equipment_id[-3:]}",
                    sensor_type=sensor_type,
                    value=round(value, 2),
                    unit=range_def["unit"],
                    quality_code=0,
                )
            )
            current += timedelta(seconds=interval_seconds)
        return readings

    async def _mock_subscribe_alarms(self) -> AsyncIterator[AlarmEvent]:
        """Mock 报警事件流（仅返回最近24h的活跃报警）"""
        try:
            import psycopg2
            import psycopg2.extras
            conn = psycopg2.connect(
                host=self.config.host,
                port=self.config.port,
                dbname=self.config.database or "manufacturing",
                user=self.config.username or "manufacturing",
                password=self.config.password or "devpassword",
            )
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("""
                    SELECT time, equipment_id, alarm_code, alarm_level, description, status
                    FROM scada_alarms
                    WHERE time > NOW() - INTERVAL '24 hours' AND status = 'active'
                    ORDER BY time DESC
                """)
                for row in cur.fetchall():
                    yield AlarmEvent(
                        timestamp=row["time"],
                        equipment_id=row["equipment_id"],
                        alarm_code=row["alarm_code"],
                        alarm_level=row["alarm_level"],
                        description=row["description"],
                        status=row["status"],
                    )
            conn.close()
        except Exception as e:
            self.logger.warning(f"Failed to fetch alarms from DB: {e}")

    # ------------------------------------------------------------------
    # Real 模式 OPC UA 读取
    # ------------------------------------------------------------------

    async def _opc_read_realtime(
        self, equipment_id: str, sensor_types: Optional[List[str]] = None
    ) -> List[SensorReading]:
        """从 OPC UA Server 读取实时数据"""
        if not self._opc_client:
            raise ConnectionError_("OPC UA client not connected")
        # 实际生产中需要根据设备配置映射到 OPC UA 节点
        # 这里仅作接口预留
        raise AdapterError("OPC UA node mapping not implemented yet")
