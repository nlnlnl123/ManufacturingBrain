"""v2: 添加 MaintenanceRecord 节点和相关关系"""
from __future__ import annotations

from typing import Any

from mfgbrain.schema import GraphSchema

from .base import GraphMigration
from .registry import get_registry


class AddMaintenanceRecordMigration(GraphMigration):
    version = 2
    description = "Add MaintenanceRecord label, constraints, indexes and relationship types"

    def up(self, client: Any) -> None:
        # Constraint
        client.execute_write(
            f"CREATE CONSTRAINT maintenance_record_id IF NOT EXISTS "
            f"FOR (n:{GraphSchema.LABEL_MAINTENANCE_RECORD}) REQUIRE n.record_id IS UNIQUE"
        )
        # Indexes
        client.execute_write(
            f"CREATE INDEX mr_equipment IF NOT EXISTS "
            f"FOR (n:{GraphSchema.LABEL_MAINTENANCE_RECORD}) ON (n.equipment_id)"
        )
        client.execute_write(
            f"CREATE INDEX mr_status IF NOT EXISTS "
            f"FOR (n:{GraphSchema.LABEL_MAINTENANCE_RECORD}) ON (n.status)"
        )

    def down(self, client: Any) -> None:
        client.execute_write(
            f"DROP CONSTRAINT maintenance_record_id IF EXISTS"
        )
        client.execute_write(
            f"DROP INDEX mr_equipment IF EXISTS"
        )
        client.execute_write(
            f"DROP INDEX mr_status IF EXISTS"
        )


get_registry().register(AddMaintenanceRecordMigration())
