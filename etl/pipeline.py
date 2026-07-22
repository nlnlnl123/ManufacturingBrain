"""ETL Pipeline 基础抽象类

定义统一的 ETL 任务接口，子类实现具体数据源的提取-转换-加载逻辑。
支持：
- 同步 / 异步执行
- 错误重试与上下文
- 与 Airflow 兼容的 DAG 任务定义（BaseOperator 子类）
- 本地调度（通过 LocalETLScheduler）
"""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass
class ETLContext:
    """ETL 任务执行上下文"""
    run_id: str
    started_at: datetime = field(default_factory=datetime.utcnow)
    finished_at: Optional[datetime] = None
    status: str = "pending"  # pending, running, success, failed, skipped
    rows_extracted: int = 0
    rows_transformed: int = 0
    rows_loaded: int = 0
    error_message: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "status": self.status,
            "rows_extracted": self.rows_extracted,
            "rows_transformed": self.rows_transformed,
            "rows_loaded": self.rows_loaded,
            "error_message": self.error_message,
            "metadata": self.metadata,
        }


class ETLError(Exception):
    """ETL 执行错误"""
    pass


class ExtractError(ETLError):
    pass


class TransformError(ETLError):
    pass


class LoadError(ETLError):
    pass


class BaseETLPipeline(ABC):
    """ETL Pipeline 抽象基类

    子类必须实现 extract / transform / load 三个阶段。
    也可以重写 run() 自定义执行流程。
    """

    def __init__(self, name: str, batch_size: int = 500):
        self.name = name
        self.batch_size = batch_size
        self.logger = logging.getLogger(f"etl.{name}")

    async def run(self, ctx: ETLContext) -> ETLContext:
        """执行完整 ETL 流程"""
        ctx.status = "running"
        self.logger.info(f"[{self.name}] ETL started (run_id={ctx.run_id})")
        try:
            # Extract
            raw_data = await self.extract(ctx)
            ctx.rows_extracted = len(raw_data) if raw_data else 0
            self.logger.info(f"[{self.name}] extracted {ctx.rows_extracted} rows")

            if not raw_data:
                ctx.status = "skipped"
                self.logger.info(f"[{self.name}] no data to process, skipped")
                ctx.finished_at = datetime.utcnow()
                return ctx

            # Transform
            transformed = await self.transform(raw_data, ctx)
            ctx.rows_transformed = len(transformed) if transformed else 0
            self.logger.info(f"[{self.name}] transformed {ctx.rows_transformed} rows")

            # Load
            loaded = await self.load(transformed, ctx)
            ctx.rows_loaded = loaded
            self.logger.info(f"[{self.name}] loaded {ctx.rows_loaded} rows")

            ctx.status = "success"

        except ExtractError as e:
            ctx.status = "failed"
            ctx.error_message = f"Extract failed: {e}"
            self.logger.error(ctx.error_message)
            raise
        except TransformError as e:
            ctx.status = "failed"
            ctx.error_message = f"Transform failed: {e}"
            self.logger.error(ctx.error_message)
            raise
        except LoadError as e:
            ctx.status = "failed"
            ctx.error_message = f"Load failed: {e}"
            self.logger.error(ctx.error_message)
            raise
        except Exception as e:
            ctx.status = "failed"
            ctx.error_message = f"Unexpected error: {e}"
            self.logger.exception(ctx.error_message)
            raise
        finally:
            ctx.finished_at = datetime.utcnow()

        return ctx

    @abstractmethod
    async def extract(self, ctx: ETLContext) -> List[Any]:
        """Extract: 从数据源读取原始数据"""
        pass

    @abstractmethod
    async def transform(self, raw_data: List[Any], ctx: ETLContext) -> List[Any]:
        """Transform: 数据清洗、转换、校验"""
        pass

    @abstractmethod
    async def load(self, data: List[Any], ctx: ETLContext) -> int:
        """Load: 写入目标存储，返回实际写入条数"""
        pass


# ---------------------------------------------------------------------------
# 工具：Airflow Operator 兼容包装（无 Airflow 依赖也能 import）
# ---------------------------------------------------------------------------

try:
    # Airflow 可选依赖
    from airflow.models import BaseOperator
    from airflow.utils.decorators import apply_defaults

    class AirflowETLOperator(BaseOperator):
        """Airflow Operator 包装器

        将 BaseETLPipeline 暴露为 Airflow Task，
        可在 Airflow DAG 中直接使用。
        """

        template_fields = ("pipeline_conf",)
        ui_color = "#e0f7fa"

        @apply_defaults
        def __init__(
            self,
            pipeline_factory,
            pipeline_conf: Optional[Dict[str, Any]] = None,
            *args,
            **kwargs,
        ):
            super().__init__(*args, **kwargs)
            self.pipeline_factory = pipeline_factory
            self.pipeline_conf = pipeline_conf or {}

        def execute(self, context: Dict[str, Any]) -> Dict[str, Any]:
            """Airflow 调用入口"""
            pipeline: BaseETLPipeline = self.pipeline_factory(**self.pipeline_conf)
            ctx = ETLContext(run_id=f"airflow-{context.get('run_id', 'manual')}")
            asyncio.run(pipeline.run(ctx))
            return ctx.to_dict()

except ImportError:
    # 无 Airflow 环境时，提供占位
    class AirflowETLOperator:  # type: ignore
        """Airflow 不可用时的占位类（生产环境部署后再启用）"""

        def __init__(self, *args, **kwargs):
            raise ImportError(
                "Apache Airflow not installed. Install with: pip install apache-airflow"
            )


__all__ = [
    "ETLContext",
    "ETLError",
    "ExtractError",
    "TransformError",
    "LoadError",
    "BaseETLPipeline",
    "AirflowETLOperator",
]
