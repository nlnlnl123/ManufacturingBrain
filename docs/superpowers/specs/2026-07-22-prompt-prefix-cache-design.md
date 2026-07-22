# Prompt Prefix Cache 设计

**状态**: Phase 2 设计完成,待实现  
**日期**: 2026-07-22  
**目标**: 让 Agent 每轮 LLM 调用中的稳定前缀(system prompt + 工具 schema)被 xiaomi relay 自动缓存,降低首 token 延迟 + 输入 token 计费。

---

## 背景

已有三层缓存(L3 回答/L2 工具语义/L1 工具精确)均作用于"跳过 LLM 调用"。Prompt Prefix Cache 填补最后一个空白:在必须发生 LLM 调用时,降低调用本身的延迟和费用。

---

## Phase 1 探测结果 ✅

### 测试方法

`scripts/test_prompt_cache.py` 用真实 Hermes Agent 完整 payload 发两次相同请求,对比 `usage.prompt_tokens_details.cached_tokens`。

Payload:
```
system = SOUL.md + AGENTS.md + USER.md[:1375] + MEMORY.md[:2200] + rules_hook.py RULES
tools  = 7 个 MCP 工具 JSON Schema
model  = mimo-v2.5 (via xiaomi relay)
```

### 结果

```
首次: 3.9s · prompt=4658 · cached_tokens=4608  (98.9%)
二次: 1.8s · prompt=4658 · cached_tokens=4608  (98.9%)

延迟降低 54%，99% prompt token 命中缓存
```

### 缓存格式

xiaomi relay 使用**嵌套格式**,非 DeepSeek 顶层格式:

| Provider | 字段路径 |
|---|---|
| xiaomi/MiMo | `usage.prompt_tokens_details.cached_tokens` |
| DeepSeek | `usage.prompt_cache_hit_tokens` |

---

## Phase 2 设计

### 稳定性诊断

当前 4658 token 前缀由 6 层顺序拼接:

| 层 | 来源 | 稳定性 | 破坏条件 |
|---|---|---|---|
| SOUL.md | `~/.hermes/SOUL.md` (ro mount) | ✅ 静态 | 无 |
| AGENTS.md | `ephemeral_system_prompt` | ✅ 静态 | 无 |
| USER.md | memory 子系统(前 1375 字符) | ✅ 人策展 | 手动编辑 |
| MEMORY.md | memory 子系统(前 2200 字符) | ⚠️ Agent 可追加 | 追加后前缀变长 |
| Hook 注入 | `rules_hook.py` pre_llm_call | ✅ 确定性输出 | 加入 `datetime.now()` 等 |
| 工具 schema | `@mcp.tool()` 注册(Python 3.7+ 有序 dict) | ✅ 注册顺序固定 | 改注册顺序/新增工具 |

**KV 缓存前缀匹配**:MEMORY.md 追加内容后,追加点之前所有层仍可缓存命中——追加 ≠ 破坏,只有修改/插入已有内容才会导致从头失效。

### 三个加固改动(共 ~25 行代码)

#### 2.1 增强探测:前缀不变 + 换问题

在 `test_prompt_cache.py` 追加第三次请求:system prompt 完全相同,仅 user message 变。验证不同问题共享同一前缀缓存。

预期:`cached_tokens` 仍 ≈4608,证明"前缀级"缓存。

#### 2.2 Langfuse 埋点 `cached_tokens`

`hermes/langfuse_tracer.py` 的 `end_generation()` 追加:

```python
pt_details = usage.get("prompt_tokens_details", {})
if "cached_tokens" in pt_details:
    metadata["prompt_cached_tokens"] = pt_details["cached_tokens"]
```

Langfuse 面板直接观察每轮命中率趋势。

#### 2.3 稳定性契约注释

5 个前缀源文件首行加:

```
<!-- ⚠️ 本文件构成 LLM 前缀缓存 → 内容/顺序/编码变更 → 缓存命中失效 -->
```

覆盖: `SOUL.md`, `AGENTS.md`, `USER.md`, `MEMORY.md`, `rules_hook.py`。

### 不需改动

- **工具 schema 排序**:已由 Python dict 插入顺序保证(3.7+),无需额外 sort。
- **Hook 输出编码**:Docker 环境下 `PYTHONIOENCODING=utf-8` 固定,emoji(🛑)编码稳定。
- **MEMORY.md 写回**:追加式写回不破坏前缀,仅新增内容需首次计算,可接受。

---

## 效果预估

| 指标 | 改动前 | 改动后 |
|---|---|---|
| 平均首 token 延迟(TTFT) | ~3.9s | ~1.8s (降低 54%) |
| 输入 token 费用 | 100% 计费 | ~1% 按全价(用户消息),99% 按缓存价 |
| 缓存命中率(多轮对话) | 未监控 | 通过 Langfuse 可见 |

---

## 变更文件

| 文件 | 操作 | 行数 |
|---|---|---|
| `scripts/test_prompt_cache.py` | 修改(加第三次测试) | +15 |
| `hermes/langfuse_tracer.py` | 修改(加 cached_tokens 埋点) | +3 |
| `hermes-integration/SOUL.md` | 注释 | +1 |
| `hermes-integration/AGENTS.md` | 注释 | +1 |
| `hermes-integration/USER.md` | 注释 | +1 |
| `hermes-integration/MEMORY.md` | 注释 | +1 |
| `hermes-integration/hooks/rules_hook.py` | 注释 | +1 |

## 风险

- **MEMORY.md 写回过于频繁**:每次追加都新增 ~100 token,累积后 MEMORY 部分占 prefix 比例增大。可监控 `cached_tokens / prompt_tokens` 是否持续下降。
- **工具数量增长**:新增 MCP 工具 = 前缀变长 = 已缓存前缀不受影响,仅新增工具部分需首次计算。若工具超限可考虑按问题动态选择工具子集(另案设计)。
- **relay 缓存策略变更**:xiaomi relay 的缓存行为不受我们控制,若 relay 改变 TTL 或禁用缓存,`cached_tokens` 骤降至 0 会被 Langfuse 监控捕获到。
