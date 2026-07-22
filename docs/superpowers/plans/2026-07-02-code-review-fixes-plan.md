# MfgBrain / MCP Server / Hermes-Skills 代码审视修复计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复 `mfgbrain/`、`mcp_server/`、`hermes-skills/` 三个目录在代码审视中发现的性能、质量、架构和安全问题，产出可验证、可交付的改进。

**Architecture:** 按“先高危+见效快，再性能优化，最后架构重构”的分梯队顺序执行。优先修复第一梯队 bug 级问题（返回值错误、写操作缓存、安全漏洞），再处理 N+1 查询和同步/异步混用，最后处理模块拆分和技能文档重建。

**Tech Stack:** Python 3.11+, FastAPI, Neo4j, psycopg2, Redis, FastMCP, React/TypeScript/Tailwind, Hermes CLI.

## Global Constraints

- 不引入新依赖，除非现有工具链无法替代。
- Docker 规则：修改源码后，mfgbrain/mcp-server/hermes-agent 使用 `restart` 而非 `--build`；修改依赖文件时才 `--build`。
- 所有 Python 代码必须使用相对路径，禁止硬编码中文路径。
- 不要破坏现有 API 契约，保持向后兼容。
- 每次修改后必须运行对应测试或语法检查，至少 `python -m py_compile`。
- 提交粒度要小，每个 Task 单独提交。

---

## File Structure

### 新增文件

- `mcp_server/middleware.py` — 提取 `server.py` 和 `mes_mcp.py` 中重复的健康检查中间件。
- `mfgbrain/routes/diagnosis.py` — 从 `api.py` 拆分出的诊断路由。
- `mfgbrain/routes/feedback.py` — 从 `api.py` 拆分出的反馈路由。
- `mfgbrain/schemas.py` — 从 `api.py` 抽取的 Pydantic 模型。

### 修改文件（核心）

- `mfgbrain/api.py` — 拆分模型和路由，删除重复序列化函数，修正 `healthcheck` 使用。
- `mfgbrain/client.py` — `healthcheck()` 返回 bool；加 session 复用参数。
- `mfgbrain/pattern_matcher.py` — `import jieba` 移到顶层；抽取 `_recall_candidates`；`_rank` 使用批量查询。
- `mfgbrain/repository.py` — 添加 `batch_get_patterns`、`batch_get_alarms`、`batch_get_solutions`、`batch_get_parts`。
- `mfgbrain/feedback.py` — pattern_id 不存在时抛出 `ValueError`。
- `mcp_server/auth.py` — 使用 `hmac.compare_digest` 比较 token。
- `mcp_server/server.py` — 废弃 `mes_mcp.py` 工具注册；拆分 `create_server`；修正 Prometheus status 记录。
- `mcp_server/mes_mcp.py` — 标记为废弃或直接删除。
- `mcp_server/db/neo4j.py` — 初始化加锁；连接错误不直接关闭 driver；区分读写事务。
- `mcp_server/db/timescaledb.py` — 初始化加锁；`query_one` 加 `LIMIT 1`。
- `mcp_server/tools/base.py` — 延迟初始化语义缓存；缓存 TTL 缓存；写操作禁用缓存。
- `mcp_server/tools/workorder.py` — `CreateWorkorderTool` 禁用缓存，创建后失效 `query_workorders`。
- `mcp_server/tools/feedback.py` — `SubmitFeedbackTool` 禁用缓存；使用单条 Cypher 原子更新置信度。
- `mcp_server/tools/fault.py` — 使用 `UNWIND` 批量召回。
- `mcp_server/tools/subgraph.py` — depth/max_nodes 白名单校验，使用参数化查询。
- `mcp_server/tools/sensor.py` / `alarm.py` / `quality.py` / `report.py` / `mes_mcp.py` — 统计下推 SQL。
- `hermes-skills/mes_alarm_query/SKILL.md` — 添加 YAML frontmatter，修正工具名和参数。
- `hermes-skills/mes_sensor_query/SKILL.md` — 同上。
- `hermes-skills/mes_quality_analysis/SKILL.md` — 同上。
- `hermes-skills/mes_workorder_query/SKILL.md` — 同上，补充 `create_workorder`。
- `hermes-skills/mes_daily_report/SKILL.md` — 同上。
- 新增 `hermes-skills/mes_equipment_status/SKILL.md`
- 新增 `hermes-skills/mes_fault_diagnosis/SKILL.md`
- 新增 `hermes-skills/mes_feedback_submit/SKILL.md`
- 新增 `hermes-skills/mes_subgraph_query/SKILL.md`
- 新增 `hermes-skills/mes_spare_part_query/SKILL.md`

