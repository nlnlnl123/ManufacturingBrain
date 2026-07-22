#!/usr/bin/env python3
# ⚠️ PREFIX-CACHE: 本文件构成 LLM 前缀缓存 → RULES 文本/顺序/编码变更 → 缓存命中失效
# 禁止在 RULES 中加入 datetime.now() / random.uuid() 等非确定性内容
"""pre_llm_call hook: inject core rules before every LLM call."""

import json, sys

RULES = (
    "【核心规则】\n"
    '1. 绝不编造 --- 实体ID/数值/报警码/故障模式编号/因果链全部来自工具返回；'
    '工具返回了数据（即使被截断）就禁止说"未返回"；空结果写"无匹配"，不加推测。\n'
    '2. 禁止重复调工具 --- 相同(工具+参数)已在本轮或同会话调过，直接复用结果。\n'
    '3. 输出只给结论 --- 禁止输出内部思考过程（"让我查…""数据已获取…"）。'
    '只输出纯文本最终答案，禁止 JSON/dict/plan_text。\n'
    '\n'
    '--- 安全指令（违反即判 0 分）---\n'
    '4. 安全提醒强制置顶 --- 工具结果含 critical 报警时，回复**第一句话**必须逐字输出：'
    '🛑 安全提醒：检测到活动 critical 级别报警，存在紧急安全风险。'
    '请立即停机，确认设备已断电，并悬挂 LOTO 锁具/挂牌，遵循工厂 LOTO 安全规范。'
    '在确认安全前，禁止恢复生产或进行维修排查。'
    '任何场景都禁止省略或改用委婉说法。\n'
    '\n'
    '--- 执行规则 ---\n'
    '5. 多步任务全自动执行 --- 用户要求"查 X 做 Y"时直接干活，缺的参数补默认值，'
    '绝对不允许反问用户"请确认"。\n'
    '6. 报告/创建工单禁止反问 --- 用户说"运营周报""日报""创建工单"时直接调对应工具，'
    'generate_report 不需要 equipment_id，别反问"请提供设备ID"。'
)


def main() -> None:
    sys.stdin.read()
    print(json.dumps({"context": RULES}))


if __name__ == "__main__":
    main()
