"""MES ETL Pipeline

将 MES 业务数据同步到 PostgreSQL / TimescaleDB：
- 工单变更同步（write-through 到知识图谱 Neo4j）
- 生产记录汇总（写入 mes_production_records 表）
- 设备主数据同步
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import psycopg2
import psycopg2.extras

from adapters.mes_adapter import (
    Equipment,
    MESAdapter,
    ProductionRecord,
    WorkOrder,
)
from etl.pipeline import (
    BaseETLPipeline,
    ETLContext,
    ExtractError,
    LoadError,
    TransformError,
)

logger = logging.getLogger(__name__)


class WorkOrderETL(BaseETLPipeline):
    """工单 ETL：拉取工单 → 同步到时序库 + 触发 Neo4j 同步钩子"""

    def __init__(
        self,
        mes_adapter: MESAdapter,
        db_config: Dict[str, Any],
        sync_to_neo4j: Optional[Any] = None,
        batch_size: int = 100,
    ):
        super().__init__(name="mes_workorder_etl", batch_size=batch_size)
        self.adapter = mes_adapter
        self.db_config = db_config
        self.sync_to_neo4j = sync_to_neo4j  # 可选的 Neo4j 同步回调

    async def extract(self, ctx: ETLContext) -> List[WorkOrder]:
        """从 MES Adapter 拉取最近 7 天的工单"""
        try:
            await self.adapter.ensure_connected()
            date_from = datetime.utcnow() - timedelta(days=7)
            workorders = await self.adapter.query_workorders(
                date_from=date_from,
                limit=self.batch_size,
            )
            return workorders
        except Exception as e:
            raise ExtractError(f"MES workorder extract failed: {e}") from e

    async def transform(self, raw_data: List[WorkOrder], ctx: ETLContext) -> List[Dict[str, Any]]:
        try:
            rows = []
            for wo in raw_data:
                rows.append({
                    "workorder_id": wo.workorder_id,
                    "equipment_id": wo.equipment_id,
                    "product_code": wo.product_code,
                    "planned_start_time": wo.planned_start_time,
                    "planned_end_time": wo.planned_end_time,
                    "actual_start_time": wo.actual_start_time,
                    "actual_end_time": wo.actual_end_time,
                    "status": wo.status,
                    "priority": wo.priority,
                    "assigned_to": wo.assigned_to,
                    "description": wo.description,
                })
            return rows
        except Exception as e:
            raise TransformError(f"MES workorder transform failed: {e}") from e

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
                    INSERT INTO mes_workorders (
                        workorder_id, equipment_id, product_code,
                        planned_start_time, planned_end_time,
                        actual_start_time, actual_end_time,
                        status, priority, assigned_to, description
                    ) VALUES %s
                    ON CONFLICT (workorder_id) DO UPDATE SET
                        status = EXCLUDED.status,
                        actual_start_time = EXCLUDED.actual_start_time,
                        actual_end_time = EXCLUDED.actual_end_time,
                        updated_at = NOW()
                    """,
                    [(
                        r["workorder_id"], r["equipment_id"], r["product_code"],
                        r["planned_start_time"], r["planned_end_time"],
                        r["actual_start_time"], r["actual_end_time"],
                        r["status"], r["priority"], r["assigned_to"], r["description"]
                    ) for r in data],
                    page_size=self.batch_size,
                )
                conn.commit()
                loaded = cur.rowcount
            conn.close()

            # 触发 Neo4j 知识图谱同步（异步回调）
            if self.sync_to_neo4j:
                try:
                    neo4j_synced = await self.sync_to_neo4j(data)
                    ctx.metadata["neo4j_synced"] = neo4j_synced
                except Exception as e:
                    ctx.metadata["neo4j_sync_error"] = str(e)
                    self.logger.warning(f"Neo4j sync failed (non-fatal): {e}")

            return loaded
        except Exception as e:
            raise LoadError(f"MES workorder load failed: {e}") from e