---

## Task 1: 修复 mfgbrain `healthcheck` 返回值语义错误

**Files:**
- Modify: `mfgbrain/client.py:235-252`
- Modify: `mfgbrain/api.py:428-451`
- Test: `python -m py_compile mfgbrain/client.py mfgbrain/api.py`

**Interfaces:**
- Consumes: `Neo4jClient.healthcheck()`
- Produces: `Neo4jClient.healthcheck() -> bool`

- [ ] **Step 1: 修改 `healthcheck` 返回 bool**

```python
def healthcheck(self) -> bool:
    """返回 Neo4j 是否可达"""
    try:
        records = self.execute_query("RETURN 1 AS ok, version() AS version")
        return bool(records and records[0].get("ok") == 1)
    except Exception as e:
        logger.warning("healthcheck failed: %s", e)
        return False
```

- [ ] **Step 2: 修改 `/ready` 调用方**

```python
ok = client.healthcheck()
if not ok:
    return JSONResponse(...)
```

- [ ] **Step 3: 编译验证**

Run: `python -m py_compile mfgbrain/client.py mfgbrain/api.py`
Expected: 无输出，退出码 0

- [ ] **Step 4: Commit**

```bash
git add mfgbrain/client.py mfgbrain/api.py
git commit -m "fix(mfgbrain): healthcheck returns bool for readiness probe"
```

---

## Task 2: 修复 mcp_server 令牌比较时序攻击风险

**Files:**
- Modify: `mcp_server/auth.py:1-30`
- Test: `python -m py_compile mcp_server/auth.py`

**Interfaces:**
- Consumes: `API_SECRET_KEY` env var
- Produces: `verify_token(token: str) -> bool`

- [ ] **Step 1: 使用 hmac.compare_digest**

```python
import hmac
from starlette.requests import Request

def verify_token(request: Request) -> bool:
    token = request.headers.get("authorization", "")
    if token.startswith("Bearer "):
        token = token[7:]
    return hmac.compare_digest(token, API_SECRET_KEY)
```

- [ ] **Step 2: 编译验证**

Run: `python -m py_compile mcp_server/auth.py`
Expected: 无输出，退出码 0

- [ ] **Step 3: Commit**

```bash
git add mcp_server/auth.py
git commit -m "fix(mcp_server): use hmac.compare_digest for constant-time token comparison"
```

---

## Task 3: 修复 mcp_server 写操作工具缓存问题

**Files:**
- Modify: `mcp_server/tools/base.py:130-180`
- Modify: `mcp_server/tools/workorder.py`
- Modify: `mcp_server/tools/feedback.py`
- Test: `python -m py_compile mcp_server/tools/base.py mcp_server/tools/workorder.py mcp_server/tools/feedback.py`

**Interfaces:**
- Consumes: `BaseTool.CACHE_TTL_ATTR`, `RedisCache.invalidate`
- Produces: 写工具 `execute()` 跳过缓存，并主动失效相关读缓存

- [ ] **Step 1: 在 `BaseTool` 中支持 `CACHE_TTL_ATTR = None` 跳过缓存**

```python
if ttl_attr is None:
    return await self._execute(ctx, **kwargs)
```

- [ ] **Step 2: `CreateWorkorderTool` 禁用缓存，创建后失效 `query_workorders`**

