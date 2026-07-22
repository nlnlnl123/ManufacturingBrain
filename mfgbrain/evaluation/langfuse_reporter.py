"""Langfuse 评测报告上传器 — DeepEval 适配版

把 DeepEval 的评估结果同步到 Langfuse：
- Dataset / DatasetItem：离线测试集
- DatasetRun / RunItem：每次实验的运行记录
- Scores：各项指标的评分
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def _get_langfuse() -> Any:
    """直接初始化 Langfuse SDK"""
    try:
        import os
        from langfuse import Langfuse

        if os.getenv("LANGFUSE_ENABLED", "false").lower() != "true":
            logger.warning("LANGFUSE_ENABLED is not true")
            return None
        public_key = os.getenv("LANGFUSE_PUBLIC_KEY")
        secret_key = os.getenv("LANGFUSE_SECRET_KEY")
        host = os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com")
        if not public_key or not secret_key:
            logger.warning("LANGFUSE_ENABLED=true but keys missing")
            return None
        return Langfuse(
            public_key=public_key,
            secret_key=secret_key,
            host=host,
            timeout=30,
            flush_at=10,
            flush_interval=5,
        )
    except Exception as exc:
        logger.warning("Failed to initialize Langfuse: %s", exc)
        return None


class LangfuseReporter:
    """把评估结果上传到 Langfuse"""

    def __init__(self, dataset_name: str = "mes_agent_eval_v2"):
        self.dataset_name = dataset_name
        self._langfuse = _get_langfuse()

    @property
    def enabled(self) -> bool:
        return self._langfuse is not None

    def ensure_dataset(self, test_cases: List[Dict]) -> Optional[Any]:
        """确保 Langfuse 上存在对应 Dataset"""
        if not self.enabled:
            logger.info("Langfuse not enabled, skip dataset sync")
            return None

        try:
            dataset = self._langfuse.get_dataset(self.dataset_name)
        except Exception:
            logger.info("Dataset %s not found, creating...", self.dataset_name)
            dataset = self._langfuse.create_dataset(name=self.dataset_name)

        existing_ids: set = set()
        try:
            for item in getattr(dataset, "items", []) or []:
                source = getattr(item, "source_observation_id", None) or getattr(item, "id", None)
                existing_ids.add(source)
        except Exception:
            pass

        for idx, case in enumerate(test_cases):
            item_key = f"{self.dataset_name}-case-{idx+1:03d}"
            if item_key in existing_ids:
                continue
            try:
                self._langfuse.create_dataset_item(
                    dataset_name=self.dataset_name,
                    input={"question": case.get("input", "")},
                    expected_output={
                        "expected_output": case.get("expected_output", ""),
                        "expected_tools": case.get("expected_tools", []),
                        "context": case.get("context", []),
                    },
                    metadata={
                        "scenario_id": case.get("scenario_id", ""),
                        "equipment_id": case.get("equipment_id", ""),
                        "case_id": case.get("case_id", ""),
                    },
                    id=item_key,
                )
            except Exception as exc:
                logger.warning("Failed to create dataset item %s: %s", item_key, exc)

        return dataset

    def report_from_deepeval(
        self,
        run_name: str,
        test_cases: List[Dict],
        metrics: List[Dict],
    ) -> Optional[str]:
        """从 DeepEval 结果同步到 Langfuse

        Args:
            run_name: 运行名称（自动时间戳）
            test_cases: DeepEval 测试用例列表（含 actual_output）
            metrics: 指标结果列表

        Returns:
            DatasetRun 的 name（如果成功）
        """
        if not self.enabled:
            logger.info("Langfuse not enabled, skip run report")
            return None

        dataset = self.ensure_dataset(test_cases)
        if dataset is None:
            return None

        # 分批上传，每 10 条 flush 一次
        batch_size = 10
        for batch_start in range(0, len(test_cases), batch_size):
            batch = test_cases[batch_start:batch_start + batch_size]
            for idx, case in enumerate(batch):
                global_idx = batch_start + idx
                # 多轮场景：把 history 前置进 observation 输入，便于在 Langfuse 回溯继承上下文。
                obs_input = {"question": case.get("input", "")}
                history = case.get("history")
                if history:
                    obs_input["history"] = history
                try:
                    observation = self._langfuse.start_observation(
                        as_type="span",
                        name=f"eval-case-{global_idx+1:03d}",
                        input=obs_input,
                        output={"answer": case.get("actual_output") or case.get("input", "")},
                        metadata={
                            "success": case.get("success", True),
                            "error": case.get("error", "") or "",
                            "scenario_id": case.get("scenario_id", ""),
                            "equipment_id": case.get("equipment_id", ""),
                        },
                    )

                    # 上传逐条分数（跳过 N/A / None）
                    for metric in metrics:
                        score_value = metric.get("value")
                        if score_value is None or metric.get("is_na", False):
                            continue
                        try:
                            self._langfuse.create_score(
                                trace_id=observation.trace_id,
                                name=metric.get("name", "unknown"),
                                value=float(score_value),
                                data_type="NUMERIC",
                            )
                        except Exception as exc:
                            logger.warning("Failed to score: %s", exc)

                    observation.end()
                except Exception as exc:
                    logger.warning("Failed to create run item at %d: %s", global_idx, exc)

            try:
                self._langfuse.flush()
                logger.info("Flushed batch %d/%d", batch_start + batch_size, len(test_cases))
            except Exception as exc:
                logger.warning("Batch flush failed: %s", exc)

        # 上传整体指标分数（跳过 N/A / None）
        for metric in metrics:
            score_value = metric.get("value")
            if score_value is None or metric.get("is_na", False):
                continue
            try:
                self._langfuse.create_score(
                    trace_id=run_name,
                    name=f"run_{metric.get('name', 'unknown')}",
                    value=float(score_value),
                    data_type="NUMERIC",
                )
            except Exception as exc:
                logger.warning("Failed to score run metric: %s", exc)

        try:
            self._langfuse.flush()
        except Exception as exc:
            logger.warning("Final flush failed: %s", exc)

        logger.info("Langfuse dataset run reported: %s", run_name)
        return run_name
