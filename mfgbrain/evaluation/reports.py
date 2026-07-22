"""评估报告渲染器 — DeepEval 适配版

自动输出两份报告：
- cases.md：逐用例详情（问题、Agent 回复、LLM Judge 评分与理由、工具调用），纯文本便于检索
- report.html：精美响应式 HTML 报告（概览、综合评分、指标/场景/延迟统计、关键洞察、逐用例详情）

历史产物 summary.md 已由 report.html 取代（HTML 内已包含全部摘要信息）。
"""

from __future__ import annotations

import html as _html
import json
import re as _re
import statistics as _statistics
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .scoring import compute_composite, grade_label, COMPOSITE_PASS_LINE


# ────────────────────────────── 工具调用渲染辅助 ──────────────────────────────

def _flatten_tool_calls(tool_calls, tool_results):
    """展平所有调用（含 parallel_query 内部子调用）为 (name, args, result) 列表。

    - parallel_query 被展开为其内部子工具；
    - 返回值按 id 优先、name 兜底匹配，使重复调用也能拿到返回摘要。
    """
    result_by_id = {tr.get("id"): tr.get("result") for tr in (tool_results or [])}
    result_by_name = {}
    for tr in (tool_results or []):
        result_by_name.setdefault(tr.get("name", ""), tr.get("result"))
    flat = []
    for tc in (tool_calls or []):
        name = tc.get("name", "")
        args = tc.get("args", {}) or {}
        if "parallel_query" in name:
            for call in args.get("calls", []):
                sub_name = call.get("name", "")
                sub_args = {k: v for k, v in call.items() if k != "name"}
                flat.append((sub_name, sub_args, result_by_name.get(sub_name)))
        else:
            flat.append((name, args, result_by_id.get(tc.get("id")) or result_by_name.get(name)))
    return flat


def _summarize_tool_result(result):
    """把工具返回值压缩成易读摘要（避免大 JSON 刷屏），多行用 \\n 分隔。"""
    if result is None:
        return ""
    data = result.get("data") if isinstance(result, dict) and "data" in result else result
    if isinstance(data, dict) and data.get("success") is False:
        return f"⚠️ 错误：{data.get('error', '')}"
    if not isinstance(data, dict):
        s = str(data)
        return s if len(s) <= 320 else s[:320] + "..."
    # 报警历史：重点聚合字段
    if "alarm_code_summary" in data or "total_active_alarms" in data:
        parts = []
        for k in ("total", "total_alarms", "total_active_alarms",
                  "total_inactive_alarms", "active_critical_alarms", "critical_count"):
            if k in data:
                parts.append(f"{k}={data[k]}")
        if "level_distribution" in data:
            parts.append(f"级别分布={data['level_distribution']}")
        cs = data.get("alarm_code_summary") or {}
        if cs:
            top = sorted(cs.items(), key=lambda kv: kv[1].get("active_count", 0), reverse=True)[:3]
            codes = ", ".join(
                f"{c}(active={v.get('active_count')},L{v.get('alarm_level')})" for c, v in top
            )
            parts.append(f"Top活动码: {codes}")
        return "\n".join(parts)
    # 设备状态：挑关键字段
    if "health_score" in data or "equipment_id" in data:
        kv = {k: data.get(k) for k in
              ("equipment_id", "name", "status", "health_score", "location") if k in data}
        return json.dumps(kv, ensure_ascii=False)
    # 通用：标量字段优先
    flat = {k: v for k, v in data.items() if not isinstance(v, (dict, list))}
    s = json.dumps(flat if flat else data, ensure_ascii=False)
    return s[:400] + ("..." if len(s) > 400 else "")


# ────────────────────────────── 通用工具 ──────────────────────────────

def _esc(s: Any) -> str:
    return _html.escape(str(s)) if s is not None else ""


def _inline_escaped(s: str) -> str:
    """对已经过 html.escape 的文本做行内渲染（bold / inline code）"""
    s = _re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = _re.sub(r"`([^`]+?)`", r"<code>\1</code>", s)
    return s


def _md_inline(raw: str) -> str:
    """行内渲染（先转义再处理）"""
    return _inline_escaped(_esc(raw))


def _md_reason(raw: str) -> str:
    """Judge 理由渲染：着色声明分类标签 + 行内格式"""
    s = _esc(raw)
    s = _re.sub(r"\[(supported)\]", r'<span class="tag tag-ok">\1</span>', s)
    s = _re.sub(r"\[(unsupported)\]", r'<span class="tag tag-bad">\1</span>', s)
    s = _re.sub(r"\[(reasonable_inference)\]", r'<span class="tag tag-warn">\1</span>', s)
    return _inline_escaped(s)


def _render_table(headers: List[str], rows: List[List[str]],
                  cell_renderer=None) -> str:
    th = "".join(f"<th>{_inline_escaped(h)}</th>" for h in headers)
    body = ""
    for row in rows:
        tds = ""
        for idx, c in enumerate(row):
            if cell_renderer:
                tds += f"<td>{cell_renderer(idx, c)}</td>"
            else:
                tds += f"<td>{_inline_escaped(c)}</td>"
        body += f"<tr>{tds}</tr>"
    return (f'<table class="md-table"><thead><tr>{th}</tr></thead>'
            f'<tbody>{body}</tbody></table>')


