"""mfg-output-hygiene 插件。

在 Hermes 原生 ``transform_llm_output`` 钩子里对最终回复做"输出卫生"处理：
剔除 AGENTS.md 第 103 行明令禁止的"内部思考过程"措辞（如"子图被截断"
"已知坑""所有数据已收集完毕，以下是完整分析报告"等），只输出最终结论。

该钩子只接收 ``response_text``，不需要 tool_results / 对话历史，
因此无需 ``pre_llm_call`` 缓存，单钩子即可完成。
"""

import re

# AGENTS.md 第 103 行明令禁止的"内部思考/调试过程"措辞。
# 这些短语代表模型把推理或重试过程泄露给了用户，必须从最终回复中删除。
_FORBIDDEN_PHRASES = [
    "子图被截断",
    "让我用小深度重试",
    "已知坑",
    "数据返回较多，我来提取关键信息",
    "所有数据已收集完毕，以下是完整分析报告",
    "所有数据已收集完毕",
    "数据已收集完毕",
    "让我重新查询",
    "我需要重试",
    "正在重试",
    "让我重试一下",
]


def _redact_internal_thinking(text: str) -> str:
    if not text:
        return text
    out = text
    for phrase in _FORBIDDEN_PHRASES:
        if phrase and phrase in out:
            out = out.replace(phrase, "")
    # 清理因删除产生的多余空白与空行，避免留出版式破洞
    out = re.sub(r"\n{3,}", "\n\n", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\n[ \t]*\n[ \t]*\n", "\n\n", out)
    return out.strip()


def on_transform_llm_output(response_text, session_id=None, model=None, platform=None):
    original = response_text or ""
    redacted = _redact_internal_thinking(original)
    # 仅在确有删改时返回，保持幂等（二次调用时 redacted 已无禁词 → 返回 None）
    if redacted == original:
        return None
    return redacted


def register(ctx):
    ctx.register_hook("transform_llm_output", on_transform_llm_output)