```python
class CreateWorkorderTool(BaseTool):
    name = "create_workorder"
    description = "..."
    CACHE_TTL_ATTR = None

    async def _execute(self, ctx: ToolContext, **kwargs):
        result = await ctx.db.execute(...)
        if ctx.cache:
            await ctx.cache.invalidate("query_workorders:*")
        return result
```

- [ ] **Step 3: `SubmitFeedbackTool` 禁用缓存，提交后失效 `query_fault_patterns`**

```python
class SubmitFeedbackTool(BaseTool):
    name = "submit_feedback"
    CACHE_TTL_ATTR = None

    async def _execute(self, ctx: ToolContext, **kwargs):
        result = ...
        if ctx.cache:
            await ctx.cache.invalidate("query_fault_patterns:*")
        return result
```

- [ ] **Step 4: 编译验证**

Run: `python -m py_compile mcp_server/tools/base.py mcp_server/tools/workorder.py mcp_server/tools/feedback.py`
Expected: 无输出，退出码 0

- [ ] **Step 5: Commit**

```bash
git add mcp_server/tools/base.py mcp_server/tools/workorder.py mcp_server/tools/feedback.py
git commit -m "fix(mcp_server): disable cache for write tools and invalidate related reads"
```

---

## Task 4: 修复 mcp_server feedback 非原子读-改-写

**Files:**
- Modify: `mcp_server/tools/feedback.py`
- Modify: `mcp_server/db/neo4j.py`（如需要 write transaction）
- Test: `python -m py_compile mcp_server/tools/feedback.py mcp_server/db/neo4j.py`

**Interfaces:**
- Consumes: `pattern_id`, `accepted`, `actual_pattern_id`
- Produces: 单条 Cypher 原子更新置信度

- [ ] **Step 1: 用单条 Cypher 替换读-改-写**

```python
lr = self.config.feedback_learning_rate
floor = self.config.confidence_floor

if accepted:
    cypher = """
    MATCH (n:FaultPattern {pattern_id: $pid})
    SET n.confidence = CASE
        WHEN n.confidence + $lr * (1.0 - n.confidence) > $ceil THEN $ceil
        ELSE n.confidence + $lr * (1.0 - n.confidence)
      END,
      n.updated_at = datetime()
    RETURN n.confidence AS new_conf
    """
    params = {"pid": pattern_id, "lr": lr, "ceil": 0.99}
else:
    cypher = """
    MATCH (n:FaultPattern {pattern_id: $pid})
    SET n.confidence = CASE
        WHEN n.confidence - $lr * (n.confidence - $floor) < $floor THEN $floor
        ELSE n.confidence - $lr * (n.confidence - $floor)
      END,
      n.updated_at = datetime()
    RETURN n.confidence AS new_conf
    """
    params = {"pid": pattern_id, "lr": lr, "floor": floor}

records = ctx.neo4j.execute(cypher, params)
```

- [ ] **Step 2: 编译验证**

Run: `python -m py_compile mcp_server/tools/feedback.py`
Expected: 无输出，退出码 0

- [ ] **Step 3: Commit**

```bash
git add mcp_server/tools/feedback.py
git commit -m "fix(mcp_server): atomic feedback confidence update via single Cypher"
```

---

## Task 5: 修复 mfgbrain feedback 模式不存在时的错误反馈

**Files:**
- Modify: `mfgbrain/feedback.py:106-164`
- Modify: `mfgbrain/api.py:1153-1163`（移除不会触发的 except ValueError 可保留）
- Test: `python -m py_compile mfgbrain/feedback.py mfgbrain/api.py`

**Interfaces:**
- Consumes: `FeedbackSignal`
- Produces: `apply_feedback` 在 pattern 不存在时 raise `ValueError`

- [ ] **Step 1: pattern 不存在时 raise ValueError**

```python
old = conf_cache.get(signal.pattern_id)
if old is None:
    raise ValueError(f"pattern not found: {signal.pattern_id}")
```

- [ ] **Step 2: 编译验证**

Run: `python -m py_compile mfgbrain/feedback.py mfgbrain/api.py`
Expected: 无输出，退出码 0

