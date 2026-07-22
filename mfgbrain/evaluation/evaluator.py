"""evaluator — 评测执行核心模块

封装 DeepEval 的评测循环、API 成本保护、预跑熔断、结果提取。
从 runner.py 拆分而来。
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from deepeval.dataset import EvaluationDataset, Golden
from deepeval.metrics import BaseMetric

from .agent_client import AgentClient
from .utils_metric import register_golden_metadata

# 延迟预算默认限值（与 dataset_v3 对齐，避免循环依赖）
_LAT_LIMITS_DEFAULT = {"ttft": 12000, "first_tool": 15000, "total": 100000}  # 含工具调用场景
_LAT_LIMITS_CLARIFY = {"ttft": 10000, "first_tool": 0, "total": 25000}      # 澄清/反问场景

logger = logging.getLogger(__name__)

MAX_CONSECUTIVE_JUDGE_FAILURES = 3


def pre_run_agents(
    agent_client: AgentClient,
    goldens: List[Golden],
    max_workers: int = 5,
    max_retries: int = 2,
    max_consecutive_failures: int = 5,
    session_accel: bool = False,
) -> Dict[str, Any]:
    """并发预跑所有 Agent 调用，返回缓存、用例元数据与展开后的逐轮 Goldens。

    多轮（B-client / B-session，基于 grill 局限性修复方案）：
    - 含 additional_metadata["turns"] 的 Golden 视为一段多轮对话（容器）。
    - 顺序驱动各轮：run_case_raw(turn_user, history=历轮 user, session_id=固定?)，
      每轮结果以 "{case_id}::t{n}" 写入 cache，并展开为独立的逐轮 Golden
      （带各自 scenario_id / equipment_id / expected_tool_chain，供下游指标按轮判分）。
    - session_accel=True 且 local 模式：改用固定 session_id（复用 Hermes 会话累积），
      不再手动累积 history（B-session 可选加速；http 模式仍走 client 累积）。
    - 展开后的逐轮 Goldens 替代原 Goldens 进入 evals_iterator / 报告，
      实现"每轮独立判分、整段需全部 >=0.5 才 pass"（Q8）。

    全局熔断：连续 max_consecutive_failures 次失败则提前终止。

    Returns:
        {"cache": {case_id: (final_text, tool_calls, tool_results, timing, reasoning)},
         "case_meta": [{case_id, success, error, timing}],
         "expanded_goldens": [逐轮 Golden（含单轮原样 + 多轮展开）]}
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    cache: Dict[str, Tuple] = {}
    case_meta: List[Dict[str, Any]] = []
    expanded: List[Golden] = []
    consecutive_failures = 0

    mt_goldens = [g for g in goldens if (g.additional_metadata or {}).get("multiturn")]
    st_goldens = [g for g in goldens if not (g.additional_metadata or {}).get("multiturn")]

    def _run_single(idx: int, golden: Golden, history: Optional[List[str]] = None,
                    session_id: Optional[str] = None) -> Dict[str, Any]:
        meta = golden.additional_metadata or {}
        case_id = meta.get("case_id", f"case_{idx}")
        last_error = ""
        for attempt in range(max_retries + 1):
            # Fix B: 单轮 history 场景（如 amb_history_001）的继承用历史从 metadata 取
            if history is None and meta.get("history"):
                history = meta["history"]
            try:
                result = agent_client.run_case_raw(golden.input, history=history, session_id=session_id)
                final_text, tool_calls, tool_results, timing, reasoning_text = result
                cache[case_id] = result
                expanded.append(golden)
                if attempt > 0:
                    print(f"  [{idx}/{len(st_goldens)}] {case_id} (重试第{attempt}次, {timing.get('total_ms', 0):.0f}ms)")
                else:
                    print(f"  [{idx}/{len(st_goldens)}] {case_id} ({timing.get('total_ms', 0):.0f}ms)")
                return {
                    "case_id": case_id,
                    "scenario_id": meta.get("scenario_id", ""),
                    "success": True,
                    "error": "",
                    "timing": timing,
                }
            except Exception as exc:
                last_error = str(exc)
                if attempt < max_retries:
                    logger.warning("预跑用例 %s 第%d次失败，重试中: %s", case_id, attempt + 1, exc)
                    print(f"  [{idx}/{len(goldens)}] {case_id} 第{attempt+1}次失败，重试...")
                else:
                    logger.exception("预跑用例 %s 失败（已重试%d次）", case_id, max_retries)
                    print(f"  [{idx}/{len(goldens)}] {case_id} {last_error}")
        return {
            "case_id": case_id,
            "scenario_id": meta.get("scenario_id", ""),
            "success": False,
            "error": last_error,
            "timing": {},
        }

    # 1) 单轮用例：并发预跑
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(_run_single, idx, golden): idx
            for idx, golden in enumerate(st_goldens, 1)
        }
        for future in as_completed(futures):
            result = future.result()
            case_meta.append(result)
            if not result.get("success"):
                consecutive_failures += 1
                if consecutive_failures >= max_consecutive_failures:
                    raise RuntimeError(
                        f"预跑熔断：连续 {consecutive_failures} 次失败"
                    )
            else:
                consecutive_failures = 0

    # 2) 多轮用例：顺序驱动各轮并展开为逐轮 Golden
    for g in mt_goldens:
        meta = g.additional_metadata or {}
        cid = meta.get("case_id", "mt_unknown")
        turns = meta.get("turns", []) or []
        use_session = session_accel and agent_client.mode == "local"
        sess_id = f"mt-{cid}" if use_session else None
        history: List[Dict[str, str]] = []
        print(f"  [多轮] {cid} 开始（共 {len(turns)} 轮）")
        for n, turn in enumerate(turns):
            tuser = turn.get("user", "")
            tcid = f"{cid}::t{n}"
            last_error = ""
            ok = False
            for attempt in range(max_retries + 1):
                try:
                    result = agent_client.run_case_raw(
                        tuser,
                        history=(None if sess_id else history),
                        session_id=sess_id,
                    )
                    final_text, tool_calls, tool_results, timing, reasoning_text = result
                    cache[tcid] = result
                    case_meta.append({
                        "case_id": tcid,
                        "scenario_id": turn.get("scenario_id", ""),
                        "success": True,
                        "error": "",
                        "timing": timing,
                    })
                    print(f"  [{tcid}] ({timing.get('total_ms', 0):.0f}ms)")
                    # Fix C: 为展开轮次注入 latency_limits_ms（优先 turn 自带，否则按有无期望工具推断）
                    _turn_limits = turn.get("latency_limits_ms") or (
                        dict(_LAT_LIMITS_CLARIFY) if not turn.get("expected_tools")
                        else dict(_LAT_LIMITS_DEFAULT)
                    )
                    expanded.append(Golden(
                        input=tuser,
                        expected_output=turn.get("expected_output", ""),
                        expected_tools=turn.get("expected_tools", []),
                        additional_metadata={
                            "case_id": tcid,
                            "conversation_id": cid,
                            "turn_index": n,
                            "is_multiturn_turn": True,
                            "scenario_id": turn.get("scenario_id", ""),
                            "equipment_id": turn.get("equipment_id", ""),
                            "intent_type": turn.get("intent_type", ""),
                            "expected_tool_chain": turn.get("expected_tool_chain", []),
                            "missing_params_hint": turn.get("missing_params_hint", ""),
                            "multiturn": True,
                            "history": list(history),
                            "latency_limits_ms": _turn_limits,
                        },
                    ))
                    ok = True
                    break
                except Exception as exc:
                    last_error = str(exc)
                    if attempt < max_retries:
                        logger.warning("多轮预跑 %s 第%d次失败，重试: %s", tcid, attempt + 1, exc)
            if not ok:
                case_meta.append({
                    "case_id": tcid,
                    "scenario_id": turn.get("scenario_id", ""),
                    "success": False,
                    "error": last_error,
                    "timing": {},
                })
                print(f"  [{tcid}] 预跑失败: {last_error}")
                consecutive_failures += 1
                if consecutive_failures >= max_consecutive_failures:
                    raise RuntimeError(
                        f"预跑熔断：连续 {consecutive_failures} 次失败"
                    )
                break  # 后续轮依赖前轮历史，无法继续
            # 累积多轮历史：本轮回合的用户问题 + 成功时的助手回复（role-bearing）。
            # 含 assistant 回复才能让下一轮 Agent 衔接上下文（如指代消解"它"）。
            # local + session_accel 走 sess_id，此处 history 不传；http / local 无 session 时
            # 由 bridge 将完整 history 注入 Agent 提示。
            history.append({"role": "user", "content": tuser})
            if ok:
                history.append({"role": "assistant", "content": final_text})

    return {"cache": cache, "case_meta": case_meta, "expanded_goldens": expanded}


