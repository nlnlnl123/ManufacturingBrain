"""自定义指标通用工具

提供从 test_case 或全局映射获取 metadata 的 fallback 机制，
解决 DeepEval 未将 golden.additional_metadata 正确传入 LLMTestCase 的问题。

重要：异步评判模式下 trace context 会指向其他用例，不可用作 fallback。
因此只使用 _GOLDEN_METADATA_MAP（以 input 为 key）作为可靠 fallback。
"""

from __future__ import annotations

from typing import Any, Dict, List

from deepeval.test_case import LLMTestCase, ToolCall

# 全局映射：input -> metadata，由 runner.py 在评测前填充
_GOLDEN_METADATA_MAP: Dict[str, Dict[str, Any]] = {}


def register_golden_metadata(
    goldens,
    timing_map: Dict[str, Dict[str, float]] = None,
    tools_called_map: Dict[str, list] = None,
):
    """注册一组 golden 的 metadata 到全局映射中。

    由 runner.py 在构建数据集后调用，确保自定义指标可以通过 input 找回 metadata。
    可选传入：
      - timing_map（case_id -> timing）：将 latency_ms 合并到 metadata，供 LatencyBudgetMetric 使用
      - tools_called_map（case_id -> list[dict]）：将实际工具调用合并到 metadata，
        供 OptionalToolCorrectnessMetric 等从全局映射恢复 tools_called

    同时将 expected_tools 序列化存入 metadata，供指标恢复使用
    （DeepEval 构造 LLMTestCase 时可能丢失 golden.expected_tools）。
    """
    _GOLDEN_METADATA_MAP.clear()
    for golden in goldens:
        if not golden.input:
            continue
        metadata = dict(golden.additional_metadata or {})
        case_id = metadata.get("case_id")
        if timing_map and case_id and case_id in timing_map:
            metadata["latency_ms"] = timing_map[case_id]
            # 提取 token usage 到顶层，供 Token Efficiency 指标直接访问
            if "output_tokens" in timing_map[case_id]:
                metadata["output_tokens"] = timing_map[case_id]["output_tokens"]
            if "input_tokens" in timing_map[case_id]:
                metadata["input_tokens"] = timing_map[case_id]["input_tokens"]
        if tools_called_map and case_id and case_id in tools_called_map:
            metadata["tools_called"] = tools_called_map[case_id]
        # 将 expected_tools 序列化为 dict 列表存入 metadata
        expected_tools_raw = getattr(golden, "expected_tools", None) or []
        metadata["expected_tools_serialized"] = [
            {"name": getattr(tc, "name", ""), "input_parameters": getattr(tc, "input_parameters", {})}
            for tc in expected_tools_raw
        ]
        _GOLDEN_METADATA_MAP[golden.input] = metadata


def get_test_case_metadata(test_case: LLMTestCase) -> Dict[str, Any]:
    """获取测试用例的 metadata，仅使用 test_case.metadata 和全局映射 fallback。

    注意：异步评判模式下 current_trace_context 会指向其他用例，
    导致 metadata 错乱（例如 amb_clarify_001 拿到 multihop_l1_001 的 scenario_id）。
    因此不再使用 trace context 作为 fallback。

    查找顺序：
      1. test_case.metadata（DeepEval 可能正确传入）
      2. _GOLDEN_METADATA_MAP[input]（全局映射，最可靠）
    """
    # 优先使用 test_case.metadata（DeepEval 可能正确传入）
    metadata = test_case.metadata or {}
    if metadata:
        if metadata.get("case_id") and test_case.input and test_case.input in _GOLDEN_METADATA_MAP:
            # DeepEval 传入的 metadata 往往只有 case_id/scenario_id 等少量字段，
            # 缺少 expected_tools_serialized / tools_called 等关键字段。
            # 若全局映射有完整数据，则合并补齐（DeepEval 字段优先）。
            full_meta = dict(_GOLDEN_METADATA_MAP[test_case.input])
            full_meta.update(metadata)
            return full_meta
        # metadata 非空（即使没有 case_id），直接返回
        return metadata

    # Fallback：通过 input 从全局映射中查找（最可靠）
    if test_case.input and test_case.input in _GOLDEN_METADATA_MAP:
        return _GOLDEN_METADATA_MAP[test_case.input]

    return {}


def get_tools_called(test_case: LLMTestCase) -> List[ToolCall]:
    """获取实际工具调用列表，带 metadata fallback。

    DeepEval 异步评测模式下，test_case.tools_called 可能不完整（丢失 parallel_query 等）。
    因此优先从 metadata["tools_called"] 恢复，确保数据完整性。

    查找顺序：
      1. metadata["tools_called"]（从预跑缓存恢复，最完整）
      2. test_case.tools_called（DeepEval 传入，可能不完整）
    """
    meta = get_test_case_metadata(test_case)
    meta_tools = meta.get("tools_called", [])

    if meta_tools:
        return [
            ToolCall(
                name=tc.get("name", ""),
                input_parameters=tc.get("args", {}),
            )
            for tc in meta_tools
        ]

    # Fallback: 使用 test_case.tools_called
    return test_case.tools_called or []
