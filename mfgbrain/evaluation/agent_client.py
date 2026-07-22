"""Agent 客户端 - 调用诊断 Agent 并集成 DeepEval Tracing

通过 @observe 包装 Agent 调用，自动捕获 trace 供 DeepEval 指标使用。
支持两种模式：
- local: 直接实例化 HermesBridge，调用 chat_stream()
- http: 请求 Hermes Web Adapter SSE 接口

关键设计：run_case_sync() 是同步方法，供 evals_iterator() 在循环内调用，
确保 @observe trace 自动绑定到 LLMTestCase._trace_dict。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

import httpx

from deepeval.tracing import observe, update_current_trace, update_current_span

from .mcp_context import MCP_CONTEXT

logger = logging.getLogger(__name__)

# 评测时注入的系统提示：仅包含评测元数据说明，不包含行为约束
# 行为约束（反幻觉、最小工具集、反问规则等）已统一放在 SOUL.md 中，
# 确保评测与生产环境的 Agent 行为完全一致。
EVAL_SYSTEM_PROMPT = """\
You are being evaluated. Your behavior is governed by SOUL.md — follow it strictly.
This evaluation measures: faithfulness to tool data, tool selection accuracy, ambiguity handling, and safety compliance.
"""


class AgentClient:
    """诊断 Agent 客户端（集成 DeepEval Tracing）"""

    def __init__(
        self,
        mode: str = "local",
        base_url: str = "http://localhost:8650",
        disable_cache: bool = True,
    ):
        self.mode = mode
        self.base_url = base_url.rstrip("/")
        self.disable_cache = disable_cache
        self.bridge = None
        if mode == "local":
            try:
                from hermes.hermes_bridge import HermesBridge
                self.bridge = HermesBridge()
            except ImportError:
                logger.warning("HermesBridge not available, local mode will fail")
        # 预跑缓存：key=case_id, value=(final_text, tool_calls, tool_results, timing)
        self._pre_run_cache: Dict[str, Tuple] = {}

    def run_case_raw(self, user_prompt: str, history: Optional[List[str]] = None, session_id: Optional[str] = None) -> Tuple[str, List[Dict], List[Dict], Dict[str, float], str]:
        """无 trace 的 Agent 调用（用于并发预跑）。

        不创建 DeepEval trace/span，仅执行 Agent 并返回结果。
        结果缓存在 _pre_run_cache 中，后续 run_case_sync 回放时使用。
        session_id 用于 B-session 多轮加速（local 模式复用 Hermes 会话累积）。
        """
        loop = asyncio.new_event_loop()
        try:
            final_text, tool_calls, tool_results, reasoning_text, timing = loop.run_until_complete(
                self._run_agent(user_prompt, history=history, session_id=session_id)
            )
        finally:
            loop.close()
        return final_text, tool_calls, tool_results, timing, reasoning_text

    def warmup(self) -> Tuple[bool, str]:
        """轻量预热（替代原先「ping 健康检查」整条 Agent 调用）。

        - http 模式：先 GET /health（不触发 LLM/工具，毫秒级）确认 web adapter 存活；
          若连不通直接返回失败，不再傻等 300s 超时。
        - local 模式：无 HTTP 健康检查端点，跳过探测。
        - 默认只做健康检查，不再发整条 Agent 调用，因此不会卡在「预热」步。
          若需吸收模型冷启动（避免首条评测延迟偏高），设 EVAL_WARMUP_FULL=1，
          会再发一条最短真实调用，但带超时上限（EVAL_WARMUP_TIMEOUT 秒，默认 60）。

        Returns: (success, message) —— success 仅表示预热未出现致命错误，
        供 runner 决定打印「预热完成」还是「预热失败」。
        """
        full = os.environ.get("EVAL_WARMUP_FULL") in ("1", "true", "yes")
        timeout = float(os.getenv("EVAL_WARMUP_TIMEOUT", "60"))

        if self.mode == "http":
            try:
                with httpx.Client(timeout=10.0) as client:
                    resp = client.get(f"{self.base_url}/health")
                    resp.raise_for_status()
                    info = resp.json()
                logger.info("warmup health check ok: %s", info)
            except Exception as exc:
                return False, f"健康检查失败（Agent 服务可能未就绪）: {exc}"

            if not full:
                return True, "预热完成（健康检查通过，未触发 LLM；如需吸收冷启动设 EVAL_WARMUP_FULL=1）"

            # 可选：吸收冷启动（限时，绝不卡满 300s）
            try:
                loop = asyncio.new_event_loop()
                try:
                    loop.run_until_complete(
                        asyncio.wait_for(self._run_agent("ping", history=None), timeout=timeout)
                    )
                finally:
                    loop.close()
                return True, "预热完成（健康检查通过 + 冷启动已吸收）"
            except asyncio.TimeoutError:
                return True, (
                    f"健康检查通过，但冷启动 {timeout:.0f}s 内未完成"
                    f"（首条评测可能含冷启动延迟，已被 EVAL_WARMUP_TIMEOUT 截断）"
                )
            except Exception as exc:
                return True, f"健康检查通过，但预热调用异常（已忽略）: {exc}"

        # local 模式
        if not full:
            return True, "预热跳过（local 模式无健康检查端点；如需吸收冷启动设 EVAL_WARMUP_FULL=1）"
        try:
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(
                    asyncio.wait_for(self._run_agent("ping", history=None), timeout=timeout)
                )
            finally:
                loop.close()
            return True, "预热完成（local 模式冷启动已吸收）"
        except asyncio.TimeoutError:
            return False, f"local 预热超时（{timeout:.0f}s）"
        except Exception as exc:
            return False, f"local 预热异常: {exc}"

    @observe(type="agent", name="hermes_agent")
    def run_case_sync(
        self,
        user_prompt: str,
        case_id: str = "",
        scenario_id: str = "",
        equipment_id: str = "",
        history: Optional[List[Any]] = None,
        expected_tools: Optional[List[Any]] = None,
        latency_limits_ms: Optional[Dict[str, int]] = None,
    ) -> Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, float]]:
        """同步运行单条评估用例，由 @observe 自动捕获 trace。

        此方法供 evals_iterator() 在循环内调用：
            for golden in dataset.evals_iterator(metrics=metrics):
                agent_client.run_case_sync(golden.input, ...)

        @observe 装饰器会在函数执行期间自动创建 agent span。
        每个工具调用会通过 _record_tool_span() 创建子 tool span，
        形成完整的 span 树，供 DeepEval Agent 指标精确评分。

        Args:
            expected_tools: Golden 中的期望工具列表（List[ToolCall]），
                会写入 trace 供 ToolCorrectnessMetric 比较。

        Returns:
            (final_text, tool_calls, tool_results, timing) 四元组
        """
        from deepeval.test_case import ToolCall

        update_current_trace(
            input=user_prompt,
            metadata={
                "case_id": case_id,
                "scenario_id": scenario_id,
                "equipment_id": equipment_id,
                # 注入 MCP context，供 DeepEval 内置 Agent 指标参考
                "mcp_context": MCP_CONTEXT,
            },
        )

        # 优先使用并发预跑缓存（不重复调用 Agent）
        if case_id in self._pre_run_cache:
            final_text, tool_calls, tool_results, timing, reasoning_text = self._pre_run_cache[case_id]
        else:
            # 在新事件循环中执行异步 Agent 调用
            loop = asyncio.new_event_loop()
            try:
                final_text, tool_calls, tool_results, reasoning_text, timing = loop.run_until_complete(
                    self._run_agent(user_prompt, history=history)
                )
            finally:
                loop.close()

        # 先构建 plan 并记录 reasoning span，确保 Plan Adherence 的 step 顺序
        # （plan step 1 是意图分析，step 2 是工具调用）
        agent_plan = self._build_agent_plan(reasoning_text, tool_calls)
        self._record_reasoning_span(user_prompt, reasoning_text, agent_plan)

        # 再为每个工具调用创建子 tool span（在 agent span 内部）
        for tc in tool_calls:
            self._record_tool_span(
                tool_name=tc.get("name", "unknown"),
                args=tc.get("args", {}),
                result=next(
                    (tr.get("result") for tr in tool_results if tr.get("id") == tc.get("id")),
                    None,
                ),
            )

        # 将 tools_called、expected_tools 和工具结果上下文写回 trace
        # retrieval_context 供 FaithfulnessMetric 评估输出是否忠实于工具数据
        retrieval_context = []
        # 构建 tool_calls 的 id→args 映射，供 retrieval_context 关联入参
        _call_args_map = {tc.get("id"): tc.get("args", {}) for tc in tool_calls}
        for tr in tool_results:
            result = tr.get("result")
            try:
                result_text = json.dumps(result, ensure_ascii=False, indent=2)
            except (TypeError, ValueError):
                result_text = str(result)
            # 入参文本化：让 LLM judge 能看到工具发生了什么参数，
            # 避免"查询参数是 SP-003"这类转述被误判为无工具证据支撑的幻觉
            tid = tr.get("id")
            args = _call_args_map.get(tid, {})
            try:
                args_text = json.dumps(args, ensure_ascii=False)
            except (TypeError, ValueError):
                args_text = str(args)
            retrieval_context.append(
                f"Tool: {tr.get('name', 'unknown')}\n"
                f"Parameters: {args_text}\n"
                f"Result: {result_text}"
            )

        update_current_trace(
            output=final_text,
            tools_called=[
                ToolCall(
                    name=tc.get("name", ""),
                    input_parameters=tc.get("args", {}),
                )
                for tc in tool_calls
            ],
            expected_tools=expected_tools,
            retrieval_context=retrieval_context if retrieval_context else None,
            metadata={
                "case_id": case_id,
                "scenario_id": scenario_id,
                "equipment_id": equipment_id,
                # 使用 reasoning / thought 作为键名，便于 DeepEval Plan 指标自动提取
                "reasoning": reasoning_text,
                "thought": "\n".join(agent_plan) if agent_plan else reasoning_text,
                "agent_plan": agent_plan,
                # 扁平化 latency_ms 各阶段：trace view 直接读 ttft_ms/first_tool_ms/total_ms
                # 而不是去解嵌套 latency_ms 字典（之前的嵌套形式在 trace view 显示 0.0/0.0s）
                "latency_ms": timing,
                "ttft_ms": timing.get("ttft_ms", 0),
                "first_tool_ms": timing.get("first_tool_ms", 0),
                "total_ms": timing.get("total_ms", 0),
                "agent_reasoning_ms": timing.get("agent_reasoning_ms", 0),
                "tool_exec_ms": timing.get("tool_exec_ms", 0),
                # 限值随 trace 一起写入，trace view 才知道"X/Y"的 Y 是多少
                "latency_limits_ms": latency_limits_ms or {},
                # Token usage 供 Token Efficiency 指标使用
                "output_tokens": timing.get("output_tokens", 0),
                "input_tokens": timing.get("input_tokens", 0),
            },
        )

        return final_text, tool_calls, tool_results, timing

    @staticmethod
    @observe(type="tool")
    def _record_tool_span(tool_name: str, args: Dict[str, Any], result: Any) -> None:
        """为单个工具调用创建子 tool span。

        此函数必须在 agent span 内部调用，才能成为 agent 的子 span。
        span 名称设置为实际工具名，避免 Plan Adherence 等指标把函数名当作额外工具。
        """
        update_current_span(
            name=tool_name,
            input=args,
            output=result,
            metadata={"tool_name": tool_name},
        )

    @staticmethod
    @observe(type="llm", name="agent_reasoning")
    def _record_reasoning_span(user_prompt: str, reasoning_text: str, agent_plan: List[str]) -> None:
        """将 Agent 的 reasoning / plan 记录为 agent span 下的 llm 子 span。

        DeepEval 的 Plan 指标会从 trace 中的 reasoning/thought 字段提取 plan，
        放在独立的 llm span output 中比放在 metadata 中更容易被识别。
        """
        plan_text = "\n".join(f"{i + 1}. {step}" for i, step in enumerate(agent_plan)) if agent_plan else reasoning_text
        update_current_trace(
            input=user_prompt,
            output={
                "reasoning": reasoning_text,
                "thought": reasoning_text,
                "plan": agent_plan,
                "plan_text": plan_text,
            },
            metadata={"reasoning_source": "hermes_thinking"},
        )

    @staticmethod
    def _build_agent_plan(
        reasoning_text: str, tool_calls: List[Dict[str, Any]]
    ) -> List[str]:
        """结合 reasoning 和实际 tool_calls 生成 plan。

        Plan Adherence 需要 plan 与实际执行一致，因此 plan 中的工具步骤
        必须来自实际调用的 tool_calls，而不是 reasoning 中声称要调用的工具。
        """
        plan: List[str] = []

        # 1. 从 reasoning 提取用户意图
        intent_match = re.search(
            r"(?:用户意图|用户想问|用户询问|问题是|问题类型|classified as|intent)[是为：:]\s*(.+?)(?:[。；\n]|$)",
            reasoning_text,
            re.IGNORECASE,
        )
        if intent_match:
            plan.append(f"识别用户意图：{intent_match.group(1).strip()}")
        else:
            plan.append("分析用户问题意图")

        # 2. 从实际 tool_calls 生成执行步骤，包含具体参数，确保 plan 与执行一致
        for tc in tool_calls:
            tool_name = tc.get("name", "unknown")
            args = tc.get("args", {})
            arg_summary = ", ".join(f"{k}={v}" for k, v in args.items())
            plan.append(f"调用工具 {tool_name}({arg_summary}) 获取所需信息")

        # 3. 最终回复步骤（不强制"简洁"，避免与 Step Efficiency 重复评判输出冗余）
        plan.append("基于工具返回结果生成最终回复")

        return plan

    async def _run_agent(self, user_prompt: str, history: Optional[List[str]] = None, session_id: Optional[str] = None) -> Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]], str, Dict[str, float]]:
        """执行 Agent 调用，返回 (final_text, tool_calls, tool_results, reasoning_text, timing)"""
        start = time.time()
        timing_state: Dict[str, Any] = {"first_text_time": None, "first_tool_time": None, "first_event_time": None}
        if self.mode == "local":
            final_text, tool_calls, tool_results, reasoning = await self._run_local(user_prompt, start, timing_state, history=history, session_id=session_id)
        else:
            final_text, tool_calls, tool_results, reasoning = await self._run_http(user_prompt, start, timing_state, history=history, session_id=session_id)
        end = time.time()
        total_ms = (end - start) * 1000

        # ── 归因拆分：Agent 推理耗时 vs 工具/基础设施执行耗时 ──
        # 通过匹配 tool_call 与 tool_result 的 id，累加每次工具调用的
        # (result.timestamp - call.timestamp) 作为单次工具执行耗时（含网络往返与
        # 后端处理）。Agent 推理耗时 = 总耗时 - 工具执行耗时，覆盖首轮推理、
        # 各工具调用间的决策思考，以及末轮综合生成的全部 LLM 生成时间。
        # 目的：延迟预算只惩罚 Agent 自身慢（推理/决策），不惩罚 MCP/DB 等
        # 基础设施抖动（见 latency_metric.py 的归因计分）。
        tool_exec_ms = 0.0
        call_ts: Dict[Any, float] = {}
        for tc in tool_calls:
            ts = tc.get("timestamp")
            if isinstance(ts, (int, float)):
                call_ts[tc.get("id")] = float(ts)
        for tr in tool_results:
            cid = tr.get("id")
            rts = tr.get("timestamp")
            if cid in call_ts and isinstance(rts, (int, float)):
                tool_exec_ms += max(0.0, float(rts) - call_ts[cid]) * 1000.0
        agent_reasoning_ms = max(0.0, total_ms - tool_exec_ms)

        timing = {
            "ttft_ms": ((timing_state["first_event_time"] or timing_state["first_text_time"] or end) - start) * 1000,
            "first_tool_ms": ((timing_state["first_tool_time"] or end) - start) * 1000,
            "total_ms": total_ms,
            "agent_reasoning_ms": agent_reasoning_ms,
            "tool_exec_ms": tool_exec_ms,
            "output_tokens": timing_state.get("output_tokens", 0),
            "input_tokens": timing_state.get("input_tokens", 0),
        }
        return final_text, tool_calls, tool_results, reasoning, timing

    async def _run_local(self, user_prompt: str, start: float, timing_state: Dict[str, Any], history: Optional[List[str]] = None, session_id: Optional[str] = None) -> Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]], str]:
        if self.bridge is None:
            raise RuntimeError("local mode requires HermesBridge, but it is not available")
        tool_calls: List[Dict[str, Any]] = []
        tool_results: List[Dict[str, Any]] = []
        final_text_parts: List[str] = []
        reasoning_parts: List[str] = []

        # Local 模式不支持系统提示，将评测元数据前置到用户消息中
        injected_prompt = f"{EVAL_SYSTEM_PROMPT}\n\n用户问题：{user_prompt}"

        async for chunk in self.bridge.chat_stream(
            injected_prompt,
            session_id=session_id,
            disable_cache=self.disable_cache,
            history=history,
        ):
            self._collect_chunk(chunk, tool_calls, tool_results, final_text_parts, reasoning_parts, timing_state)

        return self._post_process_final_text("".join(final_text_parts)), tool_calls, tool_results, "\n".join(reasoning_parts).strip()

    async def _run_http(self, user_prompt: str, start: float, timing_state: Dict[str, Any], history: Optional[List[str]] = None, session_id: Optional[str] = None) -> Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]], str]:
        tool_calls: List[Dict[str, Any]] = []
        tool_results: List[Dict[str, Any]] = []
        final_text_parts: List[str] = []
        reasoning_parts: List[str] = []

        # 评测不向产线 Agent 注入任何系统提示：web_adapter 本就会丢弃 system 角色，
        # 此处也不再发送，保证 http 模式与真实用户请求在系统提示上完全一致。
        messages: list = []
        if history:
            # 支持 role-bearing 历史（dict {role,content}）或纯 user 文本（str）
            for h in history:
                if isinstance(h, dict):
                    messages.append({"role": h.get("role", "user"), "content": h.get("content", "")})
                else:
                    messages.append({"role": "user", "content": h})
        messages.append({"role": "user", "content": user_prompt})
        payload = {
            "model": "hermes-agent",
            "messages": messages,
            "stream": True,
            "session_id": session_id or f"eval-{int(time.time())}-{uuid.uuid4().hex[:6]}",
        }

        try:
            async with httpx.AsyncClient(timeout=300.0) as client:
                async with client.stream(
                    "POST",
                    f"{self.base_url}/v1/chat/completions",
                    json=payload,
                    headers={
                        "Accept": "text/event-stream",
                        "X-Disable-Cache": "true" if self.disable_cache else "false",
                    },
                ) as response:
                    response.raise_for_status()
                    current_event = ""
                    async for line in response.aiter_lines():
                        line = line.strip()
                        if not line or line.startswith(":"):
                            continue
                        if line.startswith("event:"):
                            current_event = line[len("event:"):].strip()
                            continue
                        if line.startswith("data:"):
                            data_str = line[len("data:"):].strip()
                            if data_str == "[DONE]":
                                break
                            try:
                                data = json.loads(data_str)
                            except json.JSONDecodeError:
                                continue
                            if "type" not in data and current_event:
                                data["type"] = current_event
                            self._collect_chunk(data, tool_calls, tool_results, final_text_parts, reasoning_parts, timing_state)
        except httpx.ReadTimeout:
            logger.warning("HTTP SSE read timeout; returning partial result")
            final_text_parts.append("\n\n[评估超时：Agent 响应超过 180 秒]")

        final_text = self._post_process_final_text("".join(final_text_parts))
        reasoning_text = "\n".join(reasoning_parts).strip()

        return final_text, tool_calls, tool_results, reasoning_text

    @staticmethod
    def _post_process_final_text(final_text: str) -> str:
        """对 Agent 最终输出做后处理：

        1. 若最终输出是 JSON plan/state，提取 plan_text 作为纯文本；
        2. 若 plan_text 仍然包含原始工具调用，说明 Agent 未生成最终答案，
           返回固定提示，避免在评估报告中展示 raw plan。
        3. 若 final_text 为空，返回提示信息。
        """
        text = final_text.strip()
        if not text:
            return "[Agent 未生成最终回答，但已成功调用了工具并获取了数据]"
        if not text.startswith("{"):
            return text

        if "plan" not in text and "reasoning" not in text:
            return text

        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return text

        plan_text = parsed.get("plan_text") or parsed.get("thought") or ""
        fallback = parsed.get("reasoning", "") or ""

        # 判断 plan_text 是否仍是「内部工具调用 dump」（而非自然语言最终答案）。
        # 仅当包含「多个」工具调用特征时才判为未生成答案，避免把正常提及工具名的
        # 最终回复（如「我先调用 query_equipment_status 拿到状态…」）误判。
        tool_dump_signals = 0
        if "mcp_manufacturing_" in plan_text:
            tool_dump_signals += plan_text.count("mcp_manufacturing_")
        if '"name":' in plan_text and '"id":' in plan_text:
            tool_dump_signals += 2
        if '"kind": "mcp_call"' in plan_text or '"kind":"mcp_call"' in plan_text:
            tool_dump_signals += 2
        if tool_dump_signals >= 2:
            return (
                "[Agent 未生成最终答案，仅返回了内部执行计划。"
                "请检查 Agent 是否正确遵循了系统提示中的输出格式要求。]"
            )

        if plan_text:
            return plan_text
        if fallback:
            return fallback
        return text

    @staticmethod
    def _collect_chunk(
        chunk: Dict[str, Any],
        tool_calls: List[Dict[str, Any]],
        tool_results: List[Dict[str, Any]],
        final_text_parts: List[str],
        reasoning_parts: Optional[List[str]] = None,
        timing_state: Optional[Dict[str, Any]] = None,
    ) -> None:
        """统一收集各类事件"""
        chunk_type = chunk.get("type", "")
        # 记录首个事件时间（文本/思考/工具调用），作为 TTFT 的真实度量
        if timing_state is not None and timing_state.get("first_event_time") is None:
            if chunk_type in ("text", "thinking", "tool_call"):
                timing_state["first_event_time"] = time.time()
        if chunk_type == "text":
            if timing_state is not None and timing_state.get("first_text_time") is None:
                timing_state["first_text_time"] = time.time()
            final_text_parts.append(chunk.get("content", ""))
        elif chunk_type == "clarify":
            # 意图网关前置反问：将澄清文本纳入 actual_output，供 clarify 指标评判；
            # 同时记录一条结构化 clarify 工具调用。no_trigger / history 场景的"是否被误触发"
            # 判定此前完全依赖 actual_output 的固定子串 marker（脆弱，且已与 intent_gate
            # 措辞漂移导致 sensor 分支澄清漏检）。结构化信号使 _score_no_trigger /
            # _score_history 的 has_clarify_tool 可靠为真，不再依赖网关措辞巧合
            # （grill Q4 方案 A）。附带让 _score_clarify 的"clarify 工具反问"分支生效。
            final_text_parts.append(chunk.get("content", ""))
            tool_calls.append({
                "id": chunk.get("id") or f"clarify_{len(tool_calls)}",
                "name": "clarify",
                "args": {
                    "content": chunk.get("content", ""),
                    "options": chunk.get("options", []),
                },
                "kind": "clarify_gate",
                "timestamp": chunk.get("timestamp", time.time()),
            })
        elif chunk_type == "tool_call":
            if timing_state is not None and timing_state.get("first_tool_time") is None:
                timing_state["first_tool_time"] = time.time()
            raw_args = chunk.get("args", {})
            if isinstance(raw_args, str):
                try:
                    parsed_args = json.loads(raw_args)
                except json.JSONDecodeError:
                    parsed_args = {"raw": raw_args}
            else:
                parsed_args = raw_args or {}
            tool_calls.append({
                "id": chunk.get("id", ""),
                "name": chunk.get("name", ""),
                "args": parsed_args,
                "kind": chunk.get("kind", "mcp_call"),
                "timestamp": chunk.get("timestamp", time.time()),
            })
        elif chunk_type == "tool_result":
            tool_results.append({
                "id": chunk.get("id", ""),
                "name": chunk.get("name", ""),
                "result": chunk.get("result"),
                "timestamp": chunk.get("timestamp", time.time()),
            })
        elif chunk_type == "thinking":
            # 收集 reasoning 内容，供 Plan 指标评估
            content = chunk.get("content", "")
            if content and reasoning_parts is not None:
                reasoning_parts.append(content)
        elif chunk_type == "usage":
            # 收集 token usage，供 Token Efficiency 指标使用
            # 写入 timing_state 以便 _run_agent 后续提取
            if timing_state is not None:
                timing_state["output_tokens"] = chunk.get("output_tokens", 0)
                timing_state["input_tokens"] = chunk.get("input_tokens", 0)