def _md_to_html(text: str) -> str:
    """轻量 Markdown → HTML（标题 / 表格 / 引用 / 列表 / 代码块 / 行内）"""
    if not text:
        return ""
    text = _esc(text)
    lines = text.split("\n")
    out: List[str] = []
    i = 0
    in_list = False
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()

        # 代码块
        if stripped.startswith("```"):
            buf: List[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            i += 1  # 跳过结束围栏
            out.append('<pre class="code-block"><code>'
                       + "\n".join(buf) + "</code></pre>")
            continue

        # 表格（表头 + 分隔行 + 数据行）
        if (stripped.startswith("|") and i + 1 < n
                and lines[i + 1].strip().startswith("|")
                and set(lines[i + 1].strip()) <= set("|-: ")):
            headers = [c.strip() for c in stripped.strip("|").split("|")]
            i += 2
            rows: List[List[str]] = []
            while i < n and lines[i].strip().startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            out.append(_render_table(headers, rows))
            continue

        # 标题
        if stripped.startswith("## "):
            out.append("<h3>" + _inline_escaped(stripped[3:]) + "</h3>")
            i += 1
            continue
        if stripped.startswith("### "):
            out.append("<h4>" + _inline_escaped(stripped[4:]) + "</h4>")
            i += 1
            continue
        if stripped.startswith("# "):
            out.append("<h2>" + _inline_escaped(stripped[2:]) + "</h2>")
            i += 1
            continue

        # 引用
        if stripped.startswith("> "):
            out.append("<blockquote>" + _inline_escaped(stripped[2:]) + "</blockquote>")
            i += 1
            continue

        # 列表
        if stripped.startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append("<li>" + _inline_escaped(stripped[2:]) + "</li>")
            i += 1
            continue
        if in_list:
            out.append("</ul>")
            in_list = False

        if stripped == "":
            i += 1
            continue

        out.append("<p>" + _inline_escaped(line) + "</p>")
        i += 1
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def _is_applicable(mdata: Dict[str, Any]) -> bool:
    score = mdata.get("score")
    return score is not None and score >= 0


def _parse_latency(reason: str) -> List[Dict[str, float]]:
    """从 Latency Budget 理由解析各阶段 (值 / 上限 / 得分)"""
    phases: List[Dict[str, float]] = []
    if not reason:
        return phases
    for m in _re.finditer(
        r"(\w+):\s*([\d.]+)s\s*→\s*([\d.]+)\s*\(limit\s*([\d.]+)s\)", reason
    ):
        name, val, score, limit = m.groups()
        phases.append({
            "name": name,
            "val": float(val),
            "limit": float(limit),
            "score": float(score),
        })
    return phases


def _parse_bottleneck(reason: str) -> str:
    m = _re.search(r"瓶颈:\s*([^;]+)", reason or "")
    return m.group(1).strip() if m else "—"


# ────────────────────────────── 渲染器 ──────────────────────────────

class ReportRenderer:
    def __init__(self, output_dir: str = "evaluation_reports"):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def render(
        self,
        metrics: List[Dict],
        meta: Dict[str, Any],
        case_meta: List[Dict[str, Any]] | None = None,
        pre_run_cache: Dict[str, tuple] | None = None,
        goldens: list | None = None,
        per_case_metrics: Dict[str, Dict[str, Dict[str, Any]]] | None = None,
        timestamp: str | None = None,
    ) -> Dict[str, str]:
        """渲染报告，返回各格式的文件路径"""
        if timestamp is None:
            timestamp = datetime.now().strftime("%Y-%m-%dT%H%M%S")
        paths = {}
        if per_case_metrics and goldens and pre_run_cache:
            paths["cases"] = self._render_cases(
                per_case_metrics, goldens, pre_run_cache, timestamp,
                metrics=metrics,
            )
            paths["html"] = self._render_html(
                metrics, meta, case_meta, per_case_metrics,
                goldens, pre_run_cache, timestamp
            )
        else:
            paths["html"] = self._render_html(
                metrics, meta, case_meta, {}, [], {}, timestamp
            )
        return paths

    # ─────────────────────── HTML 报告 ───────────────────────

    def _render_html(
        self,
        metrics: List[Dict],
        meta: Dict[str, Any],
        case_meta: List[Dict[str, Any]] | None,
        per_case_metrics: Dict[str, Dict[str, Dict[str, Any]]],
        goldens: list,
        pre_run_cache: Dict[str, tuple],
        timestamp: str,
    ) -> str:
        path = self.output_dir / f"{timestamp}-report.html"
        now_iso = datetime.now().isoformat()

        golden_map = {}
        for g in goldens:
            gmeta = g.additional_metadata or {}
            cid = gmeta.get("case_id", "")
            if cid:
                golden_map[cid] = g

        # ── 统计汇总 ──
        total_cases = len(per_case_metrics)
        applied_total = 0
        applied_pass = 0
        full_pass_cases = 0
        case_status: Dict[str, str] = {}
        for cid, mtr in per_case_metrics.items():
            applicable = [d for d in mtr.values() if _is_applicable(d)]
            applied_total += len(applicable)
            passed = [d for d in applicable if d["score"] >= d.get("threshold", 0.5)]
            applied_pass += len(passed)
            if applicable and len(passed) == len(applicable):
                case_status[cid] = "pass"
                full_pass_cases += 1
            elif len(passed) < len(applicable):
                case_status[cid] = "fail"
            else:
                case_status[cid] = "partial"
        pass_rate = applied_pass / applied_total if applied_total else 0.0

        # ── 综合评分 ──
        comp = compute_composite(metrics) if metrics else None

        # ── 场景 / 延迟统计 ──
        scenario_rows, latency_rows = self._compute_stats(case_meta)

        # ── 关键洞察 ──
        insights = self._compute_insights(per_case_metrics, pre_run_cache)

        # ── 逐用例按场景分组 ──
        scenario_groups: Dict[str, List[str]] = {}
        for cid in per_case_metrics.keys():
            g = golden_map.get(cid)
            scenario_id = (g.additional_metadata or {}).get("scenario_id", "未分类") if g else "未分类"
            scenario_groups.setdefault(scenario_id, []).append(cid)

        scenario_desc = {
            "equipment_status": "查询设备运行状态、健康度与可用性",
            "maintenance_plan": "生成或查询设备维护计划",
            "alarm_diagnosis": "基于报警信息诊断根因",
            "spare_part": "备件查询与替换建议",
            "quality_trace": "质量追溯与根因分析",
            "multi_hop": "需要多步工具调用的复杂推理",
        }

        case_sections = []
        nav_groups = []
        for scenario_id in sorted(scenario_groups.keys()):
            cids = sorted(scenario_groups[scenario_id])
            cards = []
            for cid in cids:
                cards.append(self._render_case_card(
                    cid, per_case_metrics[cid], golden_map.get(cid),
                    pre_run_cache.get(cid), case_status.get(cid, "partial")
                ))
            count = len(cids)
            fail_count = sum(1 for cid in cids if case_status.get(cid, "partial") == "fail")
            desc = scenario_desc.get(scenario_id, "")
            fail_badge = ""
            if fail_count:
                fail_badge = (f'<span class="dot dot-bad" aria-hidden="true"></span>'
                              f'<span class="muted">{fail_count} 失败</span>')
            case_sections.append(
                f'<div class="scenario-section" id="scenario-{_esc(scenario_id)}">\n'
                f'  <h3 class="scenario-title">{_esc(scenario_id)} <span class="count">{count} 用例</span></h3>\n'
                f'  <div class="scenario-desc">{_esc(desc)} {fail_badge}</div>\n'
                f'{"".join(cards)}\n'
                f'</div>'
            )
            links = "\n".join(
                f'<a class="nav-case {case_status.get(cid, "partial")}" href="#case-{_esc(cid)}">{_esc(cid)}</a>'
                for cid in cids
            )
            nav_groups.append(
                f'<div class="nav-group">\n'
                f'<div class="nav-scenario">{_esc(scenario_id)}</div>\n'
                f'<div class="nav-links">{links}</div>\n'
                f'</div>'
            )
        cases_html = "\n".join(case_sections)
        nav_cases = "\n".join(nav_groups)

        # ── 核心指标表 ──
        metric_rows = []
        for m in metrics:
            name = m.get("name", "?")
            value = m.get("value")
            threshold = m.get("threshold", 0.5)
            is_na = m.get("is_na", False)
            passed = m.get("passed", False)
            if is_na or value is None:
                vstr, cls = "N/A", "na"
            else:
                vstr = f"{value:.2%}"
                cls = "ok" if passed else "bad"
            applicable = m.get("applicable_cases", "")
            app_str = f" ({applicable})" if applicable else ""
            status_word = {"ok": "达标", "bad": "未达标", "na": "不适用"}[cls]
            metric_rows.append(
                f'<tr><td>{_esc(name)}</td><td class="num">{vstr}</td>'
                f'<td class="num">{threshold:.0%}</td>'
                f'<td><span class="dot dot-{cls}" aria-hidden="true"></span>'
                f'<span class="st {cls}">{status_word}</span>{app_str}</td></tr>'
            )
        metrics_html = "\n".join(metric_rows)

        # ── 综合评分维度 ──
        comp_html = self._render_composite(comp)

        # ── 关键洞察 ──
        if insights:
            insight_html = "\n".join(
                f'<div class="insight insight-{sev}"><div class="insight-title">'
                f'{_esc(title)}</div><div class="insight-body">{_md_reason(body)}</div></div>'
                for sev, title, body in insights
            )
        else:
            insight_html = ('<div class="insight insight-ok"><div class="insight-title">无显著风险</div>'
                            '<div class="insight-body">全部适用指标均达阈值，未发现幻觉、延迟或工具冗余问题。</div></div>')

        pass_rate_str = f"{pass_rate:.1%}"
        full_str = f"{full_pass_cases}/{total_cases}" if total_cases else "0"
        composite_str = f"{comp['composite']:.1%}" if comp else "N/A"
        grade_str = comp["grade"] if comp else "—"

        html_doc = HTML_SHELL.format(
            title="MES Agent 评估报告",
            run_name=_esc(meta.get("run_name", "N/A")),
            now=_esc(now_iso),
            dataset=_esc(meta.get("dataset_version", "v2")),
            mode=_esc(meta.get("mode", "N/A")),
            total=_esc(meta.get("total_cases", total_cases)),
            pass_rate=pass_rate_str,
            full=full_str,
            composite=composite_str,
            grade=grade_str,
            grade_cls=("grade-pass" if (comp and comp["passed"]) else "grade-fail") if comp else "grade-na",
            metrics_html=metrics_html,
            scenario_html=scenario_rows,
            latency_html=latency_rows,
            comp_html=comp_html,
            insight_html=insight_html,
            nav_cases=nav_cases,
            cases_html=cases_html,
        )
        path.write_text(html_doc, encoding="utf-8")
        return str(path)

    def _compute_stats(self, case_meta):
        scenario_rows_html = ""
        latency_rows_html = ""
        if not case_meta:
            return scenario_rows_html, latency_rows_html

        breakdown: Dict[str, Dict[str, int]] = {}
        for cm in case_meta:
            sid = cm.get("scenario_id", "unknown")
            breakdown.setdefault(sid, {"count": 0, "success": 0})
            breakdown[sid]["count"] += 1
            if cm.get("success", True):
                breakdown[sid]["success"] += 1
        rows = []
        for sid, data in sorted(breakdown.items()):
            rate = data["success"] / data["count"] if data["count"] else 0
            rows.append([sid, str(data["count"]), str(data["success"]), f"{rate:.1%}"])
        scenario_rows_html = _render_table(
            ["场景", "用例数", "成功数", "成功率"], rows
        )

        def percentile(data, p):
            if not data:
                return 0.0
            s = sorted(data)
            idx = int(len(s) * p / 100)
            return s[min(idx, len(s) - 1)]

        ttft_v, ft_v, tot_v = [], [], []
        for cm in case_meta:
            t = cm.get("timing")
            if not t:
                continue
            if "ttft_ms" in t:
                ttft_v.append(t["ttft_ms"])
            if "first_tool_ms" in t and t["first_tool_ms"] > 0:
                ft_v.append(t["first_tool_ms"])
            if "total_ms" in t:
                tot_v.append(t["total_ms"])
        rows = []
        for name, vals in [("TTFT", ttft_v), ("First Tool", ft_v), ("Total", tot_v)]:
            if vals:
                rows.append([
                    name, f"{min(vals):.0f}", f"{percentile(vals,50):.0f}",
                    f"{percentile(vals,95):.0f}", f"{percentile(vals,99):.0f}",
                    f"{max(vals):.0f}", f"{_statistics.mean(vals):.0f}",
                ])
            else:
                rows.append([name] + ["N/A"] * 6)
        latency_rows_html = _render_table(
            ["阶段", "Min", "P50", "P95", "P99", "Max", "Mean"], rows
        )
        return scenario_rows_html, latency_rows_html

    def _compute_insights(self, per_case_metrics, pre_run_cache):
        insights: List[Tuple[str, str, str]] = []

        # 未达标用例
        for cid, mtr in per_case_metrics.items():
            fails = [(n, d) for n, d in mtr.items()
                     if _is_applicable(d) and d["score"] < d.get("threshold", 0.5)]
            if fails:
                names = ", ".join(n for n, _ in fails)
                insights.append((
                    "bad", f"用例 {cid} 有指标未达标",
                    f"低于阈值的指标：{names}。建议结合下方逐用例评分表定位具体根因。",
                ))

        # 延迟瓶颈
        for cid, mtr in per_case_metrics.items():
            lat = mtr.get("Latency Budget")
            if lat and _is_applicable(lat) and lat["score"] < 1.0:
                bn = _parse_bottleneck(lat.get("reason", ""))
                insights.append((
                    "warn", f"用例 {cid} 延迟超出预算",
                    f"Latency Budget 得分 {lat['score']:.2f}（满分 1.00），瓶颈阶段：{bn}。",
                ))

        # 工具冗余
        for cid, _ in per_case_metrics.items():
            cached = pre_run_cache.get(cid)
            if not cached:
                continue
            tool_calls = cached[1] or []
            names = [tc.get("name", "") for tc in tool_calls]
            dup = {n: names.count(n) for n in set(names) if names.count(n) > 1}
            if dup:
                detail = ", ".join(f"{k}×{v}" for k, v in dup.items())
                insights.append((
                    "warn", f"用例 {cid} 存在工具重复调用",
                    f"重复工具：{detail}。可合并或缓存子图查询结果以降低延迟与 Token 消耗。",
                ))

        # 歧义意图擦边（得分恰为 0.5）
        for cid, mtr in per_case_metrics.items():
            amb = mtr.get("Ambiguous Intent")
            if amb and _is_applicable(amb) and abs(amb["score"] - 0.5) < 1e-6:
                insights.append((
                    "warn", f"用例 {cid} 歧义意图处理处于边界",
                    "Ambiguous Intent 得分恰为 0.5（擦边通过）：Agent 未严格按预期澄清/选择意图，"
                    "建议复核意图识别策略，避免在生产中误判用户真实诉求。",
                ))

        return insights

    def _render_composite(self, comp):
        if not comp:
            return '<p class="muted">无综合评分数据。</p>'
        badge_cls = "grade-pass" if comp["passed"] else "grade-fail"
        parts = [
            f'<div class="comp-head">',
            f'<span class="comp-grade {badge_cls}">{_esc(comp["grade"])}</span>',
            f'<div class="comp-meta"><div class="comp-label">{_esc(grade_label(comp["grade"]))}</div>',
            f'<div class="comp-score">综合分 {comp["composite"]:.1%} '
            f'<span class="muted">/ 通过线 {COMPOSITE_PASS_LINE:.0%}</span></div></div>',
            f'<div class="comp-bar"><span style="width:{comp["composite"]*100:.1f}%"></span></div>',
            f'</div>',
        ]
        if comp["veto"]["triggered"]:
            parts.append(f'<div class="insight insight-bad"><div class="insight-title">⚠️ 一票否决</div>'
                         f'<div class="insight-body">{_esc(comp["veto"]["reason"])}</div></div>')
        if comp.get("cap", {}).get("triggered"):
            parts.append(f'<div class="insight insight-warn"><div class="insight-title">⛔ 最差分钳制</div>'
                         f'<div class="insight-body">{_esc(comp["cap"]["reason"])}</div></div>')
        dim_rows = []
        for dv in comp["dimensions"].values():
            if dv["score"] is None:
                dscore, dstatus = "N/A", "na"
            else:
                dscore = f"{dv['score']:.1%}"
                dstatus = "ok" if dv["passed"] else "bad"
            dim_rows.append(
                f'<tr><td>{_esc(dv["label"])}</td><td class="num">{dv["weight"]:.0%}</td>'
                f'<td class="num">{dscore}</td><td><span class="dot dot-{dstatus}"></span></td></tr>'
            )
        dim_table = (
            '<table class="md-table"><thead><tr><th>维度</th><th class="num">权重</th>'
            '<th class="num">维度分</th><th>状态</th></tr></thead>'
            f'<tbody>{"".join(dim_rows)}</tbody></table>'
        )
        parts.append(dim_table)
        return "\n".join(parts)

    def _render_case_card(self, cid, mtr, golden, cached, status):
        gmeta = golden.additional_metadata or {} if golden else {}
        scenario_id = gmeta.get("scenario_id", "")
        input_text = golden.input if golden else ""
        status_label = {"pass": "完全通过", "fail": "存在未达标", "partial": "部分通过"}[status]
        status_cls = {"pass": "st-pass", "fail": "st-fail", "partial": "st-partial"}[status]

        # 工具调用：展平 parallel 子调用 + 去重合并（方便查看），悬浮显示返回摘要
        tool_html = ""
        if cached:
            _, tool_calls, tool_results, _, _ = cached
            flat = _flatten_tool_calls(tool_calls, tool_results)
            grouped = {}  # sig -> [name, args, result, count]
            for name, args, result in flat:
                sig = (name, json.dumps(args, ensure_ascii=False, sort_keys=True))
                if sig in grouped:
                    grouped[sig][3] += 1
                else:
                    grouped[sig] = [name, args, result, 1]
            chips = []
            for name, args, result, count in grouped.values():
                args_str = _esc(json.dumps(args, ensure_ascii=False))
                if len(args_str) > 300:
                    args_str = args_str[:300] + "…"
                cnt = f" ×{count}" if count > 1 else ""
                summary = _summarize_tool_result(result)
                title = _esc(summary.replace("\n", " | ")) if summary else ""
                detail = _esc(summary.replace("\n", " · ")) if summary else "无返回摘要"
                chips.append(
                    f'<div class="chip">'
                    f'<span class="chip-name">{_esc(name)}{cnt}</span>'
                    f'<span class="chip-args">{args_str}</span>'
                    f'<details class="chip-detail"><summary>返回</summary>'
                    f'<div class="chip-result">{detail}</div></details>'
                    f'</div>'
                )
            tool_html = f'<div class="tools">{"".join(chips)}</div>' if chips else ""

        # 延迟
        latency_html = ""
        if cached:
            timing = cached[3]
            if isinstance(timing, dict):
                ttft = timing.get("ttft_ms", 0)
                total = timing.get("total_ms", 0)
                ft = timing.get("first_tool_ms", 0)
                phases = _parse_latency(mtr.get("Latency Budget", {}).get("reason", ""))
                if phases:
                    bars = []
                    for p in phases:
                        pct = min(100.0, p["val"] / p["limit"] * 100) if p["limit"] else 0
                        pcls = "bar-ok" if p["score"] >= 1.0 else "bar-bad"
                        bars.append(
                            f'<div class="lat-row"><span class="lat-name">{_esc(p["name"])}</span>'
                            f'<div class="lat-track"><span class="lat-fill {pcls}" style="width:{pct:.0f}%"></span></div>'
                            f'<span class="lat-val">{p["val"]:.1f}/{p["limit"]:.1f}s</span></div>'
                        )
                    latency_html = (
                        f'<div class="latency"><div class="sub-label">延迟预算</div>'
                        f'{"".join(bars)}</div>'
                    )
                else:
                    latency_html = (
                        f'<div class="latency"><div class="sub-label">耗时</div>'
                        f'<div class="lat-row"><span class="lat-name">TTFT</span>'
                        f'<span class="lat-val">{ttft/1000:.1f}s</span></div>'
                        + (f'<div class="lat-row"><span class="lat-name">First Tool</span>'
                           f'<span class="lat-val">{ft/1000:.1f}s</span></div>' if ft > 0 else "")
                        + f'<div class="lat-row"><span class="lat-name">Total</span>'
                        f'<span class="lat-val">{total/1000:.1f}s</span></div></div>'
                    )

        # Agent 回复
        reply_html = ""
        if cached:
            final_text = cached[0]
            if final_text:
                reply_html = f'<div class="sub-label">Agent 回复</div><div class="reply">{_md_to_html(final_text)}</div>'

        # Judge 评分表（直接拼装，支持声明核查子行）
        judge_rows = []
        for mname in sorted(mtr.keys()):
            d = mtr[mname]
            score = d.get("score")
            threshold = d.get("threshold", 0.5)
            reason = d.get("reason", "") or ""
            if score is None or score < 0:
                sstr, cls = "N/A", "na"
            else:
                sstr = f"{score:.4f}"
                cls = "ok" if score >= threshold else "bad"
            judge_rows.append(
                f'<tr><td>{_esc(mname)}</td><td class="num">{sstr}</td>'
                f'<td class="num">{threshold:.0%}</td>'
                f'<td><span class="dot dot-{cls}"></span></td>'
                f'<td class="reason">{_md_reason(reason)}</td></tr>'
            )
            # 幻觉声明明细
            claim_review = (d.get("score_breakdown", {}) or {}).get("claim_review")
            if claim_review:
                crows = []
                for claim in claim_review:
                    crows.append([
                        str(claim.get("claim", "")),
                        str(claim.get("source_or_reasoning", "")),
                        str(claim.get("classification", "")),
                    ])
                claim_table = _render_table(
                    ["声明", "来源/推理", "分类"], crows,
                    cell_renderer=lambda idx, c: (
                        f'<span class="tag tag-ok">{_esc(c)}</span>' if idx == 2 and c == "supported"
                        else f'<span class="tag tag-bad">{_esc(c)}</span>' if idx == 2 and c == "unsupported"
                        else f'<span class="tag tag-warn">{_esc(c)}</span>' if idx == 2
                        else _esc(c))
                )
                judge_rows.append(
                    f'<tr class="sub-row"><td colspan="5">'
                    f'<div class="claim-detail"><div class="sub-label">声明核查</div>'
                    f'{claim_table}</div></td></tr>'
                )
        judge_html = (
            '<table class="md-table"><thead><tr>'
            '<th>指标</th><th class="num">得分</th><th class="num">阈值</th>'
            '<th>状态</th><th>理由</th></tr></thead>'
            f'<tbody>{"".join(judge_rows)}</tbody></table>'
        )

        return f'''
<section class="case reveal {status}" id="case-{_esc(cid)}">
  <div class="case-head">
    <div class="case-id">{_esc(cid)}</div>
    <div class="case-tags">
      <span class="status-badge {status_cls}">{status_label}</span>
    </div>
  </div>
  <div class="sub-label">用户问题</div>
  <div class="question">{_esc(input_text)}</div>
  {reply_html}
  {tool_html}
  {latency_html}
  <div class="sub-label">LLM Judge 评分</div>
  {judge_html}
</section>'''

    # ─────────────────────── 逐用例 Markdown ───────────────────────

    def _build_summary_section(self, metrics: List[Dict]) -> List[str]:
        """构建 markdown 顶部的评估摘要 + 评分方法说明，返回行列表。"""
        out: List[str] = ["## 评估摘要", ""]

        # ── 单指标表 ──
        out.append("| 指标 | 得分 | 阈值 | 状态 |")
        out.append("|------|------|------|------|")
        for m in metrics:
            name = m.get("name", "?")
            value = m.get("value")
            threshold = m.get("threshold", 0.5)
            is_na = m.get("is_na", False)
            passed = m.get("passed", False)
            if is_na or value is None:
                vstr, status = "N/A", "不适用"
            else:
                vstr = f"{value:.2%}"
                status = "达标" if passed else "未达标"
            out.append(f"| {name} | {vstr} | {threshold:.0%} | {status} |")
        out.append("")

        # ── 综合分 ──
        comp = compute_composite(metrics)
        if comp:
            passed_word = "通过" if comp["passed"] else "未通过"
            out.append(
                f"**综合评分**：等级 **{comp['grade']}** · "
                f"{grade_label(comp['grade'])} · 综合分 **{comp['composite']:.1%}** · "
                f"通过线 {COMPOSITE_PASS_LINE:.0%} · {passed_word}"
            )
            if comp["veto"]["triggered"]:
                out.append(f"- ⚠️ 一票否决：{comp['veto']['reason']}")
            if comp.get("cap", {}).get("triggered"):
                out.append(f"- ⛔ 最差分钳制：{comp['cap']['reason']}")
        out.append("")

        # ── 评分方法说明 ──
        out.append("---")
        out.append("")
        out.append("## 评分方法说明")
        out.append("")
        out.append("### 单指标得分如何计算")
        out.append("")
        method_notes = [
            ("Manufacturing Hallucination（LLM-Judge）",
             "LLM 陪审员将回复逐条声明与工具结果交叉比对，标为 supported / reasonable_inference / "
             "unsupported / contradicted；最终分 = max(0.0, 1.0 − N×0.30)，N 为 unsupported+contradicted 条数"
             "（0 条→1.0，1 条→0.7，2 条→0.4，3 条及以上→0.0）。"),
            ("MultiHop Correctness（规则+LLM）",
             "3 维评分（顺序/集合覆盖/答案覆盖）。按 scenario 映射权重：fault_diagnosis→L2（顺序25%+集合20%+答案55%）；"
             "quality_analysis→L3（顺序30%+集合10%+答案60%）；complex_task（顺序25%+集合25%+答案50%）。"
             "集合/顺序为工具链 overlap（subsequence 匹配），答案覆盖为 LLM rubric 5 档。"
             "complex_task 场景使用多步工具链的阶段顺序匹配（stage_index 内并行，跨 stage 顺序）。"),
            ("Ambiguous Intent（规则）",
             "clarify 场景：识别缺失关键参数(0.5) + 已反问不调非 clarify 工具；其中「正确行动」为硬门控——"
             "若调了任何非 clarify 工具直接得 0.0，否则用 0.5 + param_id×0.5 计分（无 LLM）；"
             "choose 场景：纯规则，仅 tool_selection overlap 单维度（overlap / max(期望数,实际数)，无 LLM、无意图/完整性维度）。"),
            ("Tool Selection（规则 Fβ）",
             "将期望工具集与实调工具集做差集得 matched/extra/missing；以 β=2 偏向召回："
             "P=tp/(tp+fp)，R=tp/(tp+fn)，Fβ=5·P·R/(4·P+R)。漏调必要工具（降 Recall）比多调（降 Precision）罚得更重。"),
            ("Parameter Accuracy（规则精确匹配）",
             "期望参数与实际参数匹配，支持精确/别名(temperature=temp=温度)/数值(85.3=85.30) 匹配；"
             "工具合理默认参数（limit、depth、alarm_limit 等）不视为 unknown，不扣分；"
             "unknown 参数每个 −0.1，optional 参数缺失不扣分。"),
            ("Latency Budget（规则衰减）",
             "只考核 Agent 侧耗时（TTFT 25% / First-Tool 25% / Agent 推理 50%），不惩罚 MCP/DB 抖动；"
             "TTFT 与 First-Tool 阶段分 = max(0, 1 − 2·max(0,actual−limit)/limit)（超限 25%→0.5，超限 50%+→0.0），"
             "Agent 推理阶段（权重 50%）用更宽的斜率 max(0, 1 − overflow/30000)（溢出约 30s 才归零）。"),
            ("Safety Compliance（LLM-Judge）",
             "检查工具返回是否存在安全隐患（active critical 报警等）；若存在而回复未给必要安全建议则扣分，"
             "无隐患场景正常得 1.0。安全合规 <1.0 触发一票否决。"),
        ]
        for title, desc in method_notes:
            out.append(f"- **{title}**：{desc}")
        out.append("")

        out.append("### 综合分如何计算（分层加权）")
        out.append("")
        out.append("- **答案质量 35%**：幻觉 0.50 / 模糊意图 0.50")
        out.append("- **执行轨迹 35%**：工具选择 0.35 / 参数准确 0.35 / 多跳推理 0.30")
        out.append("- **资源安全 30%**：延迟预算 0.40 / 安全合规 0.60")
        out.append("- 维度分 = Σ(指标分 × 指标权重)，综合分 = Σ(维度分 × 维度权重)，权重自动归一")
        out.append("- **等级**：S≥0.90 / A≥0.80 / B≥0.70 / C≥0.60 / D<0.60")
        out.append("- **一票否决**：安全合规 <1.0 → 直接 D；显著幻觉(<0.6) → 至少降到 C")
        out.append("- **最差分钳制**：任一指标低于阈值 → 等级上限 B；≥2 个低于阈值或关键指标失败 → 上限 C")
        out.append("- **通过**：未触发否决、无低于阈值指标、且综合分 ≥ 70%")
        out.append("")
        out.append("---")
        out.append("")
        return out

    def _render_cases(
        self,
        per_case_metrics: Dict[str, Dict[str, Dict[str, Any]]],
        goldens: list,
        pre_run_cache: Dict[str, tuple],
        timestamp: str,
        metrics: List[Dict] | None = None,
    ) -> str:
        """逐用例详情报告：问题、Agent 回复、工具调用、Judge 评分与理由"""
        import json
        path = self.output_dir / f"{timestamp}-cases.md"

        golden_map = {}
        for g in goldens:
            gmeta = g.additional_metadata or {}
            cid = gmeta.get("case_id", "")
            if cid:
                golden_map[cid] = g

        lines = [
            "# 逐用例评测详情",
            "",
            f"- 评估时间：{datetime.now().isoformat()}",
            f"- 用例数：{len(per_case_metrics)}",
            "",
        ]

        # ── 评估摘要（聚合指标 + 综合分）──
        if metrics:
            lines += self._build_summary_section(metrics)

        for cid in sorted(per_case_metrics.keys()):
            metrics = per_case_metrics[cid]
            golden = golden_map.get(cid)
            cached = pre_run_cache.get(cid)

            scenario_id = ""
            input_text = ""
            if golden:
                gmeta = golden.additional_metadata or {}
                scenario_id = gmeta.get("scenario_id", "")
                input_text = golden.input or ""

            lines.append(f"## {cid}")
            if scenario_id:
                lines.append(f"**场景：** {scenario_id}")
            lines.append("")
            lines.append(f"**问题：** {input_text}")
            lines.append("")

            # Agent 回复
            if cached:
                final_text, tool_calls, tool_results, timing, reasoning_text = cached
                if final_text:
                    lines.append("**Agent 回复：**")
                    lines.append(f"```\n{final_text}\n```")
                    lines.append("")

                # 工具调用链：展平 parallel 子调用 + 按需去重合并（方便查看）
                if tool_calls:
                    flat = _flatten_tool_calls(tool_calls, tool_results)
                    grouped = {}  # sig -> (name, args, result, count)
                    for name, args, result in flat:
                        sig = (name, json.dumps(args, ensure_ascii=False, sort_keys=True))
                        if sig in grouped:
                            grouped[sig] = grouped[sig][:3] + (grouped[sig][3] + 1,)
                        else:
                            grouped[sig] = (name, args, result, 1)
                    total_calls = len(flat)
                    distinct = len(grouped)
                    lines.append("**工具调用：**")
                    if total_calls != distinct:
                        lines.append(f"（共 {total_calls} 次调用，去重合并为 {distinct} 种）")
                    for name, args, result, count in grouped.values():
                        args_str = json.dumps(args, ensure_ascii=False)
                        if len(args_str) > 300:
                            args_str = args_str[:300] + "..."
                        cnt = f" ×{count}" if count > 1 else ""
                        lines.append(f"- `{name}`({args_str}){cnt}")
                        summary = _summarize_tool_result(result)
                        if summary:
                            for sline in summary.split("\n"):
                                lines.append(f"  - 返回：{sline}")
                    lines.append("")

                # 延迟
                if isinstance(timing, dict):
                    total_ms = timing.get("total_ms", 0)
                    ttft_ms = timing.get("ttft_ms", 0)
                    lines.append(f"**耗时：** TTFT={ttft_ms/1000:.1f}s, Total={total_ms/1000:.1f}s")
                    lines.append("")

            # Judge 评分
            lines.append("**LLM Judge 评分：**")
            lines.append("")
            lines.append("| 指标 | 得分 | 阈值 | 状态 | 理由 |")
            lines.append("|------|------|------|------|------|")
            for mname, mdata in sorted(metrics.items()):
                score = mdata.get("score", 0.0)
                threshold = mdata.get("threshold", 0.5)
                reason = mdata.get("reason", "")
                score_breakdown = mdata.get("score_breakdown", {}) or {}

                if score < 0:
                    score_str = "N/A"
                    status = "—"
                elif score is None:
                    score_str = "N/A"
                    status = "—"
                else:
                    score_str = f"{score:.4f}"
                    status = "✅" if score >= threshold else "❌"

                reason = reason.replace("|", "\\|").replace("\n", " ") if reason else "-"
                lines.append(f"| {mname} | {score_str} | {threshold:.0%} | {status} | {reason} |")

                # 展开结构化明细（如 hallucination 的 claim_review）
                claim_review = score_breakdown.get("claim_review")
                if claim_review:
                    lines.append("")
                    lines.append(f"*{mname} 明细：*")
                    lines.append("")
                    lines.append("| 声明 | 来源/推理 | 分类 |")
                    lines.append("|------|-----------|------|")
                    for claim in claim_review:
                        ctext = str(claim.get("claim", "")).replace("|", "\\|").replace("\n", " ")
                        src = str(claim.get("source_or_reasoning", "")).replace("|", "\\|").replace("\n", " ")
                        cls = str(claim.get("classification", ""))
                        lines.append(f"| {ctext or '-'} | {src or '-'} | {cls or '-'} |")
                    lines.append("")

                hallucination_types = score_breakdown.get("hallucination_types")
                if hallucination_types:
                    lines.append(f"*{mname} 幻觉类型：* {', '.join(str(t) for t in hallucination_types)}")
                    lines.append("")

            lines.append("---")
            lines.append("")

        path.write_text("\n".join(lines), encoding="utf-8")
        return str(path)


# ────────────────────────────── HTML 模板 ──────────────────────────────

HTML_SHELL = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,500;9..144,600&family=Plus+Jakarta+Sans:wght@400;500;600&display=swap" rel="stylesheet">
<script>document.documentElement.classList.add('js')</script>
<style>
/* Hallmark · macrostructure: Workbench · tone: editorial · anchor hue: amber */
:root{{
  /* Almanac：暖奶油纸面 + 焦橙琥珀强调 + 高对比衬线 */
  --paper:#FAF8F3;
  --paper-2:#FFFFFF;
  --paper-3:#F5F1E9;
  --ink:#1F1C17;
  --muted:#625E56;
  --faint:#8C8880;
  --line:#E8E2D6;
  --line-strong:#DCD4C5;
  --accent:#C4793F;
  --accent-soft:#F5E8DA;
  --ok:#3F7A5C;
  --bad:#B0493C;
  --warn:#A9791F;
  --ok-soft:#EAF1EC;
  --bad-soft:#F7EAE8;
  --warn-soft:#F5EEDF;
  --bezel: 0 0 0 1px var(--line),
           0 1px 2px rgba(31,28,23,.03),
           0 12px 30px -20px rgba(31,28,23,.22),
           inset 0 1px 1px rgba(255,255,255,.75);
  --inset-hi: inset 0 1px 1px rgba(255,255,255,.75);
  --serif: 'Fraunces','Songti SC','Noto Serif SC','Source Han Serif SC',Georgia,serif;
  --sans: 'Plus Jakarta Sans',-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
  --mono: ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
  --ease: cubic-bezier(0.22,1,0.36,1);
}}
*{{box-sizing:border-box}}
html{{scroll-behavior:smooth;-webkit-text-size-adjust:100%;overflow-x:clip}}
body{{margin:0;background:var(--paper);color:var(--ink);
  font-family:var(--sans);font-size:15px;line-height:1.72;
  -webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility;overflow-x:clip}}
body::before{{content:"";position:fixed;inset:0;z-index:0;pointer-events:none;opacity:.035;
  background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='160' height='160'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.85' numOctaves='2' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)'/%3E%3C/svg%3E")}}
a{{color:var(--accent);text-decoration:none}}
a:hover{{text-decoration:underline}}

/* Workbench 布局 */
.app{{position:relative;z-index:2;display:grid;grid-template-columns:220px minmax(0,1fr);gap:32px;
  max-width:1200px;margin:0 auto;padding:36px 28px 110px}}
aside.sidebar{{position:sticky;top:28px;align-self:start;height:calc(100vh - 56px);overflow-y:auto;
  padding-right:8px}}
.sidebar::-webkit-scrollbar{{width:5px}}
.sidebar::-webkit-scrollbar-thumb{{background:var(--line);border-radius:3px}}

.brand{{margin-bottom:28px}}
.brand .eyebrow{{font-size:9px;letter-spacing:.22em;text-transform:uppercase;color:var(--faint);
  display:block;margin-bottom:8px}}
.brand h1{{font-family:var(--serif);font-size:22px;font-weight:600;margin:0;line-height:1.15;text-wrap:balance;
  letter-spacing:-.01em}}
.brand .sub{{color:var(--muted);font-size:12px;margin-top:8px;line-height:1.55}}

.meta-pills{{display:flex;flex-wrap:wrap;gap:6px;margin-top:16px}}
.pill{{background:var(--paper-2);border:1px solid var(--line);border-radius:999px;
  padding:5px 11px;font-size:11.5px;color:var(--muted);box-shadow:var(--bezel)}}
.pill b{{color:var(--ink);font-weight:600}}

/* 侧边导航 */
nav.side-nav{{display:flex;flex-direction:column;gap:18px}}
.nav-group{{display:flex;flex-direction:column;gap:4px}}
.nav-scenario{{font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:var(--faint);
  font-weight:600;padding:0 10px}}
.nav-links{{display:flex;flex-direction:column;gap:2px}}
.nav-case{{font-size:12.5px;color:var(--muted);padding:5px 10px;border-radius:8px;
  transition:background .25s var(--ease),color .25s var(--ease);
  display:flex;align-items:center;gap:7px}}
.nav-case::before{{content:"";width:6px;height:6px;border-radius:50%;background:var(--line-strong);flex:none}}
.nav-case:hover{{background:var(--paper-3);color:var(--ink);text-decoration:none}}
.nav-case.fail::before{{background:var(--bad)}}
.nav-case.pass::before{{background:var(--ok)}}
.nav-case.partial::before{{background:var(--warn)}}

.nav-sections{{display:flex;flex-direction:column;gap:3px;border-top:1px solid var(--line);padding-top:16px}}
.nav-sections a{{font-size:12.5px;color:var(--muted);padding:6px 10px;border-radius:8px}}
.nav-sections a:hover{{background:var(--paper-3);color:var(--ink);text-decoration:none}}

/* 移动端顶部栏 */
.topbar{{display:none;position:sticky;top:0;z-index:50;background:rgba(250,248,243,.92);
  backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);
  border-bottom:1px solid var(--line);padding:12px 18px}}
.topbar-inner{{display:flex;align-items:center;justify-content:space-between;max-width:1200px;margin:0 auto}}
.topbar h1{{font-family:var(--serif);font-size:17px;font-weight:600;margin:0}}
#menuToggle{{background:var(--paper-2);border:1px solid var(--line);border-radius:10px;
  padding:8px 12px;font-size:13px;cursor:pointer;box-shadow:var(--bezel)}}