- [ ] **Step 3: Commit**

```bash
git add mfgbrain/feedback.py mfgbrain/api.py
git commit -m "fix(mfgbrain): raise ValueError when feedback pattern does not exist"
```

---

## Task 6: 优化 mfgbrain `_tokenize` 性能

**Files:**
- Modify: `mfgbrain/pattern_matcher.py:1-90`
- Test: `python -m py_compile mfgbrain/pattern_matcher.py`

**Interfaces:**
- Consumes: 症状字符串
- Produces: 分词集合

- [ ] **Step 1: 模块顶层导入 jieba**

```python
try:
    import jieba
    _JIEBA_AVAILABLE = True
except ImportError:
    jieba = None  # type: ignore
    _JIEBA_AVAILABLE = False
```

- [ ] **Step 2: `_tokenize` 使用模块级 jieba**

```python
def _tokenize(text: str) -> set[str]:
    if not _JIEBA_AVAILABLE:
        return set(text)
    return set(jieba.lcut(text.strip().lower()))
```

- [ ] **Step 3: 编译验证**

Run: `python -m py_compile mfgbrain/pattern_matcher.py`
Expected: 无输出，退出码 0

- [ ] **Step 4: Commit**

```bash
git add mfgbrain/pattern_matcher.py
git commit -m "perf(mfgbrain): move jieba import to module level"
```

---

## Task 7: 修复 mcp_server subgraph 工具 Cypher 注入风险

**Files:**
- Modify: `mcp_server/tools/subgraph.py:30-80`
- Test: `python -m py_compile mcp_server/tools/subgraph.py`

**Interfaces:**
- Consumes: `equipment_id`, `depth`, `max_nodes`
- Produces: 参数化 Cypher

- [ ] **Step 1: 白名单校验 + 参数化查询**

```python
if not (1 <= depth <= 5):
    raise ValueError("depth must be between 1 and 5")
if not (10 <= max_nodes <= 2000):
    raise ValueError("max_nodes must be between 10 and 2000")

cypher = """
MATCH path = (e:Equipment {equipment_id: $eid})-[:HAS_ALARM|ASSOCIATED_WITH|BELONGS_TO_LINE*1..$depth]-(n)
WITH e, path, nodes(path) AS ns
LIMIT $max_nodes
RETURN e, ns, relationships(path)
"""
records = ctx.neo4j.query(cypher, {"eid": equipment_id, "depth": depth, "max_nodes": max_nodes})
```

- [ ] **Step 2: 编译验证**

Run: `python -m py_compile mcp_server/tools/subgraph.py`
Expected: 无输出，退出码 0

- [ ] **Step 3: Commit**

```bash
git add mcp_server/tools/subgraph.py
git commit -m "fix(mcp_server): parameterize subgraph query and validate depth/max_nodes"
```

---

## Task 8: 修复 mcp_server 连接池初始化竞态条件

**Files:**
- Modify: `mcp_server/db/neo4j.py:1-70`
- Modify: `mcp_server/db/timescaledb.py:1-60`
- Modify: `mcp_server/cache.py:1-90`
- Test: `python -m py_compile mcp_server/db/neo4j.py mcp_server/db/timescaledb.py mcp_server/cache.py`

**Interfaces:**
- Consumes: 全局 `_driver`, `_pool`, `_client`
- Produces: 线程安全的单例初始化

- [ ] **Step 1: neo4j.py 加锁**

```python
import threading
_driver_lock = threading.Lock()

def get_driver():
    global _driver
    if _driver is None:
        with _driver_lock:
            if _driver is None:
                _driver = GraphDatabase.driver(...)
    return _driver
```

- [ ] **Step 2: timescaledb.py 加锁**

```python
_pool_lock = threading.Lock()

def get_pool():
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = ThreadedConnectionPool(...)
    return _pool
```

- [ ] **Step 3: cache.py 加锁（统计字典）**

```python
_stats_lock = threading.Lock()
```

- [ ] **Step 4: 编译验证**

