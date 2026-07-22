"""ERP Adapter - 企业资源计划系统数据接入

数据源：
- 备件库存（spare_parts）
- 维修记录（maintenance_records）

提供：
- 备件库存查询 / 更新
- 备件需求预测
- 维修历史查询
- 维修工单关联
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

class SparePart(BaseModel):
    """备件库存模型"""
    part_id: str
    name: str
    category: Optional[str] = None
    specification: Optional[str] = None
    manufacturer: Optional[str] = None
    unit_price: float = 0.0
    stock_quantity: int = 0
    safety_stock: int = 0
    warehouse_location: Optional[str] = None
    lead_time_days: int = 7
    compatible_equipments: List[str] = Field(default_factory=list)


class MaintenanceRecord(BaseModel):
    """维修记录模型"""
    record_id: str
    workorder_id: Optional[str] = None
    equipment_id: str
    maintenance_type: str  # preventive, corrective, emergency
    fault_pattern_id: Optional[str] = None
    alarm_codes: List[str] = Field(default_factory=list)
    description: Optional[str] = None
    root_cause: Optional[str] = None
    solution: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    technician_id: Optional[str] = None
    parts_used: List[Dict[str, Any]] = Field(default_factory=list)
    status: str = "completed"
    correlation_id: Optional[str] = None  # 关联场景ID


class PartDemand(BaseModel):
    """备件需求预测"""
    part_id: str
    current_stock: int
    safety_stock: int
    avg_monthly_usage: float
    lead_time_days: int
    predicted_depletion_days: int
    recommended_order_qty: int
    urgency: str  # low, medium, high, critical


# ---------------------------------------------------------------------------
# ERP Adapter
# ---------------------------------------------------------------------------

class ERPAdapter(BaseAdapter):
    """ERP 数据接入器（与 MES 共享 PostgreSQL）"""

    def __init__(
        self,
        config: ConnectionConfig,
        mode: AdapterMode = AdapterMode.REAL,
    ):
        super().__init__(name="erp", config=config, mode=mode)
        self._pool: List[Any] = []

    # ------------------------------------------------------------------
    # 连接管理
    # ------------------------------------------------------------------

    async def connect(self) -> None:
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
            self.logger.info(f"ERP connected to {self.config.host}:{self.config.port}")
        except Exception as e:
            raise QueryError_(f"ERP connection failed: {e}") from e

    async def disconnect(self) -> None:
        for conn in self._pool:
            try:
                conn.close()
            except Exception:
                pass
        self._pool.clear()

    def _get_conn(self):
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
            conn = self._get_conn()
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM spare_parts")
                count = cur.fetchone()[0]
            return {
                "status": "healthy",
                "mode": self.mode.value,
                "latency_ms": (datetime.now() - start).total_seconds() * 1000,
                "details": {"spare_parts_count": count},
            }
        except Exception as e:
            return {"status": "unhealthy", "error": str(e), "mode": self.mode.value}

    # ------------------------------------------------------------------
    # 备件库存操作
    # ------------------------------------------------------------------

    async def query_spare_parts(
        self,
        category: Optional[str] = None,
        low_stock_only: bool = False,
        compatible_equipment: Optional[str] = None,
        limit: int = 100,
    ) -> List[SparePart]:
        """查询备件库存

        Args:
            category: 按类别过滤
            low_stock_only: 仅返回低于安全库存的备件
            compatible_equipment: 按兼容设备过滤
            limit: 返回最大数量
        """
        await self.ensure_connected()
        sql = "SELECT * FROM spare_parts WHERE 1=1"
        params: List[Any] = []
        if category:
            sql += " AND category = %s"
            params.append(category)
        if low_stock_only:
            sql += " AND stock_quantity <= safety_stock"
        sql += " ORDER BY part_id LIMIT %s"
        params.append(limit)

        try:
            import psycopg2.extras
            conn = self._get_conn()
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()
            parts = []
            for row in rows:
                part = self._row_to_part(row)
                if compatible_equipment and compatible_equipment not in part.compatible_equipments:
                    continue
                parts.append(part)
            return parts
        except Exception as e:
            raise QueryError_(f"query_spare_parts failed: {e}") from e

    async def get_spare_part(self, part_id: str) -> Optional[SparePart]:
        """获取单个备件"""
        await self.ensure_connected()
        try:
            import psycopg2.extras
            conn = self._get_conn()
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT * FROM spare_parts WHERE part_id = %s", (part_id,))
                row = cur.fetchone()
            return self._row_to_part(row) if row else None
        except Exception as e:
            raise QueryError_(f"get_spare_part failed: {e}") from e

    async def update_stock(self, part_id: str, delta: int, reason: str = "") -> int:
        """更新备件库存（增量）

        Args:
            part_id: 备件ID
            delta: 变化量（正=入库，负=出库）
            reason: 变更原因

        Returns:
            更新后的库存数量
        """
        await self.ensure_connected()
        sql = """
        UPDATE spare_parts
        SET stock_quantity = stock_quantity + %s, updated_at = NOW()
        WHERE part_id = %s
        RETURNING stock_quantity
        """
        try:
            conn = self._get_conn()
            with conn.cursor() as cur:
                cur.execute(sql, (delta, part_id))
                result = cur.fetchone()
                conn.commit()
            new_qty = result[0] if result else -1
            self.logger.info(f"Updated stock for {part_id}: delta={delta}, new_qty={new_qty}, reason={reason}")
            return new_qty
        except Exception as e:
            raise QueryError_(f"update_stock failed: {e}") from e

    async def get_low_stock_parts(self) -> List[SparePart]:
        """获取所有低库存备件"""
        return await self.query_spare_parts(low_stock_only=True)

    # ------------------------------------------------------------------
    # 维修记录
    # ------------------------------------------------------------------

    async def query_maintenance_records(
        self,
        equipment_id: Optional[str] = None,
        maintenance_type: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        limit: int = 100,
    ) -> List[MaintenanceRecord]:
        """查询维修记录"""
        await self.ensure_connected()
        sql = "SELECT * FROM maintenance_records WHERE 1=1"
        params: List[Any] = []
        if equipment_id:
            sql += " AND equipment_id = %s"
            params.append(equipment_id)
        if maintenance_type:
            sql += " AND maintenance_type = %s"
            params.append(maintenance_type)
        if date_from:
            sql += " AND started_at >= %s"
            params.append(date_from)
        if date_to:
            sql += " AND started_at <= %s"
            params.append(date_to)
        sql += " ORDER BY started_at DESC NULLS LAST LIMIT %s"
        params.append(limit)

        try:
            import psycopg2.extras
            conn = self._get_conn()
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()
            return [self._row_to_mr(row) for row in rows]
        except Exception as e:
            raise QueryError_(f"query_maintenance_records failed: {e}") from e

    async def insert_maintenance_record(self, record: MaintenanceRecord) -> str:
        """插入维修记录"""
        await self.ensure_connected()
        import json
        sql = """
        INSERT INTO maintenance_records
            (record_id, workorder_id, equipment_id, maintenance_type,
             fault_pattern_id, alarm_codes, description, root_cause, solution,
             started_at, completed_at, technician_id, parts_used, status)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (record_id) DO UPDATE SET
            status = EXCLUDED.status,
            root_cause = EXCLUDED.root_cause,
            solution = EXCLUDED.solution,
            completed_at = EXCLUDED.completed_at
        RETURNING record_id
        """
        try:
            conn = self._get_conn()
            with conn.cursor() as cur:
                cur.execute(sql, (
                    record.record_id, record.workorder_id, record.equipment_id,
                    record.maintenance_type, record.fault_pattern_id,
                    json.dumps(record.alarm_codes), record.description,
                    record.root_cause, record.solution,
                    record.started_at, record.completed_at,
                    record.technician_id, json.dumps(record.parts_used),
                    record.status,
                ))
                result = cur.fetchone()
                conn.commit()
            return result[0] if result else record.record_id
        except Exception as e:
            raise QueryError_(f"insert_maintenance_record failed: {e}") from e

    # ------------------------------------------------------------------
    # 备件需求预测（基于历史维修记录）
    # ------------------------------------------------------------------

    async def predict_part_demand(self, months: int = 3) -> List[PartDemand]:
        """预测备件需求

        基于过去 N 个月的维修记录统计各备件使用频率，结合安全库存与提前期，
        给出采购建议。
        """
        await self.ensure_connected()
        try:
            import psycopg2.extras
            conn = self._get_conn()
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                # 统计过去N个月每个备件的使用次数（基于 maintenance_records.parts_used JSONB）
                cur.execute("""
                    SELECT
                        part_id,
                        SUM(usage_count) AS total_usage,
                        COUNT(*) AS record_count
                    FROM (
                        SELECT
                            (jsonb_array_elements(parts_used)->>'part_id') AS part_id,
                            (jsonb_array_elements(parts_used)->>'quantity')::int AS usage_count
                        FROM maintenance_records
                        WHERE started_at >= NOW() - INTERVAL '%s months'
                    ) t
                    WHERE part_id IS NOT NULL
                    GROUP BY part_id
                """, (months,))
                usage_stats = {row["part_id"]: row["total_usage"] or 0 for row in cur.fetchall()}

                # 加载所有备件
                cur.execute("SELECT * FROM spare_parts")
                parts = cur.fetchall()

            results = []
            for row in parts:
                part = self._row_to_part(row)
                monthly_usage = (usage_stats.get(part.part_id, 0) / max(months, 1))
                if monthly_usage <= 0 and part.stock_quantity > part.safety_stock * 2:
                    # 没有使用历史且库存充足
                    continue
                # 预计耗尽天数
                days_to_depletion = int(part.stock_quantity / max(monthly_usage / 30, 0.1))
                # 推荐采购量（覆盖 lead_time + 1 个月）
                cover_days = part.lead_time_days + 30
                target_stock = int(monthly_usage / 30 * cover_days) + part.safety_stock
                recommended_qty = max(0, target_stock - part.stock_quantity)

                # 紧急程度
                if part.stock_quantity == 0:
                    urgency = "critical"
                elif part.stock_quantity <= part.safety_stock * 0.5:
                    urgency = "high"
                elif part.stock_quantity <= part.safety_stock:
                    urgency = "medium"
                else:
                    urgency = "low"

                results.append(PartDemand(
                    part_id=part.part_id,
                    current_stock=part.stock_quantity,
                    safety_stock=part.safety_stock,
                    avg_monthly_usage=round(monthly_usage, 2),
                    lead_time_days=part.lead_time_days,
                    predicted_depletion_days=days_to_depletion,
                    recommended_order_qty=recommended_qty,
                    urgency=urgency,
                ))
            return results
        except Exception as e:
            raise QueryError_(f"predict_part_demand failed: {e}") from e

    # ------------------------------------------------------------------
    # 工具方法
    # ------------------------------------------------------------------

    def _row_to_part(self, row: Dict[str, Any]) -> SparePart:
        """行转备件字典"""
        compatible = row.get("compatible_equipments", [])
        if isinstance(compatible, str):
            import json
            try:
                compatible = json.loads(compatible)
            except Exception:
                compatible = []
        return SparePart(
            part_id=row["part_id"],
            name=row["name"],
            category=row.get("category"),
            specification=row.get("specification"),
            manufacturer=row.get("manufacturer"),
            unit_price=float(row.get("unit_price", 0)),
            stock_quantity=row.get("stock_quantity", 0),
            safety_stock=row.get("safety_stock", 0),
            warehouse_location=row.get("warehouse_location"),
            lead_time_days=row.get("lead_time_days", 7),
            compatible_equipments=compatible or [],
        )

    def _row_to_mr(self, row: Dict[str, Any]) -> MaintenanceRecord:
        """行转维修记录"""
        import json
        alarm_codes = row.get("alarm_codes", [])
        if isinstance(alarm_codes, str):
            try:
                alarm_codes = json.loads(alarm_codes)
            except Exception:
                alarm_codes = []
        parts_used = row.get("parts_used", [])
        if isinstance(parts_used, str):
            try:
                parts_used = json.loads(parts_used)
            except Exception:
                parts_used = []
        return MaintenanceRecord(
            record_id=row["record_id"],
            workorder_id=row.get("workorder_id"),
            equipment_id=row["equipment_id"],
            maintenance_type=row["maintenance_type"],
            fault_pattern_id=row.get("fault_pattern_id"),
            alarm_codes=alarm_codes or [],
            description=row.get("description"),
            root_cause=row.get("root_cause"),
            solution=row.get("solution"),
            started_at=row.get("started_at"),
            completed_at=row.get("completed_at"),
            technician_id=row.get("technician_id"),
            parts_used=parts_used or [],
            status=row.get("status", "completed"),
        )