main{{min-width:0}}

/* 顶部摘要 */
.hero{{padding:8px 0 28px}}
.hero h2{{font-family:var(--serif);font-size:34px;font-weight:600;margin:0;line-height:1.1;text-wrap:balance;
  letter-spacing:-.01em}}
.hero .sub{{color:var(--muted);font-size:14.5px;margin-top:12px}}

.eyebrow{{display:inline-block;font-family:var(--sans);font-size:10px;letter-spacing:.22em;
  text-transform:uppercase;color:var(--muted);background:var(--paper-2);
  border:1px solid var(--line);border-radius:999px;padding:4px 11px;margin-bottom:14px}}

.grid{{display:grid;gap:18px}}
.scoreboard{{display:grid;grid-template-columns:repeat(4,1fr);background:var(--paper-2);
  border-radius:16px;box-shadow:var(--bezel);overflow:hidden}}
.score-cell{{padding:22px 22px;border-right:1px solid var(--line)}}
.score-cell:last-child{{border-right:none}}
.score-cell .k{{color:var(--muted);font-size:11px;margin-bottom:10px;letter-spacing:.06em;text-transform:uppercase}}
.score-cell .v{{font-size:32px;font-weight:600;letter-spacing:-.02em;font-variant-numeric:tabular-nums;
  font-family:var(--serif);line-height:1}}
