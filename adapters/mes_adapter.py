"""MES Adapter - 制造执行系统数据接入

数据源：
- 工单主数据（mes_workorders）
- 生产记录（mes_production_records）
- 设备主数据（equipment_master）

提供：
- 工单查询 / 创建 / 更新
- 生产统计查询
- 设备状态同步
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from .base import (
    AdapterMode,
    BaseAdapter,
    ConnectionConfig,
    QueryError_,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------

class WorkOrder(BaseModel):
    """工单模型"""
    workorder_id: str
    equipment_id: str
    product_code: str
    planned_start_time: datetime
    planned_end_time: datetime
    actual_start_time: Optional[datetime] = None
    actual_end_time: Optional[datetime] = None
    status: str  # planned, in_progress, completed, delayed, cancelled
    priority: int = 3
    assigned_to: Optional[str] = None
    description: Optional[str] = None
    correlation_id: Optional[str] = None  # 关联场景ID


class ProductionRecord(BaseModel):
    """生产记录"""
    record_id: int
    workorder_id: str
    equipment_id: str
    shift_id: str
    planned_quantity: int
    actual_quantity: int = 0
    defect_quantity: int = 0
    oee_percent: Optional[float] = None
    record_time: datetime


class Equipment(BaseModel):
    """设备主数据"""
    equipment_id: str
    name: str
    model: Optional[str] = None
    manufacturer: Optional[str] = None
    install_date: Optional[str] = None
    location: Optional[str] = None
    line_code: Optional[str] = None
    workshop: Optional[str] = None
    status: str = "running"
    health_score: float = 100.0
    runtime_hours: int = 0
    last_maintenance_date: Optional[str] = None
    next_planned_maintenance: Optional[str] = None
    critical_level: int = 2
    sensors: List[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# MES Adapter
# ---------------------------------------------------------------------------

class MESAdapter(BaseAdapter):
    """MES 数据接入器

    通过 PostgreSQL 连接 manufacturing 数据库
    适配器封装了 SQL 操作，对外暴露干净的 Pydantic 模型
    """

    def __init__(
        self,
        config: ConnectionConfig,
        mode: AdapterMode = AdapterMode.REAL,
    ):
        # MES 在本地 docker 中，强制 REAL 模式
        super().__init__(name="mes", config=config, mode=mode)
        self._pool: List[Any] = []  # 简单的连接池占位

    # ------------------------------------------------------------------
    # 连接管理
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        """连接 TimescaleDB / PostgreSQL"""
        try:
            import psycopg2
            conn = psycopg2.connect(
                host=self.config.host,
                port=self.config.port or 5432,
                dbname=self.config.database or "manufacturing",
                user=self.config.username or "manufacturing",
                password=self.config.password or "devpassword",
                connect_timeout=5,
            )
            self._pool.append(conn)
            self.logger.info(f"MES connected to {self.config.host}:{self.config.port}")
        except Exception as e:
            raise QueryError_(f"MES connection failed: {e}") from e

    async def disconnect(self) -> None:
        for conn in self._pool:
            try:
                conn.close()
            except Exception:
                pass
        self._pool.clear()

    def _get_conn(self):
        """获取连接（复用或新建）"""
        if not self._pool:
            import psycopg2
            conn = psycopg2.connect(
                host=self.config.host,
                port=self.config.port or 5432,
                dbname=self.config.database or "manufacturing",
                user=self.config.username or "manufacturing",
                password=self.config.password or "devpassword",
                connect_timeout=5,
            )
            self._pool.append(conn)
        return self._pool[-1]

    # ------------------------------------------------------------------
    # 健康检查
    # ------------------------------------------------------------------

    async def health_check(self) -> Dict[str, Any]:
        start = datetime.now()
        try:
            import psycopg2
            conn = self._get_conn()
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
            return {
                "status": "healthy",
                "mode": self.mode.value,
                "latency_ms": (datetime.now() - start).total_seconds() * 1000,
                "details": {"host": self.config.host, "port": self.config.port},
            }
        except Exception as e:
            return {"status": "unhealthy", "error": str(e), "mode": self.mode.value}

    # ------------------------------------------------------------------
    # 工单操作
    # ------------------------------------------------------------------

    async def query_workorders(
        self,
        equipment_id: Optional[str] = None,
        status: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        limit: int = 100,
    ) -> List[WorkOrder]:
        """查询工单列表

        Args:
            equipment_id: 按设备ID过滤
            status: 按状态过滤 (planned, in_progress, completed, delayed, cancelled)
            date_from: 起始时间
            date_to: 结束时间
            limit: 返回最大数量
        """
        await self.ensure_connected()
        sql = "SELECT * FROM mes_workorders WHERE 1=1"
        params: List[Any] = []
        if equipment_id:
            sql += " AND equipment_id = %s"
            params.append(equipment_id)
        if status:
            sql += " AND status = %s"
            params.append(status)
        if date_from:
            sql += " AND planned_start_time >= %s"
            params.append(date_from)
        if date_to:
            sql += " AND planned_start_time <= %s"
            params.append(date_to)
        sql += " ORDER BY planned_start_time DESC LIMIT %s"
        params.append(limit)

        try:
            import psycopg2.extras
            conn = self._get_conn()
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()
            return [WorkOrder(**self._row_to_wo(row)) for row in rows]
        except Exception as e:
            raise QueryError_(f"query_workorders failed: {e}") from e

    async def get_workorder(self, workorder_id: str) -> Optional[WorkOrder]:
        """获取单个工单"""
        await self.ensure_connected()
        try:
            import psycopg2.extras
            conn = self._get_conn()
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT * FROM mes_workorders WHERE workorder_id = %s", (workorder_id,))
                row = cur.fetchone()
            return WorkOrder(**self._row_to_wo(row)) if row else None
        except Exception as e:
            raise QueryError_(f"get_workorder failed: {e}") from e

    async def create_workorder(self, wo: WorkOrder) -> str:
        """创建工单

        Returns:
            创建的工单ID
        """
        await self.ensure_connected()
        sql = """
        INSERT INTO mes_workorders (
            workorder_id, equipment_id, product_code,
            planned_start_time, planned_end_time,
            status, priority, assigned_to, description
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (workorder_id) DO UPDATE SET
            status = EXCLUDED.status,
            assigned_to = EXCLUDED.assigned_to,
            description = EXCLUDED.description,
            updated_at = NOW()
        RETURNING workorder_id
        """
        try:
            conn = self._get_conn()
            with conn.cursor() as cur:
                cur.execute(sql, (
                    wo.workorder_id, wo.equipment_id, wo.product_code,
                    wo.planned_start_time, wo.planned_end_time,
                    wo.status, wo.priority, wo.assigned_to, wo.description,
                ))
                result = cur.fetchone()
                conn.commit()
            return result[0] if result else wo.workorder_id
        except Exception as e:
            raise QueryError_(f"create_workorder failed: {e}") from e

    async def update_workorder_status(self, workorder_id: str, status: str, **kwargs) -> bool:
        """更新工单状态

        kwargs: actual_start_time, actual_end_time, assigned_to 等
        """
        await self.ensure_connected()
        fields = ["status = %s", "updated_at = NOW()"]
        params: List[Any] = [status]
        for k, v in kwargs.items():
            if k in ("actual_start_time", "actual_end_time", "assigned_to", "description"):
                fields.append(f"{k} = %s")
                params.append(v)
        params.append(workorder_id)
        sql = f"UPDATE mes_workorders SET {', '.join(fields)} WHERE workorder_id = %s"
        try:
            conn = self._get_conn()
            with conn.cursor() as cur:
                cur.execute(sql, params)
                conn.commit()
                return cur.rowcount > 0
        except Exception as e:
            raise QueryError_(f"update_workorder_status failed: {e}") from e

    # ------------------------------------------------------------------
    # 生产记录
    # ------------------------------------------------------------------

    async def query_production_records(
        self,
        equipment_id: Optional[str] = None,
        workorder_id: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        limit: int = 100,
    ) -> List[ProductionRecord]:
        """查询生产记录"""
        await self.ensure_connected()
        sql = "SELECT * FROM mes_production_records WHERE 1=1"
        params: List[Any] = []
        if equipment_id:
            sql += " AND equipment_id = %s"
            params.append(equipment_id)
        if workorder_id:
            sql += " AND workorder_id = %s"
            params.append(workorder_id)
        if date_from:
            sql += " AND record_time >= %s"
            params.append(date_from)
        if date_to:
            sql += " AND record_time <= %s"
            params.append(date_to)
        sql += " ORDER BY record_time DESC LIMIT %s"
        params.append(limit)

        try:
            import psycopg2.extras
            conn = self._get_conn()
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()
            return [ProductionRecord(**dict(row)) for row in rows]
        except Exception as e:
            raise QueryError_(f"query_production_records failed: {e}") from e

    async def insert_production_record(self, record: ProductionRecord) -> int:
        """插入生产记录"""
        await self.ensure_connected()
        sql = """
        INSERT INTO mes_production_records
            (workorder_id, equipment_id, shift_id, planned_quantity, actual_quantity, defect_quantity, oee_percent, record_time)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING record_id
        """
        try:
            conn = self._get_conn()
            with conn.cursor() as cur:
                cur.execute(sql, (
                    record.workorder_id, record.equipment_id, record.shift_id,
                    record.planned_quantity, record.actual_quantity, record.defect_quantity,
                    record.oee_percent, record.record_time,
                ))
                result = cur.fetchone()
                conn.commit()
            return result[0] if result else 0
        except Exception as e:
            raise QueryError_(f"insert_production_record failed: {e}") from e

    # ------------------------------------------------------------------
    # 设备主数据
    # ------------------------------------------------------------------

    async def list_equipment(self, line_code: Optional[str] = None, status: Optional[str] = None) -> List[Equipment]:
        """列出设备"""
        await self.ensure_connected()
        sql = "SELECT * FROM equipment_master WHERE 1=1"
        params: List[Any] = []
        if line_code:
            sql += " AND line_code = %s"
            params.append(line_code)
        if status:
            sql += " AND status = %s"
            params.append(status)
        sql += " ORDER BY equipment_id"
        try:
            import psycopg2.extras
            conn = self._get_conn()
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()
            return [Equipment(**self._row_to_eq(row)) for row in rows]
        except Exception as e:
            raise QueryError_(f"list_equipment failed: {e}") from e

    async def get_equipment(self, equipment_id: str) -> Optional[Equipment]:
        """获取单个设备"""
        await self.ensure_connected()
        try:
            import psycopg2.extras
            conn = self._get_conn()
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT * FROM equipment_master WHERE equipment_id = %s", (equipment_id,))
                row = cur.fetchone()
            return Equipment(**self._row_to_eq(row)) if row else None
        except Exception as e:
            raise QueryError_(f"get_equipment failed: {e}") from e

    # ------------------------------------------------------------------
    # 工具方法
    # ------------------------------------------------------------------

    def _row_to_wo(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """行转工单字典"""
        return {
            "workorder_id": row["workorder_id"],
            "equipment_id": row["equipment_id"],
            "product_code": row["product_code"],
            "planned_start_time": row["planned_start_time"],
            "planned_end_time": row["planned_end_time"],
            "actual_start_time": row.get("actual_start_time"),
            "actual_end_time": row.get("actual_end_time"),
            "status": row["status"],
            "priority": row.get("priority", 3),
            "assigned_to": row.get("assigned_to"),
            "description": row.get("description"),
        }

    def _row_to_eq(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """行转设备字典"""
        sensors = row.get("sensors", [])
        if isinstance(sensors, str):
            import json
            try:
                sensors = json.loads(sensors)
            except Exception:
                sensors = []
        return {
            "equipment_id": row["equipment_id"],
            "name": row["name"],
            "model": row.get("model"),
            "manufacturer": row.get("manufacturer"),
            "install_date": str(row.get("install_date")) if row.get("install_date") else None,
            "location": row.get("location"),
            "line_code": row.get("line_code"),
            "workshop": row.get("workshop"),
            "status": row.get("status", "running"),
            "health_score": float(row.get("health_score", 100.0)),
            "runtime_hours": row.get("runtime_hours", 0),
            "last_maintenance_date": str(row.get("last_maintenance_date")) if row.get("last_maintenance_date") else None,
            "next_planned_maintenance": str(row.get("next_planned_maintenance")) if row.get("next_planned_maintenance") else None,
            "critical_level": row.get("critical_level", 2),
            "sensors": sensors or [],
        }