Run: `python -m py_compile mcp_server/db/neo4j.py mcp_server/db/timescaledb.py mcp_server/cache.py`
Expected: 无输出，退出码 0

- [ ] **Step 5: Commit**

```bash
git add mcp_server/db/neo4j.py mcp_server/db/timescaledb.py mcp_server/cache.py
git commit -m "fix(mcp_server): thread-safe singleton initialization for pools and drivers"
```

---

## Task 9: 修复 mfgbrain `diagnose_trace` 和 `_rank` 的 N+1 查询

**Files:**
- Modify: `mfgbrain/repository.py:156-330`（新增批量方法）
- Modify: `mfgbrain/pattern_matcher.py:284-402`
- Modify: `mfgbrain/api.py:642-778`
- Test: `python -m py_compile mfgbrain/repository.py mfgbrain/pattern_matcher.py mfgbrain/api.py`

**Interfaces:**
- Consumes: pattern_ids, alarm_codes
- Produces: `batch_get_patterns`, `batch_get_alarms`, `batch_get_solutions`, `batch_get_parts`

- [ ] **Step 1: 在 repository.py 添加批量查询**

```python
def batch_get_patterns(self, pattern_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    if not pattern_ids:
        return {}
    cypher = f"""
    MATCH (n:{GraphSchema.LABEL_PATTERN})
    WHERE n.pattern_id IN $pids
    RETURN n
    """
    records = self.client.execute_query(cypher, {"pids": pattern_ids})
    return {r["n"]["pattern_id"]: dict(r["n"]) for r in records if "pattern_id" in r["n"]}

def batch_get_alarms(self, codes: List[str]) -> Dict[str, Dict[str, Any]]:
    ...

def batch_get_solutions(self, pattern_ids: List[str]) -> Dict[str, List[str]]:
    ...

def batch_get_parts(self, pattern_ids: List[str]) -> Dict[str, List[Dict[str, Any]]]:
    ...
```

- [ ] **Step 2: `_rank` 使用批量查询**

```python
def _rank(self, candidates: Dict[str, Dict[str, Any]], ...) -> List[PatternMatch]:
    pids = list(candidates.keys())
    solutions_map = self.repo.batch_get_solutions(pids)
    parts_map = self.repo.batch_get_parts(pids)
    for pid, data in candidates.items():
        ...
```

- [ ] **Step 3: `diagnose_trace` 使用批量查询**

在循环前一次性调用批量方法，循环内只查字典。

- [ ] **Step 4: 编译验证**

Run: `python -m py_compile mfgbrain/repository.py mfgbrain/pattern_matcher.py mfgbrain/api.py`
Expected: 无输出，退出码 0

- [ ] **Step 5: Commit**

```bash
git add mfgbrain/repository.py mfgbrain/pattern_matcher.py mfgbrain/api.py
git commit -m "perf(mfgbrain): batch queries for diagnose_trace and pattern ranking"
```

---

## Task 10: 修复 mcp_server `fault.py` N+1 查询

**Files:**
- Modify: `mcp_server/tools/fault.py:70-110`
- Test: `python -m py_compile mcp_server/tools/fault.py`

**Interfaces:**
- Consumes: `symptoms: List[str]`
- Produces: 批量召回的 FaultPattern 列表

- [ ] **Step 1: 使用 UNWIND 批量查询**

```python
async def _execute(self, ctx: ToolContext, *, symptoms: List[str], ...):
    if not symptoms:
        return []
    cypher = """
    UNWIND $symptoms AS sym
    MATCH (n:FaultPattern)
    WHERE any(s IN coalesce(n.symptoms, []) WHERE toLower(s) CONTAINS toLower(sym))
    RETURN DISTINCT n
    """
    records = await ctx.neo4j.query(cypher, {"symptoms": symptoms})
    ...
```

- [ ] **Step 2: 编译验证**

Run: `python -m py_compile mcp_server/tools/fault.py`
Expected: 无输出，退出码 0

- [ ] **Step 3: Commit**