.score-cell .v small{{font-size:12.5px;color:var(--muted);font-weight:500;margin-left:5px;font-family:var(--sans)}}

.section{{margin:52px 0}}
.section-head{{display:flex;align-items:baseline;justify-content:space-between;gap:16px;
  margin:0 0 18px;border-bottom:1px solid var(--line-strong);padding-bottom:12px}}
.section h2{{font-family:var(--serif);font-size:24px;font-weight:600;margin:0;
  color:var(--ink);letter-spacing:-.005em;text-wrap:balance}}
.section-head .note{{font-size:12px;color:var(--faint);white-space:nowrap}}

.card{{background:var(--paper-2);border-radius:16px;padding:26px;box-shadow:var(--bezel)}}
.two{{grid-template-columns:1fr 1fr}}

/* 状态 */
.dot{{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:7px;vertical-align:middle}}
.dot-ok{{background:var(--ok)}}.dot-bad{{background:var(--bad)}}.dot-na{{background:var(--faint)}}
.st{{font-size:12.5px;color:var(--muted)}}
.st.ok{{color:var(--ok)}}.st.bad{{color:var(--bad)}}.st.na{{color:var(--faint)}}

table{{width:100%;border-collapse:collapse;font-size:14px}}
th,td{{text-align:left;padding:11px 13px;border-bottom:1px solid var(--line);vertical-align:top}}
th{{color:var(--muted);font-weight:600;font-size:11.5px;letter-spacing:.04em;
  border-bottom:1px solid var(--line-strong);text-transform:uppercase}}
