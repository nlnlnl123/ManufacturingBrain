#!/usr/bin/env python
"""MES Agent 评估 — DeepEval 驱动版入口

一键运行评估流程：
1. 生成 Golden 格式数据集
2. 调用 Hermes Agent（在 evals_iterator 循环内）
3. DeepEval 六大指标评测（自动捕获 trace）
4. 输出本地报告 + 同步 Langfuse

用法：
    D:\python311\python.exe -m mfgbrain.evaluation.run_eval --mode http
    D:\python311\python.exe -m mfgbrain.evaluation.run_eval --mode local
    D:\python311\python.exe -m mfgbrain.evaluation.run_eval --no-upload
    D:\python311\python.exe -m mfgbrain.evaluation.run_eval --limit 5
    # 随机冒烟评测：每个 scenario 随机取 1 条
    D:\python311\python.exe -m mfgbrain.evaluation.run_eval --mode http --smoke --random --seed 59 --dataset-name 7_12v4
    # 全量单次评测
    D:\python311\python.exe -m mfgbrain.evaluation.run_eval --mode http --limit 10
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

# 确保项目根目录在 sys.path 中
ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 加载 .env 配置（DeepSeek API、Langfuse 等）
from dotenv import load_dotenv
load_dotenv(ROOT / ".env")

# 禁用 DeepEval 的交互式 inspect TUI 提示
import os
os.environ["DEEPEVAL_NO_INSPECT_PROMPT"] = "1"


def main():
    parser = argparse.ArgumentParser(description="MES Agent DeepEval 评测入口")
    parser.add_argument(
        "--mode",
        choices=["local", "http"],
        default="local",
        help="Agent 调用模式：local（HermesBridge）或 http（Web Adapter）",
    )
    parser.add_argument("--base-url", default="http://localhost:8650", help="HTTP 模式下的 Adapter URL")
    parser.add_argument("--seed", type=int, default=42, help="随机种子")
    parser.add_argument("--no-upload", action="store_true", help="跳过 Langfuse 上传")
    parser.add_argument("--threshold", type=float, default=0.5, help="指标通过阈值")
    parser.add_argument("--dataset-name", default="mes_agent_eval_v2", help="Langfuse 数据集名称")
    parser.add_argument("--output-dir", default="evaluation_reports", help="报告输出目录")
    parser.add_argument("--limit", type=int, default=None,
                        help="取样数量：每个 scenario 各取 N 条（无论是否指定 --scenarios）。"
                        "如 --scenarios ambiguous_intent --limit 2（7 子场景 ×2=14）；"
                        "--suite 的 balanced 变体默认每场景 3 条，可用 --limit 覆盖")

    parser.add_argument(
        "--suite",
        action="store_true",
        help="评估套件：依次运行 smoke（每场景 1 条）/ balanced（每场景 --limit 条，默认 3）"
        "两种取样策略（忽略 --smoke/--scenarios 等取样参数）",
    )
    parser.add_argument("--max-workers", type=int, default=6, help="Agent 并发预跑数（默认 6，网络 IO 密集型可继续提高）")
    parser.add_argument("--judge-concurrency", type=int, default=6, help="LLM-as-Judge 并发数（默认 6）")
    parser.add_argument("--smoke", action="store_true", help="冒烟测试：每个 scenario 取 1 条（场景覆盖选择器）")
    parser.add_argument(
        "--random",
        action="store_true",
        help="随机化开关：配合 --smoke 时，每个 scenario 随机取 1 条（而非固定第 1 条）；"
        "配合 --limit 时，每个 scenario 内随机取 N 条；由 --seed 决定抽到的子集、可复现",
    )
    parser.add_argument(
        "--scenarios",
        nargs="+",
        default=None,
        help="只跑指定 scenario，如 --scenarios multi_hop_l2 multi_hop_l3（逗号分隔也支持）",
    )
    parser.add_argument(
        "--case-id",
        default=None,
        help="只跑指定 case_id（如 fault_diagnosis_spindle_overload_004），支持通配符 * 前缀/后缀匹配。"
        "与 --scenarios 叠加时取交集。",
    )
    parser.add_argument(
        "--scenario-per-scenario",
        nargs="+",
        default=None,
        help="按 scenario 精确指定采样数量，格式 scenario_id:count，如 --scenario-per-scenario multi_hop_l2:4 multi_hop_l3:8",
    )
    parser.add_argument("--judge-model", default=None, help="LLM-as-Judge 模型名称（覆盖环境变量 JUDGE_MODEL_NAME）")
    parser.add_argument("--judge-base-url", default=None, help="LLM-as-Judge API 地址（覆盖环境变量 JUDGE_BASE_URL）")
    parser.add_argument("--judge-api-key", default=None, help="LLM-as-Judge API Key（覆盖环境变量 JUDGE_API_KEY）")
    parser.add_argument(
        "--session-accel",
        action="store_true",
        help="多轮评测启用 B-session 加速（仅 local 模式生效；默认 B-client 评测端累积历史）",
    )
    args = parser.parse_args()

    # CLI 参数覆盖环境变量
    if args.judge_model:
        os.environ["JUDGE_MODEL_NAME"] = args.judge_model
    if args.judge_base_url:
        os.environ["JUDGE_BASE_URL"] = args.judge_base_url
    if args.judge_api_key:
        os.environ["JUDGE_API_KEY"] = args.judge_api_key

    from .runner import EvaluationRunner
    from .scoring import compute_composite

    def _make_runner() -> EvaluationRunner:
        runner = EvaluationRunner(
            mode=args.mode,
            base_url=args.base_url,
            seed=args.seed,
            upload_to_langfuse=not args.no_upload,
            langfuse_dataset_name=args.dataset_name,
            output_dir=args.output_dir,
            metrics_threshold=args.threshold,
            dataset_version="unified",
        )
        runner.session_accel = args.session_accel
        return runner

    def _apply_sampling(runner, *, smoke, random,
                         scenario_filter, scenario_per_scenario, case_id):
        runner.smoke_mode = smoke
        runner.random_mode = random
        runner.scenario_filter = scenario_filter
        runner.scenario_per_scenario = scenario_per_scenario
        runner.judge_concurrency = args.judge_concurrency
        runner.case_id_filter = case_id
        if hasattr(runner.dataset_builder, "_reset_rng"):
            runner.dataset_builder._reset_rng()

    def _exit_code(result) -> int:
        """综合评分通过且无安全/幻觉一票否决、有有效指标 → 0，否则 1"""
        metrics = result.get("metrics", [])
        if not metrics:
            return 1
        comp = compute_composite(metrics)
        if comp["veto"]["triggered"]:
            return 1
        return 0 if comp["passed"] else 1

    # 解析 --scenario-per-scenario，如 "multi_hop_l2:4" → {"multi_hop_l2": 4}
    scenario_per_scenario_dict = None
    if args.scenario_per_scenario:
        scenario_per_scenario_dict = {}
        for item in args.scenario_per_scenario:
            if ":" in item:
                sid, count_str = item.rsplit(":", 1)
                scenario_per_scenario_dict[sid] = int(count_str)

    exit_codes: list[int] = []

    if args.suite:
        # 套件模式：每种策略依次运行
        # smoke 变体：每个 scenario 取 1 条（build_smoke）；balanced 变体：每个 scenario 取 N 条（--limit，默认 3）
        runner = _make_runner()
        for variant in ("smoke", "balanced"):
            is_balanced = variant == "balanced"
            _apply_sampling(
                runner, smoke=not is_balanced,
                random=False,
                scenario_filter=None, scenario_per_scenario=None,
                case_id=args.case_id,
            )
            ts = datetime.now().strftime("%Y-%m-%dT%H%M%S") + f"_{variant}"
            runner.langfuse_reporter.dataset_name = f"{args.dataset_name}_{variant}"
            print("\n" + "#" * 60)
            print(f"# 套件子任务: variant={variant}")
            print("#" * 60)
            result = runner.run_all(
                limit=(args.limit or 3) if is_balanced else None,
                max_workers=args.max_workers,
                judge_concurrency=args.judge_concurrency,
                timestamp=ts,
            )
            exit_codes.append(_exit_code(result))
    else:
        # 非套件模式：单一数据集运行
        sf = [s for item in args.scenarios for s in item.split(",")] if args.scenarios else None
        if sf is None and scenario_per_scenario_dict:
            sf = list(scenario_per_scenario_dict.keys())

        runner = _make_runner()
        _apply_sampling(
            runner, smoke=args.smoke,
            random=args.random,
            scenario_filter=sf, scenario_per_scenario=scenario_per_scenario_dict,
            case_id=args.case_id,
        )
        ts = datetime.now().strftime("%Y-%m-%dT%H%M%S") + "_unified"
        runner.langfuse_reporter.dataset_name = args.dataset_name
        result = runner.run_all(
            limit=args.limit,
            max_workers=args.max_workers,
            judge_concurrency=args.judge_concurrency,
            timestamp=ts,
        )
        exit_codes.append(_exit_code(result))

    # 退出码：所有子任务均通过返回 0，否则 1（适合 CI 集成）
    if any(c != 0 for c in exit_codes):
        print("\n  ⚠️ 存在未通过/空结果的子任务，CI 退出码=1")
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