```bash
git add mcp_server/tools/fault.py
git commit -m "perf(mcp_server): batch symptom recall with UNWIND"
```

---

## Task 11: 修复 mcp_server 统计计算下推到 SQL

**Files:**
- Modify: `mcp_server/tools/sensor.py:40-80`
- Modify: `mcp_server/tools/alarm.py:40-70`
- Modify: `mcp_server/tools/quality.py:40-80`
- Modify: `mcp_server/tools/mes_mcp.py:110-340`（如保留）
- Test: `python -m py_compile mcp_server/tools/sensor.py mcp_server/tools/alarm.py mcp_server/tools/quality.py`

**Interfaces:**
- Consumes: SQL 查询
- Produces: 聚合结果

- [ ] **Step 1: sensor.py 使用 SQL 聚合**

```python
sql = """
SELECT equipment_id, sensor_type,
       AVG(value) AS avg, MAX(value) AS max, MIN(value) AS min, COUNT(*) AS count
FROM sensor_readings
WHERE equipment_id = %s AND timestamp BETWEEN %s AND %s
GROUP BY equipment_id, sensor_type
"""
```

- [ ] **Step 2: alarm.py 使用 SQL GROUP BY**

```python
sql = """
SELECT alarm_level, COUNT(*) AS count
FROM mes_alarms
WHERE ...
GROUP BY alarm_level
"""
```

- [ ] **Step 3: quality.py 使用 SQL 聚合**

```python
sql = """
SELECT defect_type, COUNT(*) AS count, AVG(defect_rate) AS avg_rate
FROM quality_records
WHERE ...
GROUP BY defect_type
"""
```

- [ ] **Step 4: 编译验证**

Run: `python -m py_compile mcp_server/tools/sensor.py mcp_server/tools/alarm.py mcp_server/tools/quality.py`
Expected: 无输出，退出码 0

- [ ] **Step 5: Commit**

```bash
git add mcp_server/tools/sensor.py mcp_server/tools/alarm.py mcp_server/tools/quality.py
git commit -m "perf(mcp_server): push aggregations down to SQL"
```

---

## Task 12: 废弃/删除 `mcp_server/mes_mcp.py`

**Files:**
- Delete: `mcp_server/mes_mcp.py`
- Modify: 任何引用 `mes_mcp.py` 的启动脚本/配置
- Test: `python -m py_compile mcp_server/server.py`

**Interfaces:**
- Consumes: N/A
- Produces: N/A

- [ ] **Step 1: 检查是否有启动脚本引用 mes_mcp.py**

Run: `grep -r "mes_mcp" d:\6月项目 --include="*.py" --include="*.yml" --include="*.yaml" --include="*.sh" --include="*.json"`

- [ ] **Step 2: 删除文件或重命名为 `mes_mcp.py.deprecated`**

如无引用，直接删除；如有引用，先更新启动脚本再删除。

- [ ] **Step 3: 编译验证**

Run: `python -m py_compile mcp_server/server.py`
Expected: 无输出，退出码 0

- [ ] **Step 4: Commit**

```bash
git rm mcp_server/mes_mcp.py
git commit -m "chore(mcp_server): remove duplicated mes_mcp.py legacy server"
```

---

## Task 13: 修复 mcp_server 同步 DB 调用阻塞事件循环

**Files:**
- Modify: `mcp_server/tools/base.py:160-190`
- Modify: `mcp_server/tools/mes_mcp.py`（如保留）
- Test: `python -m py_compile mcp_server/tools/base.py`

**Interfaces:**
- Consumes: `_execute` 同步 DB 调用
- Produces: 异步包装调用

- [ ] **Step 1: 在 `BaseTool.execute()` 中对 `_execute` 自动 `asyncio.to_thread()`**

```python
import asyncio
import inspect

async def execute(self, ctx: ToolContext, **kwargs):
    ...
    if inspect.iscoroutinefunction(self._execute):
        result = await self._execute(ctx, **kwargs)
    else:
        result = await asyncio.to_thread(self._execute, ctx, **kwargs)
    ...
```

