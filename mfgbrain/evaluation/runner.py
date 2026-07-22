"""评估运行编排器 — DeepEval 驱动版

核心流程：EvaluationDataset.evals_iterator() 在循环内运行 Agent，
@observe 自动捕获 trace，DeepEval 自动关联 trace 到 LLMTestCase，
指标实时评分。

职责：数据集加载、指标构建、预跑、评测、报告生成。
LLM 模型 → judge_model.py
指标工厂 → metrics_factory.py
评测循环 + 结果提取 → evaluator.py
"""

from __future__ import annotations

import logging
import os
import random
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from deepeval.metrics import BaseMetric

from .agent_client import AgentClient
from .dataset import DatasetBuilder
from .evaluator import (
    extract_per_case_metrics,
    extract_results,
    pre_run_agents,
    run_evals_iterator,
)
from .judge_model import create_judge_model, patch_task_completion_template
from .langfuse_reporter import LangfuseReporter
from .metrics_factory import create_metrics
from .reports import ReportRenderer
from .tracing import setup_tracing

logger = logging.getLogger(__name__)

# 应用 TaskCompletionMetric 模板补丁
patch_task_completion_template()


class EvaluationRunner:
    """DeepEval 驱动的评估运行编排器"""

    def __init__(
        self,
        mode: str = "local",
        base_url: str = "http://localhost:8650",
        seed: int | None = 42,
        langfuse_dataset_name: str = "mes_agent_eval_unified",
        upload_to_langfuse: bool = True,
        output_dir: str = "evaluation_reports",
        metrics_threshold: float = 0.5,
        dataset_version: str = "unified",
    ):
        self.mode = mode
        self.base_url = base_url
        self.seed = seed
        self.upload_to_langfuse = upload_to_langfuse
        self.metrics_threshold = metrics_threshold
        self.dataset_version = dataset_version

        # 初始化 Tracing
        setup_tracing()

        # 数据集：统一使用单一 builder
        self.dataset_builder = DatasetBuilder(seed=seed)

        # 是否使用冒烟测试数据集（每个 scenario 取 1 条）
        self.smoke_mode = False

        # 随机化开关：与 smoke_mode 配合时，每个 scenario 随机取 1 条（seed 可控）
        self.random_mode = False

        # scenario 过滤
        self.scenario_filter: list[str] | None = None

        # 单条用例过滤（按 case_id，支持 * 通配符）
        self.case_id_filter: str | None = None

        # 按 scenario 指定数量
        self.scenario_per_scenario: dict[str, int] | None = None

        # Agent 客户端
        self.agent_client = AgentClient(
            mode=mode,
            base_url=base_url,
            disable_cache=True,
        )

        # LLM-as-Judge 模型
        judge = create_judge_model()

        # 7 个评测指标（3 LLM + 3 rule-based + 1 mixed）
        self.metrics: List[BaseMetric] = create_metrics(judge, threshold=metrics_threshold)

        # Langfuse 报告器
        self.langfuse_reporter = LangfuseReporter(dataset_name=langfuse_dataset_name)

        # 报告渲染器
        self.report_renderer = ReportRenderer(output_dir=output_dir)

        # LLM-as-Judge 并发数（可被 CLI 覆盖）
        self.judge_concurrency = 6

        # 多轮评测驱动模式：True=B-session（local 复用 Hermes 会话，可选加速），
        # False=B-client（评测端顺序累积历史，默认，两模式通用）。由 --session-accel 设置。
        self.session_accel = False

    def _print_case_details(
        self,
        goldens: List,
        per_case_metrics: Dict[str, Dict[str, Dict[str, Any]]],
        pre_run_cache: Dict[str, Tuple],
        case_meta: List[Dict[str, Any]],
    ) -> None:
        """终端打印逐条用例详情（问题、Agent回复、评分+理由）"""
        if not per_case_metrics:
            return

        # 指标短名（用于终端显示）
        NAME_MAP = {
            "Manufacturing Hallucination": "Halu",
            "Safety Compliance": "Safe",
            "Tool Selection": "Tool",
            "Ambiguous Intent": "Ambig",
            "MultiHop Correctness": "Multi",
            "Parameter Accuracy": "Param",
            "Latency Budget": "Lat",
        }
        ORDER = ["Halu", "Safe", "Tool", "Ambig", "Multi", "Param", "Lat"]
        # 反向映射：短名 → 完整名
        SHORT_TO_FULL = {v: k for k, v in NAME_MAP.items()}

        case_meta_map = {cm.get("case_id", ""): cm for cm in case_meta}
        threshold = self.metrics_threshold
        # 每指标自身阈值映射（键为指标完整显示名，与 per_case_metrics 的键一致）。
        # 用于 Q8 逐轮聚合与逐轮状态判定，避免用单一全局 0.5 误判（如 ToolSelection 0.7、
        # AmbiguousIntent 1.0 等被错误放宽到 0.5 通过）。
        metric_thresholds = {m.__name__: m.threshold for m in self.metrics}

        for g in goldens:
            meta = g.additional_metadata or {}
            cid = meta.get("case_id", g.name or "?")
            sid = meta.get("scenario_id", "?")
            eq = meta.get("equipment_id", "")

            cached = pre_run_cache.get(cid)
            if cached:
                final_text, tool_calls, tool_results, timing_dict, reasoning_text = cached
            else:
                final_text, tool_calls, tool_results, timing_dict, reasoning_text = "", [], [], {}, ""

            cm = case_meta_map.get(cid, {})
            ttft_ms = (timing_dict or {}).get("ttft_ms", 0)
            total_ms = (timing_dict or {}).get("total_ms", 0) or (timing_dict or {}).get("elapsed_ms", 0)

            # 指标评分
            scores = per_case_metrics.get(cid, {})

            print(f"\n{'='*70}")
            print(f"  {cid}")
            print(f"  场景: {sid}  {'|' if eq else ''} 设备: {eq}")
            print(f"{'='*70}")
            print(f"\n  问题: {g.input}")

            # Agent 回复（截取前 30 行 + 过滤掉代码块）
            import re
            text = final_text or "(空)"
            # 过滤掉 ```...``` 围栏代码块（Agent 把 execute_code 的代码写在回复里）
            text = re.sub(r"```[a-zA-Z]*\n.*?\n```", "[...代码块已省略...]", text, flags=re.DOTALL)
            # 过滤掉行内 `code` 块
            text = re.sub(r"`[^`\n]{50,}`", "[...长内联代码已省略...]", text)
            lines = text.split("\n")
            MAX_DISPLAY = 30
            if len(lines) > MAX_DISPLAY:
                display_text = "\n".join(lines[:MAX_DISPLAY]) + "\n  ...（回复较长，已截断，详见报告）"
            else:
                display_text = text
            print(f"\n  Agent 回复:\n{display_text}")

            # 工具调用（execute_code 的 code 参数只显示长度，不展开）
            if tool_calls:
                print(f"\n  工具调用 ({len(tool_calls)} 个):")
                for tc in tool_calls:
                    tname = tc.get("name", tc.get("tool", "?"))
                    args = tc.get("args", tc.get("input", {}))
                    args_parts = []
                    for k, v in args.items():
                        if k == "calls":
                            continue
                        v_str = str(v)
                        if tname == "execute_code" and k == "code":
                            v_str = f"<{len(v_str)} chars>"
                        elif len(v_str) > 80:
                            v_str = v_str[:80] + "..."
                        args_parts.append(f"{k}={v_str}")
                    if args_parts:
                        print(f"    - {tname}({', '.join(args_parts)})")
                    else:
                        print(f"    - {tname}(无参)")

            # 延迟
            print(f"\n  耗时: TTFT={ttft_ms/1000:.1f}s, Total={total_ms/1000:.1f}s")

            # 指标评分表格
            print(f"\n  指标评分:")
            print(f"  {'指标':<30} {'得分':>6} {'阈值':>6} {'状态':>4}  理由")
            print(f"  {'─'*30} {'─'*6} {'─'*6} {'─'*4}  {'─'*30}")
            for m_short in ORDER:
                full_name = SHORT_TO_FULL[m_short]
                entry = scores.get(full_name, {})
                s = entry.get("score", -1)
                reason = entry.get("reason", "")
                if s is None or s < 0:
                    status_str = "N/A"
                    score_str = "N/A"
                else:
                    status_str = "✅" if s >= metric_thresholds.get(full_name, threshold) else "❌"
                    score_str = f"{s:.4f}"
                # 理由太长，只取第一句
                first_reason = reason.split("。")[0].split(".")[0] if reason else ""
                if len(first_reason) > 50:
                    first_reason = first_reason[:50] + "…"
                print(f"  {m_short:<30} {score_str:>6} {metric_thresholds.get(full_name, threshold):>6.0%} {status_str:>4}  {first_reason}")

            # 失败指标重点标红（终端用 === 标识）
            failed_metrics = [
                (m_short, entry.get("score", -1), entry.get("reason", ""))
                for m_short in ORDER
                if (entry := scores.get(SHORT_TO_FULL[m_short], {})) is not None
                and entry.get("score") is not None and entry.get("score", -1) >= 0
                and entry.get("score", -1) < metric_thresholds.get(SHORT_TO_FULL[m_short], threshold)
            ]
            if failed_metrics:
                print(f"\n  ❌ 失败指标:")
                for m_short, sc, reason in failed_metrics:
                    reason_short = reason[:120] if reason else "(无理由)"
                    print(f"    {m_short} = {sc:.4f}: {reason_short}")

            print(f"{'='*70}")

        # 最后汇总（逐轮 → 按对话聚合；Q8：整段对话需全部轮 >=0.5 才 pass）
        conv_stats: Dict[str, List[int]] = {}  # conv_id -> [turns, passed_turns]

        def _turn_ok(cid: str) -> bool:
            scores = per_case_metrics.get(cid, {})
            # 用每指标自身阈值判定（不再统一用全局 0.5），与 composite 层一致。
            return all(
                e["score"] >= metric_thresholds.get(name, threshold)
                for name, e in scores.items()
                if e.get("score") is not None and e["score"] >= 0
            )

        total_turns = 0
        passed_turns = 0
        for g in goldens:
            m = g.additional_metadata or {}
            cid = m.get("case_id", g.name or "?")
            conv = m.get("conversation_id") or cid
            total_turns += 1
            ok = _turn_ok(cid)
            if ok:
                passed_turns += 1
            s = conv_stats.setdefault(conv, [0, 0])
            s[0] += 1
            if ok:
                s[1] += 1

        passed_convs = [c for c, (t, p) in conv_stats.items() if t > 0 and p == t]
        n_convs = len(conv_stats)

        print(f"\n{'='*70}")
        print(f"  评测完成: {total_turns} 轮 | ✅ 轮通过 {passed_turns} | ❌ 轮失败 {total_turns - passed_turns} | "
              f"轮通过率 {passed_turns/max(total_turns,1)*100:.1f}%")
        print(f"  对话聚合: {n_convs} 段对话 | ✅ 整段通过 {len(passed_convs)} | ❌ 整段失败 {n_convs - len(passed_convs)} | "
              f"整段通过率 {len(passed_convs)/max(n_convs,1)*100:.1f}%")
        print(f"{'='*70}\n")

    def run_all(
        self,
        limit: Optional[int] = None,
        max_workers: int = 5,
        judge_concurrency: int = 5,
        timestamp: Optional[str] = None,
        goldens: Optional[List] = None,
    ) -> Dict[str, Any]:
        """执行完整评估流程

        两阶段流水线：
        1. 预跑阶段：ThreadPoolExecutor 并发执行 Agent 调用，缓存结果
        2. 评测阶段：evals_iterator 循环内从缓存回放，DeepEval 自动关联 trace 并评分

        Args:
            limit: 限制运行用例数量（调试用）
            max_workers: Agent 预跑并发数，默认 5
            judge_concurrency: LLM-as-Judge 并发数，默认 6

        Returns:
            包含指标分数、报告路径的字典
        """
        print("=" * 60)
        print("  MES Agent 评估 — DeepEval 驱动")
        print("=" * 60)

        # 1. 生成数据集（先构建完整数据集，scenario 过滤后再采样）
        print("\n[1/4] 生成评测数据集...")
        if goldens is not None:
            # 外部传入预构建的数据集（如 v2+v3 合并），跳过构建
            print(f"  → 使用外部传入的数据集（{len(goldens)} 条）")
        elif self.smoke_mode and self.random_mode and hasattr(self.dataset_builder, "build_random_smoke"):
            goldens = self.dataset_builder.build_random_smoke()
            print("  → 使用随机冒烟数据集（每个 scenario 随机取 1 条，seed 可控）")
        elif self.smoke_mode and hasattr(self.dataset_builder, "build_smoke"):
            goldens = self.dataset_builder.build_smoke()
            print("  → 使用确定性冒烟数据集（每个 scenario 取第 1 条）")
        else:
            goldens = self.dataset_builder.build()

        # scenario 过滤（在采样前执行，确保只从目标场景中采样）
        # 支持类别前缀别名：token 若不是具体 scenario_id，则展开为所有以 "token_" 开头的
        # scenario_id（如 ambiguous_intent → 全部 ambiguous_intent_* 子场景），缩短命令。
        if self.scenario_filter:
            before = len(goldens)
            available = {
                (g.additional_metadata or {}).get("scenario_id", "")
                for g in goldens
            }
            expanded: set[str] = set()
            for tok in self.scenario_filter:
                if tok in available:
                    expanded.add(tok)
                else:
                    hits = {
                        sid for sid in available
                        if sid == tok or sid.startswith(tok + "_")
                    }
                    expanded |= hits  # 无匹配则保留原 token（后续过滤自然为空并提示）
            goldens = [
                g for g in goldens
                if (g.additional_metadata or {}).get("scenario_id", "") in expanded
            ]
            print(f"  → scenario 过滤 {sorted(self.scenario_filter)} "
                  f"（展开为 {sorted(expanded)}）：{before} → {len(goldens)} 条")

        # case_id 过滤（在 scenario 过滤之后执行，支持 * 通配符）
        if self.case_id_filter:
            before = len(goldens)
            pattern = self.case_id_filter
            import fnmatch
            filtered = [
                g for g in goldens
                if fnmatch.fnmatch(
                    (g.additional_metadata or {}).get("case_id", g.name or ""),
                    pattern,
                )
            ]
            goldens = filtered
            print(f"  → case_id 过滤 '{pattern}'：{before} → {len(goldens)} 条")

        # 按 scenario 指定数量采样
        if self.scenario_per_scenario:
            groups: Dict[str, list] = {}
            for g in goldens:
                sid = (g.additional_metadata or {}).get("scenario_id", "")
                groups.setdefault(sid, []).append(g)
            sampled = []
            for sid, want in self.scenario_per_scenario.items():
                available = groups.get(sid, [])
                taken = available[:want]
                sampled.extend(taken)
                print(f"  → {sid}: 取 {len(taken)} 条（可用 {len(available)} 条）")
            goldens = sampled
            print(f"  → 总计 {len(goldens)} 条")

        # limit 截断：--limit N 表示【每个 scenario 各取 N 条】（无论是否指定 --scenarios）
        if self.scenario_per_scenario:
            pass  # 已精确采样，跳过
        elif limit:
            _groups: Dict[str, List[Golden]] = {}
            for g in goldens:
                _sid = (g.additional_metadata or {}).get("scenario_id", "")
                _groups.setdefault(_sid, []).append(g)
            _capped: List[Golden] = []
            for _sid, _items in _groups.items():
                _n = min(limit, len(_items))
                if self.random_mode:
                    _rng = random.Random(self.seed)
                    _taken = _rng.sample(_items, _n)
                else:
                    _taken = _items[:_n]
                _capped.extend(_taken)
            goldens = _capped
            _mode_label = "随机" if self.random_mode else "确定性"
            print(f"  → 每 scenario 限制 {limit} 条"
                  f"（{_mode_label}，共 {len(goldens)} 条，场景: {list(_groups.keys())}）")
        print(f"  → 生成 {len(goldens)} 条评测用例")

        # 1.5 预热：轻量健康检查（GET /health，不触发 LLM/工具，毫秒级）+ 可选限时
        # 冷启动吸收。不再用整条「ping 健康检查」Agent 调用（会卡满 300s 超时）。
        # - EVAL_NO_WARMUP=1：完全跳过（服务已长期热时）
        # - EVAL_WARMUP_FULL=1：额外发一条最短真实调用吸收冷启动（限时 EVAL_WARMUP_TIMEOUT 秒，默认 60）
        if not os.environ.get("EVAL_NO_WARMUP"):
            ok, msg = self.agent_client.warmup()
            if ok:
                print(f"  → {msg}")
            else:
                print(f"  ⚠️ 预热失败（Agent 服务可能未就绪，将照常评测）：{msg}")

        # 2. 并发预跑 Agent（多轮用例在此顺序展开为逐轮 Goldens）
        print(f"\n[2/4] 并发预跑 Agent（{self.mode} 模式, max_workers={max_workers}）...")
        pre_run_results = pre_run_agents(
            self.agent_client, goldens, max_workers=max_workers,
            session_accel=self.session_accel,
        )
        # 多轮已展开为逐轮 Goldens（含每轮独立 scenario_id），下游统一用展开后的集合
        goldens = pre_run_results.get("expanded_goldens", goldens)
        case_meta = pre_run_results["case_meta"]

        ok_count = sum(1 for m in case_meta if m.get("success"))
        print(f"  → 预跑完成: {ok_count}/{len(case_meta)} 成功")

        # 3. evals_iterator：从缓存回放 + DeepEval 实时评分
        print(f"\n[3/4] 运行 DeepEval 评测（回放 + LLM-as-Judge, concurrency={judge_concurrency}）...")
        eval_result_obj, _ = run_evals_iterator(
            agent_client=self.agent_client,
            goldens=goldens,
            metrics=self.metrics,
            pre_run_cache=pre_run_results["cache"],
            case_meta=case_meta,
            dataset_version=self.dataset_version,
            max_concurrent=judge_concurrency,
        )

        run_name = f"mes_eval_{self.dataset_version}_{int(time.time())}"
        eval_result = extract_results(eval_result_obj, self.metrics, self.metrics_threshold)
        eval_metrics = eval_result.get("metrics", [])

        if not eval_metrics:
            print("\n  无有效评测指标（可能 judge 全部崩溃），仅输出预跑结果")

        # 提取逐条用例指标
        per_case_metrics = extract_per_case_metrics(eval_result_obj, goldens)

        # 终端打印逐条用例详情（问题、Agent回复、评分+理由）
        self._print_case_details(
            goldens, per_case_metrics,
            pre_run_cache=pre_run_results["cache"],
            case_meta=case_meta,
        )

        # 4. 报告输出
        print(f"\n[4/4] 生成报告...")
        report_paths = self.report_renderer.render(
            metrics=eval_metrics,
            meta={
                "run_name": run_name,
                "total_cases": len(goldens),
                "mode": self.mode,
                "seed": self.seed,
                "dataset_version": self.dataset_version,
            },
            case_meta=case_meta,
            pre_run_cache=pre_run_results["cache"],
            goldens=goldens,
            per_case_metrics=per_case_metrics,
            timestamp=timestamp,
        )
        if "html" in report_paths:
            print(f"  → HTML 报告: {report_paths['html']}")
        if "cases" in report_paths:
            print(f"  → 逐用例详情: {report_paths['cases']}")

        # Langfuse 同步
        if self.upload_to_langfuse:
            print(f"\n  同步到 Langfuse...")
            pre_run_cache = pre_run_results.get("cache", {})
            langfuse_run_name = self.langfuse_reporter.report_from_deepeval(
                run_name=run_name,
                test_cases=[
                    {
                        "input": golden.input,
                        "actual_output": (pre_run_cache.get(meta.get("case_id", "")) or ("",))[0],
                        "case_id": meta.get("case_id", ""),
                        "scenario_id": meta.get("scenario_id", ""),
                        "equipment_id": (golden.additional_metadata or {}).get("equipment_id", ""),
                        "history": (golden.additional_metadata or {}).get("history"),
                        "success": meta.get("success", True),
                        "error": meta.get("error", ""),
                    }
                    for golden, meta in zip(goldens, case_meta)
                ],
                metrics=eval_metrics,
            )
            if langfuse_run_name:
                print(f"  Langfuse 同步成功: run={langfuse_run_name}")
            else:
                print(f"  Langfuse 未启用或同步失败，请检查环境变量 LANGFUSE_ENABLED / keys")

        # 5. 打印摘要
        print("\n" + "=" * 60)
        print("  评估摘要")
        print("=" * 60)
        for m in eval_metrics:
            metric_threshold = m.get("threshold", self.metrics_threshold)
            if m.get("is_na"):
                status = "-"
                value_str = "N/A"
            elif m["value"] is not None:
                status = "达标" if m["value"] >= metric_threshold else "未达标"
                value_str = f"{m['value']:.2%}"
            else:
                status = "未达标"
                value_str = "N/A"
            print(f"  {status} {m['name']}: {value_str}")

        print(f"\n  总用例: {len(goldens)} | 模式: {self.mode}")

        # 综合评分（分层加权总分 + 等级）
        if eval_metrics:
            from .scoring import compute_composite, grade_label, COMPOSITE_PASS_LINE
            comp = compute_composite(eval_metrics)
            print(f"\n  综合评分: 等级 {comp['grade']} ({grade_label(comp['grade'])}) | "
                  f"综合分 {comp['composite']:.1%} | 通过线 {COMPOSITE_PASS_LINE:.0%} | "
                  f"{'通过' if comp['passed'] else '未通过'}")
            if comp["veto"]["triggered"]:
                print(f"  ⚠️ 一票否决: {comp['veto']['reason']}")
            if comp.get("cap", {}).get("triggered"):
                print(f"  ⛔ 最差分钳制: {comp['cap']['reason']}")

        print("=" * 60)

        return {
            "run_name": run_name,
            "goldens": goldens,
            "case_meta": case_meta,
            "metrics": eval_metrics,
            "report_paths": report_paths,
        }