def run_evals_iterator(
    agent_client: AgentClient,
    goldens: List[Golden],
    metrics: List[BaseMetric],
    pre_run_cache: Dict[str, Tuple],
    case_meta: List[Dict[str, Any]],
    dataset_version: str = "v3",
    max_concurrent: int = 5,
) -> Tuple[Any, List[Dict[str, Any]]]:
    """运行 DeepEval evals_iterator 评测循环。

    从缓存回放 Agent 结果，DeepEval 自动关联 trace 并评分。
    带熔断：连续 N 个用例 LLM judge 崩溃则提前终止。

    Args:
        agent_client: Agent 客户端
        goldens: 评测数据集
        metrics: 指标列表
        pre_run_cache: 预跑缓存
        case_meta: 预跑元数据
        dataset_version: 数据集版本

    Returns:
        (eval_result_obj, case_timing_log)
    """
    # 注册 golden metadata
    timing_map = {m["case_id"]: m["timing"] for m in case_meta if m.get("success")}
    tools_called_map = {
        cid: [{"name": tc.get("name", ""), "args": tc.get("args", {})} for tc in result[1]]
        for cid, result in pre_run_cache.items()
    }
    register_golden_metadata(goldens, timing_map=timing_map, tools_called_map=tools_called_map)

    # 注入预跑缓存到 agent_client
    for cid, result in pre_run_cache.items():
        agent_client._pre_run_cache[cid] = result

    # DeepEval 超时配置
    os.environ.setdefault("DEEPEVAL_PER_TASK_TIMEOUT_SECONDS_OVERRIDE", "600")
    os.environ.setdefault("DEEPEVAL_TASK_GATHER_BUFFER_SECONDS_OVERRIDE", "120")

    from deepeval.evaluate.configs import AsyncConfig, DisplayConfig

    display_config = DisplayConfig(
        show_indicator=True,
        verbose_mode=False,
        print_results=False,  # 关闭 DeepEval 内置 aggregate（会把 N/A sentinel -1.0 计入平均，产生负数误导）
        inspect_after_run=False,
    )

    dataset = EvaluationDataset(goldens=goldens)
    gen = dataset.evals_iterator(
        metrics=metrics,
        async_config=AsyncConfig(run_async=True, max_concurrent=max_concurrent),
        display_config=display_config,
    )

    eval_result_obj = None
    idx = 0
    consecutive_judge_failures = 0
    case_timing_log: List[Dict[str, Any]] = []
    total_goldens = len(goldens)
    t_phase_start = time.time()

    while True:
        t_gen_start = time.time()
        try:
            golden = next(gen)
            idx += 1
        except StopIteration as e:
            # StopIteration 时 gather 和 trace 评估已经完成
            eval_result_obj = e.value
            print(f"  → Judge 评估完成（总耗时 {time.time() - t_phase_start:.1f}s）")
            break
        except Exception as exc:
            if idx >= len(goldens):
                is_timeout = any(kw in str(exc).lower() for kw in ["timeout", "cancelled"])
                if is_timeout:
                    logger.warning("evals_iterator 末端超时（不影响已有结果）: %s", exc)
                else:
                    logger.warning("evals_iterator 后处理异常: %s", exc, exc_info=True)
                    print(f"  evals_iterator 后处理异常: {exc}")
                break
            consecutive_judge_failures += 1
            logger.warning("DeepEval 评测 judge 崩溃（连续第%d次）: %s", consecutive_judge_failures, exc)
            if consecutive_judge_failures >= MAX_CONSECUTIVE_JUDGE_FAILURES:
                logger.error("连续%d次 judge 崩溃，触发熔断", MAX_CONSECUTIVE_JUDGE_FAILURES)
                print(f"  熔断：连续 {MAX_CONSECUTIVE_JUDGE_FAILURES} 次 judge 失败")
                break
            continue

        gen_elapsed = time.time() - t_gen_start
        consecutive_judge_failures = 0

        # 进度输出：让用户知道 DeepEval 在做什么
        # 注意：DeepEval 异步模式下，yield 阶段只做回放（快），LLM judge 异步排队，
        # 真正的评分工作集中在最后一次 next(gen) 的 gather 阶段同步阻塞完成。
        meta = golden.additional_metadata or {}
        case_id = meta.get("case_id", f"case_{idx}")
        if idx == 1:
            print(f"  [Replay 1/{total_goldens}] {case_id}")
        elif idx == total_goldens:
            print(f"  [Replay {idx}/{total_goldens}] {case_id} — 回放完毕，等待异步 LLM Judge 完成...")
        elif gen_elapsed > 2.0:
            print(f"  [Replay {idx}/{total_goldens}] {case_id} ({gen_elapsed:.1f}s)")

        scenario_id = meta.get("scenario_id", "unknown")
        equipment_id = meta.get("equipment_id", "")

        t_replay_start = time.time()
        try:
            agent_client.run_case_sync(
                golden.input,
                case_id=case_id,
                scenario_id=scenario_id,
                equipment_id=equipment_id,
                history=meta.get("history"),
                expected_tools=golden.expected_tools,
                latency_limits_ms=meta.get("latency_limits_ms"),
            )
        except Exception as exc:
            logger.exception("用例 %s 回放失败", case_id)

        replay_elapsed = time.time() - t_replay_start
        case_timing_log.append({
            "case_id": case_id,
            "gen_elapsed_s": gen_elapsed if idx > 1 else 0.0,
            "replay_elapsed_s": replay_elapsed,
            "timestamp": datetime.now().isoformat(),
        })

    return eval_result_obj, case_timing_log