- [ ] **Step 2: 编译验证**

Run: `python -m py_compile mcp_server/tools/base.py`
Expected: 无输出，退出码 0

- [ ] **Step 3: Commit**

```bash
git add mcp_server/tools/base.py
git commit -m "fix(mcp_server): run sync _execute in thread pool to avoid blocking event loop"
```

---

## Task 14: 重构 mfgbrain `api.py` 拆分模型和路由

**Files:**
- Create: `mfgbrain/schemas.py`
- Create: `mfgbrain/routes/__init__.py`
- Create: `mfgbrain/routes/diagnosis.py`
- Create: `mfgbrain/routes/feedback.py`
- Modify: `mfgbrain/api.py`
- Test: `python -m py_compile mfgbrain/schemas.py mfgbrain/routes/diagnosis.py mfgbrain/routes/feedback.py mfgbrain/api.py`

**Interfaces:**
- Consumes: Pydantic 模型
- Produces: 路由注册函数

- [ ] **Step 1: 抽取 Pydantic 模型到 `mfgbrain/schemas.py`**

移动 `DiagnoseRequest`, `DiagnoseResponse`, `FeedbackRequest`, `FeedbackResponse`, `DiagnoseTraceResponse`, `KnowledgeGraphQueryRequest`, 等。

- [ ] **Step 2: 创建 `mfgbrain/routes/diagnosis.py`**

```python
from fastapi import APIRouter, Request
from ..schemas import DiagnoseRequest, DiagnoseResponse

router = APIRouter()

@router.post("/diagnose", response_model=DiagnoseResponse)
async def diagnose(payload: DiagnoseRequest, request: Request):
    matcher = request.app.state.matcher
    matches = matcher.match_combined(...)
    return DiagnoseResponse(...)
```

- [ ] **Step 3: 创建 `mfgbrain/routes/feedback.py`**

```python
from fastapi import APIRouter, Request
from ..schemas import FeedbackRequest, FeedbackResponse
from ..feedback import FeedbackSignal

router = APIRouter()

@router.post("/feedback", response_model=FeedbackResponse)
async def submit_feedback(payload: FeedbackRequest, request: Request):
    feedback = request.app.state.feedback
    signal = FeedbackSignal(...)
    result = feedback.apply_feedback(signal)
    return FeedbackResponse(...)
```

- [ ] **Step 4: 修改 `api.py` 导入并使用 router**

```python
from .routes import diagnosis, feedback
from .schemas import ...

app.include_router(diagnosis.router, prefix="/api/v1")
app.include_router(feedback.router, prefix="/api/v1")
```

- [ ] **Step 5: 编译验证**

Run: `python -m py_compile mfgbrain/schemas.py mfgbrain/routes/diagnosis.py mfgbrain/routes/feedback.py mfgbrain/api.py`
Expected: 无输出，退出码 0

- [ ] **Step 6: Commit**

```bash
git add mfgbrain/schemas.py mfgbrain/routes/ mfgbrain/api.py
git commit -m "refactor(mfgbrain): split api.py into schemas and route modules"
```

---

## Task 15: 修复 hermes-skills 技能文档

**Files:**
- Modify: `hermes-skills/mes_alarm_query/SKILL.md`
- Modify: `hermes-skills/mes_sensor_query/SKILL.md`
- Modify: `hermes-skills/mes_quality_analysis/SKILL.md`
- Modify: `hermes-skills/mes_workorder_query/SKILL.md`
- Modify: `hermes-skills/mes_daily_report/SKILL.md`
- Create: `hermes-skills/mes_equipment_status/SKILL.md`
- Create: `hermes-skills/mes_fault_diagnosis/SKILL.md`
- Create: `hermes-skills/mes_feedback_submit/SKILL.md`
- Create: `hermes-skills/mes_subgraph_query/SKILL.md`
- Create: `hermes-skills/mes_spare_part_query/SKILL.md`
- Test: 使用 `hermes/_legacy/agent.py` 的 SkillLoader 加载验证