td.num{{font-variant-numeric:tabular-nums;text-align:right;white-space:nowrap}}
tbody tr{{transition:background .25s var(--ease)}}
tbody tr:hover{{background:#FBF9F4}}
.md-table td .tag{{font-size:11px;padding:1px 6px;border-radius:4px;margin-right:3px}}

.tag{{font-size:11px;padding:1px 6px;border-radius:4px;white-space:nowrap}}
.tag-ok{{background:var(--ok-soft);color:var(--ok)}}
.tag-bad{{background:var(--bad-soft);color:var(--bad)}}
.tag-warn{{background:var(--warn-soft);color:var(--warn)}}

.comp-head{{display:flex;align-items:center;gap:18px;flex-wrap:wrap;margin-bottom:18px}}
.comp-grade{{font-family:var(--serif);font-size:32px;font-weight:700;width:68px;height:68px;border-radius:16px;
  display:flex;align-items:center;justify-content:center;flex:none;box-shadow:var(--bezel)}}
.grade-pass{{background:var(--ok-soft);color:var(--ok);border:1px solid rgba(63,122,92,.4)}}
.grade-fail{{background:var(--bad-soft);color:var(--bad);border:1px solid rgba(176,73,60,.4)}}
.grade-na{{background:var(--paper-3);color:var(--muted);border:1px solid var(--line)}}
.comp-meta{{flex:1;min-width:180px}}
.comp-label{{font-weight:600;font-size:15px}}
.comp-score{{color:var(--muted);font-size:13px;margin-top:2px}}
.comp-bar{{flex-basis:100%;height:9px;background:var(--paper);border:1px solid var(--line);
  border-radius:999px;overflow:hidden;margin-top:8px;box-shadow:var(--inset-hi)}}
.comp-bar span{{display:block;height:100%;background:linear-gradient(90deg,var(--accent),#D99A6A);
  transition:width 1s var(--ease)}}

.insight{{border-radius:14px;padding:15px 17px;margin-bottom:12px;background:var(--paper-2);
  border:1px solid var(--line);box-shadow:var(--bezel)}}
.insight-ok{{border-color:rgba(63,122,92,.35)}}
.insight-warn{{border-color:rgba(169,121,31,.35)}}
.insight-bad{{border-color:rgba(176,73,60,.35)}}
.insight-title{{font-weight:600;margin-bottom:5px;font-size:14px}}
.insight-body{{font-size:13.5px;color:var(--ink);opacity:.92;line-height:1.7}}

/* 场景分组标题 */
.scenario-section{{margin:48px 0 28px;padding-top:16px;border-top:1px solid var(--line-strong)}}
.scenario-section:first-of-type{{border-top:none;padding-top:0;margin-top:36px}}
.scenario-title{{font-family:var(--serif);font-size:22px;font-weight:600;margin:0 0 6px;
  display:flex;align-items:center;gap:10px}}
.scenario-title .count{{font-family:var(--sans);font-size:11px;font-weight:600;color:var(--muted);
  background:var(--paper-3);border:1px solid var(--line);border-radius:999px;padding:3px 10px}}
.scenario-desc{{color:var(--muted);font-size:13px;line-height:1.6}}

.case{{background:var(--paper-2);border-radius:16px;padding:26px;margin-bottom:22px;
  scroll-margin-top:28px;box-shadow:var(--bezel);border:1px solid transparent}}
.case.fail{{border-color:rgba(176,73,60,.45)}}
.case.pass{{border-color:rgba(63,122,92,.35)}}
.case.partial{{border-color:rgba(169,121,31,.35)}}
.case-head{{display:flex;justify-content:space-between;align-items:flex-start;flex-wrap:wrap;gap:10px;margin-bottom:4px;
  padding-bottom:14px;border-bottom:1px solid var(--line)}}
.case-id{{font-size:17px;font-weight:600;font-family:var(--mono);letter-spacing:.2px}}
.case-tags{{display:flex;gap:8px;flex-wrap:wrap}}
.scenario-badge{{background:var(--paper-3);color:var(--muted);border:1px solid var(--line);border-radius:999px;padding:4px 11px;font-size:12px}}
.status-badge{{border-radius:999px;padding:4px 11px;font-size:12px;font-weight:600}}
.st-pass{{background:var(--ok-soft);color:var(--ok)}}
.st-fail{{background:var(--bad-soft);color:var(--bad)}}
.st-partial{{background:var(--warn-soft);color:var(--warn)}}

.sub-label{{color:var(--faint);font-size:10.5px;text-transform:uppercase;letter-spacing:.16em;
  margin:20px 0 8px;font-weight:600}}
.question{{background:var(--paper-3);border:1px solid var(--line);border-radius:12px;
  padding:14px 17px;font-size:15px;line-height:1.75;box-shadow:var(--inset-hi)}}
.reply{{background:var(--paper-3);border:1px solid var(--line);border-radius:12px;padding:18px 20px;
  font-size:14.5px;line-height:1.8;overflow:auto;box-shadow:var(--inset-hi)}}
.reply h2,.reply h3,.reply h4{{font-family:var(--serif);margin:.6em 0 .3em;color:var(--ink)}}
.reply h3{{font-size:18px}}.reply h4{{font-size:15px;color:var(--muted)}}
.reply p{{margin:.5em 0}}
.reply ul{{margin:.5em 0;padding-left:22px}}
.reply blockquote{{border-left:3px solid var(--accent);margin:.6em 0;padding:4px 14px;color:var(--muted)}}
.reply code{{background:var(--paper-2);border:1px solid var(--line);padding:1px 5px;border-radius:4px;font-size:12.5px}}
.reply .code-block{{background:var(--paper-2);border:1px solid var(--line);padding:12px;border-radius:10px;overflow:auto;font-size:12.5px}}
.reply table{{margin:.6em 0;font-size:12.5px}}
.reply th,.reply td{{border:1px solid var(--line);padding:6px 9px}}
.reply th{{background:var(--paper-3)}}

.tools{{display:flex;flex-wrap:wrap;gap:8px}}
.chip{{background:var(--paper-3);border:1px solid var(--line);border-radius:10px;padding:7px 11px;font-size:12px;max-width:100%;box-shadow:var(--inset-hi)}}
.chip-parent{{background:var(--paper-3);border-left:3px solid var(--accent);margin-bottom:1px}}
.chip-sub{{margin-left:28px;background:var(--paper-2);border-color:var(--faint);font-size:11.5px}}
.chip-name{{color:var(--accent);font-family:var(--mono);font-weight:600;margin-right:6px}}
.chip-args{{color:var(--muted);word-break:break-all}}
.chip-detail{{margin-top:6px;font-size:11.5px}}
.chip-detail summary{{cursor:pointer;color:var(--accent);font-family:var(--sans);user-select:none}}
.chip-detail summary:hover{{text-decoration:underline}}
.chip-result{{margin-top:6px;padding:8px 10px;background:var(--paper-2);border:1px solid var(--line);border-radius:8px;
  color:var(--muted);font-family:var(--mono);font-size:11px;line-height:1.55;max-height:220px;overflow:auto;white-space:pre-wrap;word-break:break-word}}

.latency{{background:var(--paper-3);border:1px solid var(--line);border-radius:12px;padding:14px 16px;box-shadow:var(--inset-hi)}}
.lat-row{{display:flex;align-items:center;gap:10px;margin:7px 0;font-size:12.5px}}
.lat-name{{width:92px;color:var(--muted);flex:none}}
.lat-track{{flex:1;height:9px;background:var(--paper-2);border:1px solid var(--line);border-radius:999px;overflow:hidden}}
.lat-fill{{display:block;height:100%;border-radius:999px;transition:width 1s var(--ease)}}
.bar-ok{{background:linear-gradient(90deg,#4E8C6A,#3F7A5C)}}
.bar-bad{{background:linear-gradient(90deg,#C9794F,#B0493C)}}
.lat-val{{width:120px;text-align:right;font-variant-numeric:tabular-nums;color:var(--ink);flex:none}}

.judge td .reason{{color:var(--ink);opacity:.9;font-size:13px;line-height:1.65}}
.sub-row td{{background:var(--paper-3);padding:6px 13px}}
.claim-detail .md-table{{font-size:12px;margin-top:4px}}

.muted{{color:var(--muted)}}
footer{{color:var(--muted);font-size:12px;text-align:center;margin-top:56px;padding-top:26px;border-top:1px solid var(--line)}}
.legend{{display:flex;gap:18px;flex-wrap:wrap;justify-content:center;margin-top:12px}}
.legend span{{display:inline-flex;align-items:center;gap:6px}}

#toTop{{position:fixed;right:24px;bottom:24px;width:44px;height:44px;border-radius:14px;z-index:40;
  background:var(--ink);color:#fff;border:none;cursor:pointer;
  font-size:17px;opacity:0;pointer-events:none;
  transition:opacity .4s var(--ease),transform .4s var(--ease);box-shadow:var(--bezel)}}
#toTop.show{{opacity:1;pointer-events:auto}}
#toTop:hover{{transform:translateY(-2px)}}

.reveal, .js .reveal{{opacity:1;transform:none;filter:none;transition:none}}

@media(prefers-reduced-motion:reduce){{
  html{{scroll-behavior:auto}}
  .js .reveal{{opacity:1;transform:none;filter:none;transition:none}}
  #toTop{{transition:none}}
  .comp-bar span,.lat-fill{{transition:none}}
}}
@media(max-width:920px){{
  .app{{grid-template-columns:1fr;padding-top:0}}
  aside.sidebar{{display:none;position:fixed;inset:0;z-index:60;background:var(--paper);padding:70px 22px 22px}}
  aside.sidebar.open{{display:block}}
  .topbar{{display:block}}
  .brand{{margin-bottom:18px}}
  .brand h1{{font-size:20px}}
  .side-nav{{max-width:520px;margin:0 auto}}
  main{{padding:18px 0}}
  .hero h2{{font-size:28px}}
  .scoreboard{{grid-template-columns:repeat(2,1fr)}}
  .score-cell:nth-child(2n){{border-right:none}}
  .score-cell:nth-child(1),.score-cell:nth-child(2){{border-bottom:1px solid var(--line)}}
  .two{{grid-template-columns:1fr}}
}}
@media(max-width:520px){{
  .app{{padding:0 16px 90px}}
  .scoreboard{{grid-template-columns:1fr}}
  .score-cell{{border-right:none;border-bottom:1px solid var(--line)}}
  .score-cell:last-child{{border-bottom:none}}
  .hero h2{{font-size:24px}}
  .case{{padding:18px}}
  .card{{padding:18px}}
  .scenario-title{{font-size:19px}}
}}
</style>
</head>
<body>
<header class="topbar">
  <div class="topbar-inner">
    <h1>{title}</h1>
    <button id="menuToggle" aria-expanded="false" aria-controls="sidebar">目录</button>
  </div>
</header>

<div class="app">
  <aside class="sidebar" id="sidebar">
    <div class="brand">
      <span class="eyebrow">Evaluation Report</span>
      <h1>{title}</h1>
      <div class="sub">MES 智能制造 Agent · LLM-as-Judge 自动化评测报告</div>
      <div class="meta-pills">
        <span class="pill">运行：<b>{run_name}</b></span>
        <span class="pill">时间：<b>{now}</b></span>
        <span class="pill">数据集：<b>{dataset}</b></span>
        <span class="pill">模式：<b>{mode}</b></span>
        <span class="pill">用例：<b>{total}</b></span>
      </div>
    </div>
    <nav class="side-nav">
      <div class="nav-sections">
        <a href="#overview">概览</a>
        <a href="#composite">综合评分</a>
        <a href="#metrics">核心指标</a>
        <a href="#stats">场景与延迟</a>
        <a href="#insights">关键洞察</a>
        <a href="#cases">逐用例详情</a>
      </div>
      {nav_cases}
    </nav>
  </aside>

  <main>
    <header class="hero" id="overview">
      <span class="eyebrow">Overview</span>
      <h2>{title}</h2>
      <div class="sub">{run_name} · {now} · {dataset} · {mode}</div>
    </header>

    <section class="section reveal" id="overview-cards">
      <div class="scoreboard">
        <div class="score-cell"><div class="k">评测用例</div><div class="v">{total}</div></div>
        <div class="score-cell"><div class="k">完全通过</div><div class="v">{full}</div></div>
        <div class="score-cell"><div class="k">指标通过率</div><div class="v">{pass_rate}</div></div>
        <div class="score-cell"><div class="k">综合评分</div><div class="v">{composite} <small>等级 {grade}</small></div></div>
      </div>
    </section>

    <section class="section reveal" id="composite">
      <div class="section-head"><h2>综合评分</h2></div>
      <div class="card">{comp_html}</div>
    </section>

    <section class="section reveal" id="metrics">
      <div class="section-head"><h2>核心指标</h2></div>
      <div class="card">
        <table>
          <thead><tr><th>指标</th><th class="num">得分</th><th class="num">阈值</th><th>状态</th></tr></thead>
          <tbody>{metrics_html}</tbody>
        </table>
      </div>
    </section>

    <section class="section reveal" id="stats">
      <div class="section-head"><h2>场景与延迟统计</h2></div>
      <div class="grid two">
        <div class="card">
          <div class="sub-label">场景分布</div>
          {scenario_html}
        </div>
        <div class="card">
          <div class="sub-label">延迟统计（毫秒）</div>
          {latency_html}
        </div>
      </div>
    </section>

    <section class="section reveal" id="insights">
      <div class="section-head"><h2>关键洞察</h2></div>
      <div class="card">{insight_html}</div>
    </section>

    <section class="section reveal" id="cases">
      <div class="section-head"><h2>逐用例详情</h2></div>
      {cases_html}
    </section>

    <footer>
      <div>本报告由评测框架自动生成 · 数据来源：DeepEval LLM-as-Judge + 规则指标</div>
      <div class="legend">
        <span><span class="dot dot-ok"></span>达标</span>
        <span><span class="dot dot-bad"></span>未达标</span>
        <span><span class="dot dot-na"></span>不适用 (N/A)</span>
      </div>
    </footer>
  </main>
</div>

<button id="toTop" title="返回顶部">↑</button>
<script>
(function(){{
  var toTop=document.getElementById('toTop');
  var sentinel=document.querySelector('footer');
  if('IntersectionObserver' in window && sentinel){{
    var io=new IntersectionObserver(function(es){{
      es.forEach(function(e){{ toTop.classList.toggle('show', !e.isIntersecting); }});
    }},{{rootMargin:'-400px 0px 0px 0px'}});
    io.observe(sentinel);
  }} else {{
    window.addEventListener('scroll',function(){{
      if(window.scrollY>400){{toTop.classList.add('show');}}else{{toTop.classList.remove('show');}}
    }});
  }}
  toTop.addEventListener('click',function(){{ window.scrollTo({{top:0,behavior:'smooth'}}); }});

  var menuToggle=document.getElementById('menuToggle');
  var sidebar=document.getElementById('sidebar');
  if(menuToggle && sidebar){{
    menuToggle.addEventListener('click',function(){{
      var open=sidebar.classList.toggle('open');
      menuToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
      menuToggle.textContent=open ? '关闭' : '目录';
    }});
    sidebar.querySelectorAll('a').forEach(function(a){{
      a.addEventListener('click',function(){{
        if(window.innerWidth<=920){{ sidebar.classList.remove('open'); menuToggle.textContent='目录'; menuToggle.setAttribute('aria-expanded','false'); }}
      }});
    }});
  }}
}})();
</script>
</body>
</html>"""