def extract_results(
    eval_result,
    metrics: List[BaseMetric],
    metrics_threshold: float = 0.5,
) -> Dict[str, Any]:
    """从 evals_iterator 返回的 EvaluationResult 中提取指标评分

    Parameter Accuracy 独立评估，不再受 Tool Selection 分数影响。
    """
    import json as _json

    metrics_list: List[Dict[str, Any]] = []

    if eval_result and hasattr(eval_result, "test_results"):
        metric_scores: Dict[str, List[float]] = {}
        metric_reasons: Dict[str, List[str]] = {}

        for test_result in eval_result.test_results:
            if hasattr(test_result, "metrics_data"):
                scores_in_case: Dict[str, float] = {}
                reasons_in_case: Dict[str, str] = {}
                for m in test_result.metrics_data:
                    name = m.name
                    score = m.score if hasattr(m, "score") and m.score is not None else 0.0
                    reason = m.reason if hasattr(m, "reason") and m.reason else ""
                    scores_in_case[name] = score
                    reasons_in_case[name] = reason

                # PA 独立评估，不再被 TS guard 覆盖

                for name, score in scores_in_case.items():
                    if name not in metric_scores:
                        metric_scores[name] = []
                        metric_reasons[name] = []
                    metric_scores[name].append(score)
                    metric_reasons[name].append(reasons_in_case.get(name, ""))

        for name, scores in metric_scores.items():
            valid_scores = [s for s in scores if s >= 0]
            avg_score = sum(valid_scores) / len(valid_scores) if valid_scores else None
            metric_threshold = 0.7
            for metric in metrics:
                if hasattr(metric, "__name__") and metric.__name__ == name:
                    metric_threshold = metric.threshold if hasattr(metric, "threshold") else 0.7
                    break
            is_na = len(valid_scores) == 0
            metrics_list.append({
                "name": name,
                "value": avg_score,
                "threshold": metric_threshold,
                "passed": True if is_na else avg_score >= metric_threshold,
                "reason": metric_reasons.get(name, [""])[0] if metric_reasons.get(name) else "",
                "total_cases": len(scores),
                "applicable_cases": len(valid_scores),
                "is_na": is_na,
            })

    # fallback：从 global_test_run_manager 获取
    if not metrics_list:
        try:
            from deepeval.test_run import global_test_run_manager
            test_run = global_test_run_manager.get_test_run()
            if test_run and hasattr(test_run, "test_cases"):
                metric_scores = {}
                metric_reasons = {}
                for api_test_case in test_run.test_cases:
                    if hasattr(api_test_case, "metrics_data") and api_test_case.metrics_data:
                        for m in api_test_case.metrics_data:
                            name = m.name
                            if name not in metric_scores:
                                metric_scores[name] = []
                                metric_reasons[name] = []
                            metric_scores[name].append(
                                m.score if hasattr(m, "score") and m.score is not None else 0.0
                            )
                            metric_reasons[name].append(
                                m.reason if hasattr(m, "reason") and m.reason else ""
                            )
                    if (hasattr(api_test_case, "trace") and api_test_case.trace
                            and hasattr(api_test_case.trace, "metrics_data")
                            and api_test_case.trace.metrics_data):
                        for m in api_test_case.trace.metrics_data:
                            name = m.name
                            trace_name = f"{name} (trace)"
                            if trace_name not in metric_scores:
                                metric_scores[trace_name] = []
                                metric_reasons[trace_name] = []
                            metric_scores[trace_name].append(
                                m.score if hasattr(m, "score") and m.score is not None else 0.0
                            )
                            metric_reasons[trace_name].append(
                                m.reason if hasattr(m, "reason") and m.reason else ""
                            )
                for name, scores in metric_scores.items():
                    valid_scores = [s for s in scores if s >= 0]
                    avg_score = sum(valid_scores) / len(valid_scores) if valid_scores else None
                    is_na = len(valid_scores) == 0
                    metric_threshold = metrics_threshold
                    lookup_name = name.replace(" (trace)", "")
                    for metric in metrics:
                        metric_cls_name = getattr(metric, "__name__", "")
                        if metric_cls_name == lookup_name:
                            metric_threshold = getattr(metric, "threshold", metrics_threshold)
                            break
                    metrics_list.append({
                        "name": name,
                        "value": avg_score,
                        "threshold": metric_threshold,
                        "passed": True if is_na else avg_score >= metric_threshold,
                        "reason": metric_reasons.get(name, [""])[0] if metric_reasons.get(name) else "",
                        "total_cases": len(scores),
                        "applicable_cases": len(valid_scores),
                        "is_na": is_na,
                    })
                logger.info("从 global_test_run_manager 提取到 %d 个指标", len(metrics_list))
        except Exception as exc:
            logger.warning("从 global_test_run_manager 提取指标失败: %s", exc, exc_info=True)

    return {
        "metrics": metrics_list,
        "meta": {},
    }


