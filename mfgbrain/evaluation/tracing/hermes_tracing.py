"""Hermes Agent Tracing 适配器

DeepEval 的 @observe 装饰器已直接应用于 AgentClient.run_case_sync()，
本模块提供 setup_tracing() 用于验证 Tracing 环境，并包含对 DeepEval 4.0.7
模板 bug 的本地修复（ArgumentCorrectnessMetric 需要 stringified_tools_called）。

注意：trace.metadata → LLMTestCase.metadata 的传递已通过自定义指标内部
从 current_trace_context 获取 metadata 的方式实现，不再依赖 monkey-patch。

设计原则：
- 不直接修改 Hermes Agent 源码，@observe 通过包装层实现 Tracing
- Tracing 仅在评测时激活（evals_iterator 循环内），生产环境不增加延迟
"""

from __future__ import annotations

import functools
import logging

logger = logging.getLogger(__name__)


def setup_tracing() -> None:
    """初始化 DeepEval Tracing 配置。

    在评测启动时调用一次，确保 Tracing 依赖可用。
    DeepEval 的 @observe 装饰器会自动激活 Tracing，无需手动开关。
    """
    try:
        from deepeval.tracing import observe, update_current_trace
        logger.info("DeepEval Tracing available (@observe and update_current_trace imported)")
    except ImportError:
        logger.warning("DeepEval not installed, tracing disabled")
    except Exception as exc:
        logger.warning("Failed to verify DeepEval tracing: %s", exc)

    # 已弃用：monkey-patch 在 DeepEval 4.0.7+ 中不可靠
    # v3 自定义指标内部会通过 current_trace_context 自行获取 metadata


def _patch_argument_correctness_template() -> None:
    """修复 DeepEval 4.0.7 中 ArgumentCorrectnessMetric 的模板变量 bug。

    该指标 generate_verdicts 模板使用 {{ stringified_tools_called }}，
    但代码只传入 tools_called。本 patch 在 _get_prompt 调用时自动转换。
    """
    try:
        from deepeval.metrics.argument_correctness.argument_correctness import (
            ArgumentCorrectnessMetric,
        )
        from deepeval.utils import prettify_list

        original_get_prompt = ArgumentCorrectnessMetric._get_prompt

        def patched_get_prompt(self, method, *, multimodal=False, strict=True, **kwargs):
            if (
                method == "generate_verdicts"
                and "tools_called" in kwargs
                and "stringified_tools_called" not in kwargs
            ):
                kwargs["stringified_tools_called"] = prettify_list(
                    kwargs["tools_called"]
                )
            return original_get_prompt(
                self, method, multimodal=multimodal, strict=strict, **kwargs
            )

        ArgumentCorrectnessMetric._get_prompt = patched_get_prompt
        logger.info("Patched ArgumentCorrectnessMetric._get_prompt")
    except Exception as exc:
        logger.warning("Failed to patch ArgumentCorrectnessMetric: %s", exc)


# 导入本模块时自动应用 patch
_patch_argument_correctness_template()
