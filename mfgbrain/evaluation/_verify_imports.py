"""快速验证新评估模块的导入是否正常"""
import sys
import os

# 添加项目根目录（两级上溯：evaluation → mfgbrain → 项目根）
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def main():
    errors = []
    successes = []

    # 1. 验证 deepeval 安装
    try:
        import deepeval
        successes.append(f"deepeval {deepeval.__version__}")
    except ImportError as e:
        errors.append(f"deepeval 未安装: {e}")

    # 2. 验证 Tracing 模块
    try:
        from mfgbrain.evaluation.tracing import setup_tracing
        successes.append("tracing 模块导入正常")
    except ImportError as e:
        errors.append(f"tracing 导入失败: {e}")

    # 3. 验证数据集模块
    try:
        from mfgbrain.evaluation.dataset_v2 import DatasetBuilderV2
        from deepeval.dataset import Golden
        builder = DatasetBuilderV2(seed=42)
        goldens = builder.build()
        successes.append(f"dataset_v2 导入正常，生成了 {len(goldens)} 条 Golden 用例")
        # 显示场景分布
        from collections import Counter
        scenarios = Counter((g.additional_metadata or {}).get("scenario_id", "?") for g in goldens)
        for sc, cnt in scenarios.most_common():
            successes.append(f"  - {sc}: {cnt} 条")
    except ImportError as e:
        errors.append(f"dataset_v2 导入失败: {e}")

    # 4. 验证 Agent 客户端
    try:
        from mfgbrain.evaluation.agent_client import AgentClient
        successes.append("agent_client 导入正常")
    except ImportError as e:
        errors.append(f"agent_client 导入失败: {e}")

    # 5. 验证 Runner
    try:
        from mfgbrain.evaluation.runner import EvaluationRunner
        successes.append("runner 导入正常")
    except ImportError as e:
        errors.append(f"runner 导入失败: {e}")

    # 6. 验证 Langfuse 报告器
    try:
        from mfgbrain.evaluation.langfuse_reporter import LangfuseReporter
        successes.append("langfuse_reporter 导入正常")
    except ImportError as e:
        errors.append(f"langfuse_reporter 导入失败: {e}")

    # 7. 验证 Report
    try:
        from mfgbrain.evaluation.reports import ReportRenderer
        successes.append("reports 导入正常")
    except ImportError as e:
        errors.append(f"reports 导入失败: {e}")

    print("=" * 50)
    print("  新评估模块验证结果")
    print("=" * 50)
    for s in successes:
        print(f"  ✅ {s}")
    for e in errors:
        print(f"  ❌ {e}")
    print("=" * 50)
    if errors:
        print(f"  共 {len(errors)} 个错误，{len(successes)} 个成功")
    else:
        print(f"  🎉 全部 {len(successes)} 项验证通过！")
    print("=" * 50)


if __name__ == "__main__":
    main()