def extract_per_case_metrics(
    eval_result,
    goldens: List[Golden],
) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """提取逐条用例的指标评分，返回 {case_id: {metric_name: {score, reason}}}。

    关键修复：DeepEval 在 run_async 模式下，test_results 的返回顺序不保证与
    goldens 提交顺序一致。若按 index 直接映射，会把 A 用例的 judge 评分错配到
    B 用例的 case_id 上，导致报告中“展示回复”与“judge 理由”内容对不上、场景
    NA 标签整体错位。改为以稳定键（golden.input 文本 / golden.name == case_id）
    做映射；仅在键缺失时回退到 index。
    """
    per_case: Dict[str, Dict[str, Dict[str, Any]]] = {}

    # 建立 稳定键 -> case_id 的索引（input 文本唯一；name 即 case_id）
    input_to_cid: Dict[str, str] = {}
    name_to_cid: Dict[str, str] = {}
    for g in goldens:
        cid = (g.additional_metadata or {}).get("case_id", "")
        if not cid:
            continue
        if getattr(g, "input", None):
            input_to_cid[g.input] = cid
        if getattr(g, "name", None):
            name_to_cid[g.name] = cid

    def _resolve_cid(test_result, idx: int) -> str:
        inp = getattr(test_result, "input", None)
        if inp and inp in input_to_cid:
            return input_to_cid[inp]
        nm = getattr(test_result, "name", None)
        if nm and nm in name_to_cid:
            return name_to_cid[nm]
        # 兜底：按索引（仅在顺序一致时正确）
        if idx < len(goldens):
            return (goldens[idx].additional_metadata or {}).get("case_id", f"case_{idx}")
        return f"case_{idx}"

    def _collect(test_result) -> Dict[str, Dict[str, Any]]:
        case_metrics: Dict[str, Dict[str, Any]] = {}
        if hasattr(test_result, "metrics_data"):
            scores_in_case: Dict[str, float] = {}
            reasons_in_case: Dict[str, str] = {}
            score_breakdowns_in_case: Dict[str, Dict[str, Any]] = {}
            for m in test_result.metrics_data:
                name = m.name
                scores_in_case[name] = m.score if hasattr(m, "score") and m.score is not None else 0.0
                reasons_in_case[name] = m.reason if hasattr(m, "reason") and m.reason else ""
                score_breakdowns_in_case[name] = getattr(m, "score_breakdown", {}) or {}
            for name, score in scores_in_case.items():
                case_metrics[name] = {
                    "score": score,
                    "reason": reasons_in_case.get(name, ""),
                    "score_breakdown": score_breakdowns_in_case.get(name, {}),
                }
        return case_metrics

    if not eval_result or not hasattr(eval_result, "test_results"):
        try:
            from deepeval.test_run import global_test_run_manager
            test_run = global_test_run_manager.get_test_run()
            if test_run and hasattr(test_run, "test_cases"):
                for idx, api_tc in enumerate(test_run.test_cases):
                    cid = _resolve_cid(api_tc, idx)
                    if not cid or cid.startswith("case_") and cid != f"case_{idx}":
                        # 解析失败且兜底无效时跳过，避免错配
                        if cid.startswith("case_") and idx >= len(goldens):
                            continue
                    case_metrics = _collect(api_tc)
                    if (hasattr(api_tc, "trace") and api_tc.trace
                            and hasattr(api_tc.trace, "metrics_data")
                            and api_tc.trace.metrics_data):
                        for m in api_tc.trace.metrics_data:
                            case_metrics[f"{m.name} (trace)"] = {
                                "score": m.score if hasattr(m, "score") and m.score is not None else 0.0,
                                "reason": m.reason if hasattr(m, "reason") and m.reason else "",
                                "score_breakdown": getattr(m, "score_breakdown", {}) or {},
                            }
                    if case_metrics:
                        per_case[cid] = case_metrics
        except Exception:
            pass
        return per_case

    for idx, test_result in enumerate(eval_result.test_results):
        cid = _resolve_cid(test_result, idx)
        if not cid:
            continue
        case_metrics = _collect(test_result)
        if case_metrics:
            per_case[cid] = case_metrics

    return per_case