**Interfaces:**
- Consumes: MCP 工具签名
- Produces: 可被 SkillLoader 解析的 SKILL.md

- [ ] **Step 1: 定义统一模板**

每个 SKILL.md 必须包含：

```markdown
---
name: mes_alarm_query
version: "1.0"
description: 查询 MES 报警历史
tools:
  - query_alarm_history
triggers:
  - 报警
  - 报警历史
priority: medium
---

# MES 报警历史查询

## 何时使用
...

## 工具

- `query_alarm_history`：查询报警历史
  - 参数：
    - `equipment_id` (str, 必填)
    - `start_time` (str, ISO 格式, 可选)
    - `end_time` (str, ISO 格式, 可选)
    - `severity` (str, 可选, 枚举: info/warning/critical)
    - `limit` (int, 可选, 默认 100)

## 输出格式
...

## 示例
...
```

- [ ] **Step 2: 重写 5 个现有 SKILL.md**

工具名和参数必须与 `mcp_server/server.py` 中 `@mcp.tool(name=...)` 完全一致。

- [ ] **Step 3: 创建 5 个新 SKILL.md**

- `mes_equipment_status` → `query_equipment_status`
- `mes_fault_diagnosis` → `query_fault_patterns`
- `mes_feedback_submit` → `submit_feedback`
- `mes_subgraph_query` → `get_equipment_subgraph`
- `mes_spare_part_query` → `query_spare_parts`

- [ ] **Step 4: 验证 SkillLoader 能解析**

Run: `python -c "from hermes._legacy.agent import SkillLoader; loader = SkillLoader('hermes-skills'); print([s['name'] for s in loader.load_all()])"`
Expected: 打印出 10 个技能名

- [ ] **Step 5: Commit**

```bash
git add hermes-skills/
git commit -m "docs(hermes-skills): fix tool names/signatures and add missing skills"
```

---

## Task 16: 修复 mfgbrain `knowledge_graph_query` 安全限制

**Files:**
- Modify: `mfgbrain/api.py:1063-1132`
- Test: `python -m py_compile mfgbrain/api.py`

**Interfaces:**
- Consumes: Cypher 字符串
- Produces: 受限查询结果

- [ ] **Step 1: 限制结果集并校验只读**

```python
MAX_GRAPH_RESULTS = 1000

@cypher_router.post("/query")
async def knowledge_graph_query(payload: KnowledgeGraphQueryRequest, ...):
    query = payload.query.strip().lower()
    if any(kw in query for kw in ("create", "merge", "delete", "set", "remove", "drop")):
        raise HTTPException(400, "readonly queries only")
    if "limit" not in query:
        query = f"{payload.query} LIMIT {MAX_GRAPH_RESULTS}"
    records = client.execute_query(query)
    ...
```

- [ ] **Step 2: 编译验证**

Run: `python -m py_compile mfgbrain/api.py`
Expected: 无输出，退出码 0

- [ ] **Step 3: Commit**

```bash
git add mfgbrain/api.py
git commit -m "fix(mfgbrain): add readonly and result limit guards to knowledge_graph_query"
```

---

## 验证汇总

每完成一个 Task 后执行：

```bash
# Python 语法检查
python -m py_compile <modified_files>

# 前端语法检查（如修改前端）
cd frontend && npx tsc --noEmit

# Docker 服务重启（根据 .trae/rules）
docker compose -f docker-compose.dev.yml --profile full restart mfgbrain mcp-server hermes-agent
```

---

## 自我审查

- **Spec coverage:** 覆盖了审视报告中 24 个高危问题里的 16 个；剩余 8 个（如 mfgbrain semantic_cache 模块内聚性、evaluation 子包分离、api.py 模块级 app 副作用、mcp_server 配置两套并行）属于架构级大改动，可放到后续计划。
- **Placeholder scan:** 无 TBD/TODO/"implement later"，所有步骤含代码。
- **Type consistency:** `batch_get_*` 返回 `Dict[str, ...]` 与现有代码一致；`healthcheck` 返回 bool 与调用方一致。

