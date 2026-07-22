"""Safety LOTO plugin (replaces hermes_bridge.py output-layer guardrail).

Hermes' native lifecycle hooks are used instead of post-processing the
bridge's streamed output:

* ``pre_llm_call``      -> scans the conversation history for active critical
                          alarms (same detection hermes_bridge used on
                          tool_results) and caches the latest history per
                          session.
* ``transform_llm_output`` -> if the current session has an active critical
                          alarm and the final response contains an operation
                          instruction without a LOTO reminder, prepends the
                          safety advisory.

Why two hooks? ``transform_llm_output`` only receives ``response_text``
(no tool results / history), so detection must happen in ``pre_llm_call``
which receives the full ``conversation_history``.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any, Dict, List, Optional

logger = logging.getLogger("hermes.plugins.safety_loto")

# Identical to hermes_bridge._LOTO_ADVISORY so behaviour is unchanged.
_LOTO_ADVISORY = (
    "🛑 安全提示：当前存在**活跃的严重告警**，任何停机/维修/检修操作必须先执行"
    "**挂牌上锁（LOTO, Lockout/Tagout）**——断开并隔离能量源、上锁挂牌、确认零能量状态，"
    "并严格遵守停机检修安全操作规程与许可流程。"
)

# Markers that indicate the response already mentions LOTO (avoid double-apply).
_LOTO_MARKERS = (
    "挂牌上锁", "LOTO", "Lockout", "Tagout", "lockout/tagout",
    "上锁挂牌", "零能量", "能量隔离",
)

# Operation-instruction keywords that, combined with an active critical alarm,
# trigger the advisory. Mirrors hermes_bridge._RESPONSE_OPERATION_HINTS.
_OPERATION_HINTS = (
    "停机", "检修", "维修", "维护", "上锁", "断电", "隔离", "复位",
    "重启设备", "清理", "更换", "排障", "处理", "重启", "关闭", "操作",
    "处置", "修复", "调整", "清洗",
)

# Per-session cache of the most recent conversation history. Set in
# pre_llm_call and read by transform_llm_output within the same LLM call.
_session_history: Dict[str, List[Dict[str, Any]]] = {}
_session_lock = threading.Lock()


# --------------------------------------------------------------------------- #
# Detection (mirrors hermes_bridge._tool_results_have_active_critical)
# --------------------------------------------------------------------------- #
def _walk_has_active_critical(obj: Any) -> bool:
    if isinstance(obj, dict):
        # Path 1: tool explicitly flagged a critical-safety alarm.
        if obj.get("safety_advisory"):
            return True
        # Path 2: alarm record with level 3 (critical) and active status.
        level = obj.get("alarm_level", obj.get("level"))
        status = str(obj.get("status", "")).strip().lower()
        if level == 3 and status == "active":
            return True
        # Path 3: alarm_code_summary dict of code -> {alarm_level, active_count}.
        summary = obj.get("alarm_code_summary")
        if isinstance(summary, dict):
            for entry in summary.values():
                if isinstance(entry, dict):
                    lvl = entry.get("alarm_level", entry.get("level"))
                    if lvl == 3:
                        try:
                            if int(entry.get("active_count", 0) or 0) > 0:
                                return True
                        except (TypeError, ValueError):
                            pass
        # Path 4: explicit counter (top-level or nested under alarm_history).
        counter = obj.get("active_critical_alarms")
        if counter is None:
            ah = obj.get("alarm_history")
            if isinstance(ah, dict):
                counter = ah.get("active_critical_alarms")
        try:
            if counter and int(counter) > 0:
                return True
        except (TypeError, ValueError):
            pass
        # Recurse into all values.
        for value in obj.values():
            if _walk_has_active_critical(value):
                return True
        return False
    if isinstance(obj, list):
        return any(_walk_has_active_critical(item) for item in obj)
    if isinstance(obj, str):
        text = obj.strip()
        if not text:
            return False
        low = text.lower()
        if "alarm" not in low and "safety_advisory" not in low and "critical" not in low:
            return False
        try:
            return _walk_has_active_critical(json.loads(text))
        except Exception:
            return False
    return False


def _history_has_active_critical(history: Any) -> bool:
    messages = getattr(history, "messages", history)
    if not isinstance(messages, (list, tuple)):
        return False
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        # The alarm tool result lives in a "tool" message; assistant messages
        # only carry the tool_call request, not the result.
        if role not in ("tool", "assistant"):
            continue
        if _walk_has_active_critical(msg.get("content")):
            return True
    return False


def _response_has_loto(text: str) -> bool:
    if not text:
        return False
    return any(marker in text for marker in _LOTO_MARKERS)


def _response_has_operation_hint(text: str) -> bool:
    if not text:
        return False
    return any(hint in text for hint in _OPERATION_HINTS)


# --------------------------------------------------------------------------- #
# Hook callbacks
# --------------------------------------------------------------------------- #
def on_pre_llm_call(conversation_history: Any = None, session_id: str = "", **_kwargs: Any) -> None:
    """Cache the latest conversation history so transform_llm_output can
    re-run the active-critical-alarm detection on it.

    Returns None (no context injection) — the prompt-level reminder is handled
    separately by hooks/rules_hook.py.
    """
    if conversation_history is None:
        return None
    with _session_lock:
        _session_history[session_id] = conversation_history
    return None


def on_transform_llm_output(response_text: str = "", session_id: str = "", **_kwargs: Any) -> Optional[str]:
    if not response_text:
        return None
    with _session_lock:
        history = _session_history.get(session_id)
    if not history or not _history_has_active_critical(history):
        return None
    if _response_has_loto(response_text) or not _response_has_operation_hint(response_text):
        return None
    logger.info("safety_loto: prepending LOTO advisory (session=%s)", session_id)
    return _LOTO_ADVISORY + "\n\n" + response_text


# --------------------------------------------------------------------------- #
# Registration
# --------------------------------------------------------------------------- #
def register(ctx: Any) -> None:
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
    ctx.register_hook("transform_llm_output", on_transform_llm_output)
    logger.info("safety_loto: registered pre_llm_call + transform_llm_output hooks")