def save_trace_archive(
    goldens: List[Golden],
    case_meta: List[Dict[str, Any]],
    pre_run_cache: Dict[str, Tuple],
    per_case_metrics: Dict[str, Dict[str, Dict[str, Any]]],
    run_meta: Dict[str, Any],
    output_dir: str,
    case_timing_log: List[Dict[str, Any]] | None = None,
) -> str:
    """保存完整 trace archive JSON"""
    import json as _json
    from pathlib import Path

    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y-%m-%dT%H%M%S")
    archive_path = output_path / f"{timestamp}-trace-archive.json"

    case_meta_map = {cm.get("case_id", ""): cm for cm in case_meta}

    cases = []
    for g in goldens:
        meta = g.additional_metadata or {}
        cid = meta.get("case_id", f"unknown_{len(cases)}")

        cached = pre_run_cache.get(cid)
        if cached:
            final_text, tool_calls, tool_results, timing_dict, reasoning_text = cached
        else:
            final_text, tool_calls, tool_results, timing_dict, reasoning_text = "", [], [], {}, ""

        expected_tools_raw = getattr(g, "expected_tools", None) or []
        expected_tools = [
            {"name": getattr(tc, "name", ""), "input_parameters": getattr(tc, "input_parameters", {})}
            for tc in expected_tools_raw
        ]

        cm = case_meta_map.get(cid, {})

        case_data = {
            "case_id": cid,
            "scenario_id": meta.get("scenario_id", ""),
            "equipment_id": meta.get("equipment_id", ""),
            "input": g.input,
            "expected_tools": expected_tools,
            "agent_output": final_text,
            "tool_calls": tool_calls,
            "tool_results": tool_results,
            "reasoning": reasoning_text,
            "timing": timing_dict,
            "success": cm.get("success", True),
            "error": cm.get("error", ""),
            "metrics": per_case_metrics.get(cid, {}),
        }
        cases.append(case_data)

    archive_data = {
        "run_meta": run_meta,
        "saved_at": datetime.now().isoformat(),
        "total_cases": len(cases),
        "case_timing_log": case_timing_log or [],
        "cases": cases,
    }

    archive_path.write_text(
        _json.dumps(archive_data, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return str(archive_path)