class ProductionRecordETL(BaseETLPipeline):
    """生产记录 ETL：用于聚合每班次产量到 mes_production_records"""

    def __init__(
        self,
        mes_adapter: MESAdapter,
        db_config: Dict[str, Any],
        batch_size: int = 200,
    ):
        super().__init__(name="mes_production_etl", batch_size=batch_size)
        self.adapter = mes_adapter
        self.db_config = db_config

    async def extract(self, ctx: ETLContext) -> List[ProductionRecord]:
        try:
            await self.adapter.ensure_connected()
            date_from = datetime.utcnow() - timedelta(hours=8)
            return await self.adapter.query_production_records(
                date_from=date_from,
                limit=self.batch_size,
            )
        except Exception as e:
            raise ExtractError(f"MES production extract failed: {e}") from e

    async def transform(self, raw_data: List[ProductionRecord], ctx: ETLContext) -> List[Dict[str, Any]]:
        try:
            return [r.dict() for r in raw_data]
        except Exception as e:
            raise TransformError(f"MES production transform failed: {e}") from e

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
                    INSERT INTO mes_production_records (
                        workorder_id, equipment_id, shift_id,
                        planned_quantity, actual_quantity, defect_quantity,
                        oee_percent, record_time
                    ) VALUES %s
                    ON CONFLICT DO NOTHING
                    """,
                    [(
                        r["workorder_id"], r["equipment_id"], r["shift_id"],
                        r["planned_quantity"], r["actual_quantity"], r["defect_quantity"],
                        r["oee_percent"], r["record_time"]
                    ) for r in data],
                    page_size=self.batch_size,
                )
                conn.commit()
                loaded = cur.rowcount
            conn.close()
            return loaded
        except Exception as e:
            raise LoadError(f"MES production load failed: {e}") from e


class EquipmentMasterETL(BaseETLPipeline):
    """设备主数据 ETL：缓存到 Redis / Neo4j（这里只入库）"""

    def __init__(
        self,
        mes_adapter: MESAdapter,
        db_config: Dict[str, Any],
        batch_size: int = 50,
    ):
        super().__init__(name="mes_equipment_etl", batch_size=batch_size)
        self.adapter = mes_adapter
        self.db_config = db_config

    async def extract(self, ctx: ETLContext) -> List[Equipment]:
        try:
            await self.adapter.ensure_connected()
            return await self.adapter.list_equipment()
        except Exception as e:
            raise ExtractError(f"MES equipment extract failed: {e}") from e

    async def transform(self, raw_data: List[Equipment], ctx: ETLContext) -> List[Dict[str, Any]]:
        try:
            rows = []
            for eq in raw_data:
                rows.append({
                    "equipment_id": eq.equipment_id,
                    "name": eq.name,
                    "model": eq.model,
                    "manufacturer": eq.manufacturer,
                    "install_date": eq.install_date,
                    "location": eq.location,
                    "line_code": eq.line_code,
                    "workshop": eq.workshop,
                    "status": eq.status,
                    "health_score": eq.health_score,
                    "runtime_hours": eq.runtime_hours,
                    "critical_level": eq.critical_level,
                    "sensors": eq.sensors,  # psycopg2 会自动转 JSONB
                })
            return rows
        except Exception as e:
            raise TransformError(f"MES equipment transform failed: {e}") from e

    async def load(self, data: List[Dict[str, Any]], ctx: ETLContext) -> int:
        # 设备主数据已经在 equipment_master 表中
        # 本 ETL 主要是健康度刷新：如有新增/变更则 upsert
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
                    INSERT INTO equipment_master (
                        equipment_id, name, model, manufacturer, install_date,
                        location, line_code, workshop, status,
                        health_score, runtime_hours, critical_level, sensors
                    ) VALUES %s
                    ON CONFLICT (equipment_id) DO UPDATE SET
                        name = EXCLUDED.name,
                        status = EXCLUDED.status,
                        health_score = EXCLUDED.health_score,
                        runtime_hours = EXCLUDED.runtime_hours,
                        updated_at = NOW()
                    """,
                    [(
                        r["equipment_id"], r["name"], r["model"], r["manufacturer"],
                        r["install_date"], r["location"], r["line_code"], r["workshop"],
                        r["status"], r["health_score"], r["runtime_hours"],
                        r["critical_level"], psycopg2.extras.Json(r["sensors"])
                    ) for r in data],
                    page_size=self.batch_size,
                )
                conn.commit()
                loaded = cur.rowcount
            conn.close()
            return loaded
        except Exception as e:
            raise LoadError(f"MES equipment load failed: {e}") from e
