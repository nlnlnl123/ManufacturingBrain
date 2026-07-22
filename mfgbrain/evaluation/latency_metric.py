"""LatencyBudgetMetric — 评估端到端延迟是否符合预算

纯规则指标，不需要 LLM-as-a-Judge。
从 test_case.metadata["latency_ms"] 读取各阶段耗时，
与 metadata["latency_limits_ms"] 比较。

归因拆分（核心设计）：
  端到端延迟 = Agent 推理耗时 + 工具/基础设施执行耗时。
  预算只考核 **Agent 侧** 耗时，不惩罚 MCP/DB/网络等基础设施抖动：
    - ttft / first_tool 天然属于 Agent 侧（首 token、首工具前的推理）
    - total 阶段改用 agent_reasoning_ms（= total_ms - tool_exec_ms）计分，
      tool_exec_ms 仅作透明展示，不参与惩罚。
  agent_reasoning_ms 缺失时退化为 total_ms，保持向后兼容。

衰减评分（替代二值 pass/fail）：
  phase_score = max(0, 1 - 2*max(0, actual - limit) / limit)
  - 刚好卡线   → 1.0
  - 超限 25%   → 0.5
  - 超限 50%+  → 0.0

阶段权重（默认）：
  - TTFT: 25%
  - First Tool: 25%
  - Agent 推理 Total: 50%

clarify 场景 first_tool limit=0 时该阶段不计入，
权重自动重分配为 TTFT 33.3% / Agent 推理 Total 66.7%。

非适用场景（缺少 latency metadata）返回 sentinel -1.0。
"""

from __future__ import annotations

from typing import ClassVar, Dict, List, Tuple

from deepeval.test_case import LLMTestCase

from .base_metric import BaseMfgMetric
from .utils_metric import get_test_case_metadata


# ── 默认阶段权重 ──────────────────────────────────────────────────
DEFAULT_PHASE_WEIGHTS: Dict[str, float] = {
    "ttft": 0.25,
    "first_tool": 0.25,
    "total": 0.50,
}


def _decay_score(actual_ms: float, limit_ms: float, slope_ns: int = 0) -> float:
    """衰减评分。

    Args:
        slope_ns: 用于 total 阶段的宽斜率（毫秒跌幅），即溢出 slope_ns ms 后归零。
                  为 0 时使用旧陡曲线 (2*overflow/limit)。
    """
    if actual_ms <= limit_ms:
        return 1.0
    overflow = actual_ms - limit_ms
    if slope_ns > 0:
        # 温柔曲线：溢出 slope_ns 后才归零
        return max(0.0, 1.0 - overflow / slope_ns)
    # 陡峭曲线：溢出 limit 的 50% 后归零
    return max(0.0, 1.0 - 2.0 * (overflow / limit_ms))


# 学术来源：DeepEval LatencyMetric + E2E/TTFT 延迟（Survey §3.1.3）
class LatencyBudgetMetric(BaseMfgMetric):
    """评估端到端延迟是否符合预算 — 衰减评分"""

    APPLICABLE_SCENARIOS: ClassVar[set] = set()

    def __init__(self, threshold: float = 1.0, **kwargs):
        kwargs.setdefault('model', None)
        super().__init__(threshold=threshold, **kwargs)

    @property
    def __name__(self):
        return "Latency Budget"

    def _evaluate(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        metadata = get_test_case_metadata(test_case)
        latency = metadata.get("latency_ms")
        limits = metadata.get("latency_limits_ms")

        if not latency or not limits:
            self.score = -1.0
            self.reason = "缺少 latency_ms 或 latency_limits_ms metadata"
            self.score_breakdown = {}
            self.success = True
            return -1.0

        ttft_limit = limits.get("ttft", 3000)
        first_tool_limit = limits.get("first_tool", 10000)
        total_limit = limits.get("total", 45000)

        phases: List[Tuple[str, float, float, float, float]] = []

        # TTFT
        ttft_ms = latency.get("ttft_ms", 0)
        ttft_score = _decay_score(ttft_ms, ttft_limit)
        phases.append(("ttft", ttft_ms, ttft_limit, ttft_score, DEFAULT_PHASE_WEIGHTS["ttft"]))

        # First tool（仅在 limit > 0 时计入）
        first_tool_ms = latency.get("first_tool_ms", 0)
        if first_tool_limit > 0:
            first_tool_score = _decay_score(first_tool_ms, first_tool_limit)
            phases.append(("first_tool", first_tool_ms, first_tool_limit, first_tool_score, DEFAULT_PHASE_WEIGHTS["first_tool"]))

        # Total — 归因拆分：只考核 Agent 推理耗时，排除工具/基础设施执行耗时
        total_ms = latency.get("total_ms", 0)
        tool_exec_ms = latency.get("tool_exec_ms", 0)
        agent_reasoning_ms = latency.get("agent_reasoning_ms")
        if agent_reasoning_ms is None:
            # 旧数据无拆分字段，退化为全量总耗时（保持向后兼容）
            agent_reasoning_ms = total_ms
        total_score = _decay_score(agent_reasoning_ms, total_limit, slope_ns=30000)
        phases.append(("agent_reasoning", agent_reasoning_ms, total_limit, total_score, DEFAULT_PHASE_WEIGHTS["total"]))

        # 归一化权重（first_tool 不计时重新分配）
        total_weight = sum(p[4] for p in phases)
        score = sum(p[3] * (p[4] / total_weight) for p in phases)

        # 构建详情
        self.score = score
        self.reason = "; ".join(
            f"{name}: {ms/1000:.1f}s → {s:.2f} (limit {limit/1000:.1f}s)"
            for name, ms, limit, s, _ in phases
        )
        breakdown = {}
        for name, ms, limit, s, w in phases:
            breakdown[f"{name}_ms"] = ms
            breakdown[f"{name}_score"] = s
            breakdown[f"{name}_limit"] = limit
            breakdown[f"{name}_weight"] = w / total_weight
        # 透明展示端到端全量与工具执行占比（不计入惩罚，仅供诊断）
        breakdown["total_ms"] = total_ms
        breakdown["tool_exec_ms"] = tool_exec_ms
        breakdown["tool_exec_ratio"] = round(tool_exec_ms / total_ms, 3) if total_ms > 0 else 0.0

        # 瓶颈归因：哪个阶段超限最多（仅基于 Agent 侧计分阶段）
        bottleneck_phase = ""
        bottleneck_overflow = 0.0
        for name, ms, limit, s, _ in phases:
            if ms > limit:
                overflow_ratio = (ms - limit) / limit
                if overflow_ratio > bottleneck_overflow:
                    bottleneck_overflow = overflow_ratio
                    bottleneck_phase = name

        if bottleneck_phase:
            # 超限阶段耗时占 Agent 推理耗时比例
            bottleneck_ms = next(ms for n, ms, limit, s, _ in phases if n == bottleneck_phase)
            bottleneck_ratio = bottleneck_ms / agent_reasoning_ms if agent_reasoning_ms > 0 else 0.0
            breakdown["bottleneck_phase"] = bottleneck_phase
            breakdown["bottleneck_ratio"] = round(bottleneck_ratio, 3)
            breakdown["bottleneck_overflow_ratio"] = round(bottleneck_overflow, 3)
            self.reason += f"; 瓶颈: {bottleneck_phase} (Agent侧超限{bottleneck_overflow:.0%}, 占Agent推理{bottleneck_ratio:.0%})"
        else:
            breakdown["bottleneck_phase"] = ""
            breakdown["bottleneck_ratio"] = 0.0

        self.score_breakdown = breakdown
        self.success = self.is_successful()
        return score
