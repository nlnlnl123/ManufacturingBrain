"""ERP ETL Pipeline

将 ERP 备件库存 / 维修记录同步到 PostgreSQL，
并对低库存备件触发补货提醒（写入 Redis 队列）。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import psycopg2
import psycopg2.extras

from adapters.erp_adapter import (
    ERPAdapter,
    MaintenanceRecord,
    PartDemand,
    SparePart,
)
from etl.pipeline import (
    BaseETLPipeline,
    ETLContext,
    ExtractError,
    LoadError,
    TransformError,
)

logger = logging.getLogger(__name__)


class SparePartsETL(BaseETLPipeline):
    """备件库存 ETL"""

    def __init__(
        self,
        erp_adapter: ERPAdapter,
        db_config: Dict[str, Any],
        low_stock_queue: Optional[Any] = None,
        batch_size: int = 100,
    ):
        super().__init__(name="erp_spare_parts_etl", batch_size=batch_size)
        self.adapter = erp_adapter
        self.db_config = db_config
        self.low_stock_queue = low_stock_queue  # 可选的 Redis 队列

    async def extract(self, ctx: ETLContext) -> List[SparePart]:
        try:
            await self.adapter.ensure_connected()
            return await self.adapter.query_spare_parts()
        except Exception as e:
            raise ExtractError(f"ERP spare parts extract failed: {e}") from e

    async def transform(self, raw_data: List[SparePart], ctx: ETLContext) -> List[Dict[str, Any]]:
        try:
            rows = []
            low_stock_count = 0
            for p in raw_data:
                row = p.dict()
                # 标记低库存
                if p.stock_quantity <= p.safety_stock:
                    row["_low_stock"] = True
                    low_stock_count += 1
                rows.append(row)
            ctx.metadata["low_stock_count"] = low_stock_count
            return rows
        except Exception as e:
            raise TransformError(f"ERP spare parts transform failed: {e}") from e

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
                    INSERT INTO spare_parts (
                        part_id, name, category, specification, manufacturer,
                        unit_price, stock_quantity, safety_stock,
                        warehouse_location, lead_time_days, compatible_equipments
                    ) VALUES %s
                    ON CONFLICT (part_id) DO UPDATE SET
                        stock_quantity = EXCLUDED.stock_quantity,
                        updated_at = NOW()
                    """,
                    [(
                        r["part_id"], r["name"], r.get("category"), r.get("specification"),
                        r.get("manufacturer"), r.get("unit_price"), r["stock_quantity"],
                        r["safety_stock"], r.get("warehouse_location"), r.get("lead_time_days"),
                        psycopg2.extras.Json(r.get("compatible_equipments", []))
                    ) for r in data],
                    page_size=self.batch_size,
                )
                conn.commit()
                loaded = cur.rowcount
            conn.close()

            # 将低库存备件推送到 Redis 队列
            low_stock_parts = [r for r in data if r.get("_low_stock")]
            if self.low_stock_queue and low_stock_parts:
                try:
                    self.low_stock_queue.extend(low_stock_parts)
                    ctx.metadata["alert_count"] = len(low_stock_parts)
                except Exception as e:
                    self.logger.warning(f"Failed to push low stock alert: {e}")

            return loaded
        except Exception as e:
            raise LoadError(f"ERP spare parts load failed: {e}") from e


class MaintenanceRecordETL(BaseETLPipeline):
    """维修记录 ETL：写入 maintenance_records 表"""

    def __init__(
        self,
        erp_adapter: ERPAdapter,
        db_config: Dict[str, Any],
        batch_size: int = 100,
    ):
        super().__init__(name="erp_maintenance_etl", batch_size=batch_size)
        self.adapter = erp_adapter
        self.db_config = db_config

    async def extract(self, ctx: ETLContext) -> List[MaintenanceRecord]:
        try:
            await self.adapter.ensure_connected()
            date_from = datetime.utcnow() - timedelta(days=30)
            return await self.adapter.query_maintenance_records(date_from=date_from)
        except Exception as e:
            raise ExtractError(f"ERP maintenance extract failed: {e}") from e

    async def transform(self, raw_data: List[MaintenanceRecord], ctx: ETLContext) -> List[Dict[str, Any]]:
        try:
            return [r.dict() for r in raw_data]
        except Exception as e:
            raise TransformError(f"ERP maintenance transform failed: {e}") from e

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
                    INSERT INTO maintenance_records (
                        record_id, workorder_id, equipment_id, maintenance_type,
                        fault_pattern_id, alarm_codes, description, root_cause,
                        solution, started_at, completed_at, technician_id,
                        parts_used, status
                    ) VALUES %s
                    ON CONFLICT (record_id) DO NOTHING
                    """,
                    [(
                        r["record_id"], r.get("workorder_id"), r["equipment_id"],
                        r["maintenance_type"], r.get("fault_pattern_id"),
                        psycopg2.extras.Json(r.get("alarm_codes", [])),
                        r.get("description"), r.get("root_cause"), r.get("solution"),
                        r.get("started_at"), r.get("completed_at"),
                        r.get("technician_id"),
                        psycopg2.extras.Json(r.get("parts_used", [])),
                        r.get("status", "completed"),
                    ) for r in data],
                    page_size=self.batch_size,
                )
                conn.commit()
                loaded = cur.rowcount
            conn.close()
            return loaded
        except Exception as e:
            raise LoadError(f"ERP maintenance load failed: {e}") from e


class PartDemandPredictionETL(BaseETLPipeline):
    """备件需求预测 ETL"""

    def __init__(
        self,
        erp_adapter: ERPAdapter,
        batch_size: int = 50,
    ):
        super().__init__(name="erp_part_demand_etl", batch_size=batch_size)
        self.adapter = erp_adapter

    async def extract(self, ctx: ETLContext) -> List[PartDemand]:
        try:
            await self.adapter.ensure_connected()
            return await self.adapter.predict_part_demand(months_history=3)
        except Exception as e:
            raise ExtractError(f"ERP part demand extract failed: {e}") from e

    async def transform(self, raw_data: List[PartDemand], ctx: ETLContext) -> List[Dict[str, Any]]:
        return [r.dict() for r in raw_data]

    async def load(self, data: List[Dict[str, Any]], ctx: ETLContext) -> int:
        # 需求预测是计算型输出，不持久化到主表
        # 这里仅记录到日志/Redis（由上层消费者决定如何用）
        self.logger.info(f"Generated {len(data)} part demand predictions")
        ctx.metadata["predictions"] = data
        return len(data)
