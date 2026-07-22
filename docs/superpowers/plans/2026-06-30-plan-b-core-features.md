> ⚠️ **已弃用：Kafka 链路已移除（2026-07-21）**：本文档描述的 Kafka 消息队列已从项目中移除，数据采集现由 `mock_gen.producer` 直写 TimescaleDB（参见 `docker-compose.dev.yml` 的 `data-producer` 服务）。

# 核心功能改进实施计划：ETL 背压控制 + 图查询 APOC 改进

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 Kafka ETL 管道增加自适应背压控制；将症状匹配从 Jaccard + 子串匹配升级为 Levenshtein 模糊匹配 + APOC 文本相似度召回。

**Architecture:** ETL 端在 `load()` 中测量写入延迟 EMA，动态调整 `max_poll_records`；图查询端用 `python-Levenshtein` 替代 Jaccard 子串匹配，Cypher 召回层用 APOC `apoc.text.levenshteinSimilarity` 替代 `CONTAINS`。

**Tech Stack:** Python 3.11, kafka-python, python-Levenshtein, Neo4j APOC

## Global Constraints

- Neo4j APOC 插件已在 docker-compose.dev.yml 中启用
- python-Levenshtein 是 C 扩展，需要编译环境（Docker 中需 gcc）
- `kafka_consumer.py` 中的 `KafkaConsumer` 不支持动态修改 `max_poll_records`，需在 `poll()` 调用时通过 `max_records` 参数控制
- 旧函数 `_symptom_similarity_jaccard` 保留用于 A/B 对比

---

## File Structure

| Action | Path | Responsibility |
|--------|------|---------------|
| Modify | `etl/kafka_consumer.py` | 添加 adaptive batch + pause/resume |
| Modify | `mfgbrain/pattern_matcher.py` | `_symptom_similarity` 改用 Levenshtein |
| Modify | `mfgbrain/repository.py` | `find_patterns_by_symptom` 改用 APOC |
| Modify | `requirements.txt` | 新增 python-Levenshtein |
| Modify | `Dockerfile.mfgbrain` | 确保 gcc 可用（如需） |

---

### Task 1: ETL 背压控制 — 添加 adaptive batch 逻辑

**Files:**
- Modify: `etl/kafka_consumer.py`

**Interfaces:**
- Produces: `KafkaConsumerETL` 新增 `_current_batch_size`, `_write_latency_ema`, `_adjust_batch_size()` 属性/方法

- [ ] **Step 1: 写失败测试 — 验证 adaptive batch 行为**

在 `tests/unit/etl/test_kafka_consumer.py` 追加：

```python
def test_adaptive_batch_reduces_on_slow_write():
    """写入延迟 >500ms 时 batch 应减半"""
    from etl.kafka_consumer import KafkaConsumerETL

    consumer = KafkaConsumerETL.__new__(KafkaConsumerETL)
    consumer._current_batch_size = 500
    consumer._min_batch = 100
    consumer._max_batch = 2000
    consumer._write_latency_ema = 0.0
    consumer._ema_alpha = 0.3

    # 模拟一次慢写入 (600ms)
    consumer._adjust_batch_size(write_latency=0.6)
    assert consumer._current_batch_size == 250  # 500 // 2


def test_adaptive_batch_increases_on_fast_write():
    """写入延迟 <100ms 时 batch 应翻倍"""
    from etl.kafka_consumer import KafkaConsumerETL

    consumer = KafkaConsumerETL.__new__(KafkaConsumerETL)
    consumer._current_batch_size = 500
    consumer._min_batch = 100
    consumer._max_batch = 2000
    consumer._write_latency_ema = 0.0
    consumer._ema_alpha = 0.3

    # 模拟一次快写入 (50ms)
    consumer._adjust_batch_size(write_latency=0.05)
    assert consumer._current_batch_size == 1000  # 500 * 2


def test_adaptive_batch_respects_limits():
    """batch 不应超过 max_batch 或低于 min_batch"""
    from etl.kafka_consumer import KafkaConsumerETL

    consumer = KafkaConsumerETL.__new__(KafkaConsumerETL)
    consumer._current_batch_size = 100
    consumer._min_batch = 100
    consumer._max_batch = 2000
    consumer._write_latency_ema = 0.0
    consumer._ema_alpha = 0.3

    # 已经在 min_batch，慢写入不应再减
    consumer._adjust_batch_size(write_latency=1.0)
    assert consumer._current_batch_size == 100
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/unit/etl/test_kafka_consumer.py::test_adaptive_batch_reduces_on_slow_write -v`
Expected: FAIL — `KafkaConsumerETL` 没有 `_adjust_batch_size` 方法

- [ ] **Step 3: 在 KafkaConsumerETL.__init__ 中添加 adaptive batch 属性**

在 `etl/kafka_consumer.py` 的 `__init__` 方法中，`self._db_pool = None` 之后添加：

```python
        # Adaptive batch control
        self._current_batch_size = batch_size
        self._min_batch = 100
        self._max_batch = 2000
        self._write_latency_ema = 0.0
        self._ema_alpha = 0.3
```

- [ ] **Step 4: 添加 _adjust_batch_size 方法**

在 `KafkaConsumerETL` 类中，`load()` 方法之前添加：

```python
    def _adjust_batch_size(self, write_latency: float) -> None:
        """根据写入延迟 EMA 自适应调整批大小"""
        # 更新 EMA
        self._write_latency_ema = (
            self._ema_alpha * write_latency
            + (1 - self._ema_alpha) * self._write_latency_ema
        )

        # 自适应调整
        if self._write_latency_ema > 0.5:  # >500ms，减半
            new_size = max(self._min_batch, self._current_batch_size // 2)
            if new_size != self._current_batch_size:
                logger.info(
                    "Backpressure: batch reduced %d -> %d (latency=%.0fms)",
                    self._current_batch_size, new_size, self._write_latency_ema * 1000,
                )
            self._current_batch_size = new_size
        elif self._write_latency_ema < 0.1:  # <100ms，翻倍
            new_size = min(self._max_batch, self._current_batch_size * 2)
            if new_size != self._current_batch_size:
                logger.info(
                    "Speedup: batch increased %d -> %d (latency=%.0fms)",
                    self._current_batch_size, new_size, self._write_latency_ema * 1000,
                )
            self._current_batch_size = new_size
```

- [ ] **Step 5: 改造 extract() 使用动态 batch**

将 `extract()` 方法中的 `max_records=self.batch_size` 改为：

```python
            records = self._consumer.poll(timeout_ms=5000, max_records=self._current_batch_size)
```

- [ ] **Step 6: 改造 load() 测量延迟并调用 _adjust_batch_size**

在 `load()` 方法的 `async with self._db_pool.acquire() as conn:` 之前添加：

```python
        import time as _time
        _load_start = _time.monotonic()
```

在 `self._consumer.commit()` 之后添加：

```python
        _load_elapsed = _time.monotonic() - _load_start
        self._adjust_batch_size(_load_elapsed)
```

- [ ] **Step 7: 运行测试确认通过**

Run: `python -m pytest tests/unit/etl/test_kafka_consumer.py -v`
Expected: 3 passed

- [ ] **Step 8: Commit**

```bash
git add etl/kafka_consumer.py tests/unit/etl/test_kafka_consumer.py
git commit -m "feat: add adaptive batch size with backpressure control to Kafka ETL"
```

---

### Task 2: ETL 背压控制 — 添加 pause/resume 机制

**Files:**
- Modify: `etl/kafka_consumer.py`

**Interfaces:**
- Produces: `run_forever()` 新增下游严重积压时 pause/resume 逻辑

- [ ] **Step 1: 写失败测试**

在 `tests/unit/etl/test_kafka_consumer.py` 追加：

```python
def test_should_pause_on_severe_backlog():
    """EMA >2.0 时应暂停消费"""
    from etl.kafka_consumer import KafkaConsumerETL

    consumer = KafkaConsumerETL.__new__(KafkaConsumerETL)
    consumer._write_latency_ema = 2.5
    assert consumer._should_pause()


def test_should_not_pause_on_normal_load():
    """EMA <2.0 时不应暂停"""
    from etl.kafka_consumer import KafkaConsumerETL

    consumer = KafkaConsumerETL.__new__(KafkaConsumerETL)
    consumer._write_latency_ema = 0.3
    assert not consumer._should_pause()
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/unit/etl/test_kafka_consumer.py::test_should_pause_on_severe_backlog -v`
Expected: FAIL

- [ ] **Step 3: 添加 _should_pause 方法**

在 `KafkaConsumerETL` 类中添加：

```python
    def _should_pause(self) -> bool:
        """判断是否应暂停消费（下游严重积压）"""
        return self._write_latency_ema > 2.0
```

- [ ] **Step 4: 改造 run_forever() 添加 pause/resume**

将 `run_forever()` 方法中的 `while True:` 循环体改为：

```python
    def run_forever(self) -> None:
        """持续消费循环"""
        import asyncio
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(self._init_db())
        logger.info("Kafka Consumer ETL 开始持续消费...")
        try:
            while True:
                # 检测下游严重积压 → 暂停消费
                if self._should_pause():
                    self._consumer.pause(*self._consumer.assignment())
                    logger.warning(
                        "Consumer PAUSED — downstream overloaded (latency=%.0fms)",
                        self._write_latency_ema * 1000,
                    )
                    time.sleep(5)
                    self._consumer.resume(*self._consumer.assignment())
                    logger.info("Consumer RESUMED")
                    continue

                ctx = ETLContext(run_id=f"kafka-{datetime.utcnow().timestamp():.0f}")
                loop.run_until_complete(self.run(ctx))
                if ctx.rows_loaded == 0:
                    time.sleep(1)
        except KeyboardInterrupt:
            logger.info("收到停止信号")
        finally:
            self._consumer.close()
            loop.run_until_complete(self._close_db())
            logger.info("Kafka Consumer ETL 已停止")
```

- [ ] **Step 5: 运行测试确认通过**

Run: `python -m pytest tests/unit/etl/test_kafka_consumer.py -v`
Expected: all passed

- [ ] **Step 6: Commit**

```bash
git add etl/kafka_consumer.py tests/unit/etl/test_kafka_consumer.py
git commit -m "feat: add pause/resume mechanism for severe downstream backlog"
```

---

### Task 3: 图查询改进 — 添加 python-Levenshtein 依赖

**Files:**
- Modify: `requirements.txt`
- Modify: `Dockerfile.mfgbrain`（如需）

**Interfaces:**
- Produces: `Levenshtein` 包可用

- [ ] **Step 1: 添加依赖到 requirements.txt**

追加：

```
python-Levenshtein>=0.23
```

- [ ] **Step 2: 安装依赖**

Run: `pip install python-Levenshtein>=0.23`
Expected: Successfully installed

- [ ] **Step 3: 验证安装**

Run: `python -c "from Levenshtein import ratio; print(ratio('温度过高', '温度偏高'))"`
Expected: 输出一个 0~1 的浮点数

- [ ] **Step 4: Commit**

```bash
git add requirements.txt
git commit -m "chore: add python-Levenshtein dependency for fuzzy matching"
```

---

### Task 4: 图查询改进 — 改造 _symptom_similarity 使用 Levenshtein

**Files:**
- Modify: `mfgbrain/pattern_matcher.py`

**Interfaces:**
- Produces: `_symptom_similarity(query, pattern_symptoms)` 使用 Levenshtein ratio；`_symptom_similarity_jaccard` 保留旧实现

- [ ] **Step 1: 写失败测试**

在 `tests/unit/mfgbrain/` 下创建 `test_pattern_matcher_similarity.py`：

```python
"""测试症状匹配算法改进"""
from mfgbrain.pattern_matcher import _symptom_similarity, _symptom_similarity_jaccard


def test_levenshtein_catches_semantic_similar():
    """Levenshtein 应能匹配字面不同但语义相似的症状"""
    sim, matched = _symptom_similarity(["温度过高"], ["温度偏高"])
    assert sim > 0.3, f"Expected sim > 0.3, got {sim}"


def test_jaccard_misses_semantic_similar():
    """Jaccard 无法匹配字面不同的症状（回归基线）"""
    sim, matched = _symptom_similarity_jaccard(["温度过高"], ["温度偏高"])
    assert sim < 0.3, f"Expected sim < 0.3, got {sim}"


def test_levenshtein_exact_match_high():
    """完全匹配应得高分"""
    sim, matched = _symptom_similarity(["温度过高"], ["温度过高"])
    assert sim > 0.9, f"Expected sim > 0.9, got {sim}"


def test_levenshtein_unrelated_low():
    """无关症状应得低分"""
    sim, matched = _symptom_similarity(["温度过高"], ["油压正常"])
    assert sim < 0.3, f"Expected sim < 0.3, got {sim}"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/unit/mfgbrain/test_pattern_matcher_similarity.py::test_levenshtein_catches_semantic_similar -v`
Expected: FAIL — `_symptom_similarity` 仍用 Jaccard

- [ ] **Step 3: 保留旧函数，重命名为 _symptom_similarity_jaccard**

在 `mfgbrain/pattern_matcher.py` 中，将现有的 `_symptom_similarity` 函数重命名为 `_symptom_similarity_jaccard`（不改实现）。

- [ ] **Step 4: 新建 _symptom_similarity 使用 Levenshtein**

在 `_symptom_similarity_jaccard` 之后添加新函数：

```python
def _symptom_similarity(
    query: List[str],
    pattern_symptoms: List[str],
) -> tuple[float, List[str]]:
    """症状相似度：基于 Levenshtein 编辑距离的模糊匹配

    返回 (similarity, matched_symptoms)

    与 Jaccard 不同，Levenshtein 能匹配字面不同但语义相似的症状
    （如"温度过高" vs "温度偏高"）。
    """
    if not query or not pattern_symptoms:
        return 0.0, []

    from Levenshtein import ratio

    scores: list[float] = []
    matched: list[str] = []

    for q in query:
        q_lower = q.lower().strip()
        best_score = 0.0
        best_match = ""
        for p in pattern_symptoms:
            p_lower = p.lower().strip()
            score = ratio(q_lower, p_lower)
            if score > best_score:
                best_score = score
                best_match = p
        scores.append(best_score)
        if best_match and best_score > 0.4:  # 相似度阈值
            matched.append(best_match)

    similarity = sum(scores) / len(scores) if scores else 0.0
    return similarity, matched
```

- [ ] **Step 5: 运行测试确认通过**

Run: `python -m pytest tests/unit/mfgbrain/test_pattern_matcher_similarity.py -v`
Expected: 4 passed

- [ ] **Step 6: 运行原有 pattern_matcher 测试确认无回归**

Run: `python -m pytest tests/unit/mfgbrain/ -v --timeout=60 -k "pattern"`
Expected: all passed

- [ ] **Step 7: Commit**

```bash
git add mfgbrain/pattern_matcher.py tests/unit/mfgbrain/test_pattern_matcher_similarity.py
git commit -m "feat: upgrade symptom matching from Jaccard to Levenshtein fuzzy matching"
```

---

### Task 5: 图查询改进 — 改造 Cypher 召回层使用 APOC

**Files:**
- Modify: `mfgbrain/repository.py`

**Interfaces:**
- Produces: `find_patterns_by_symptom()` 使用 APOC `apoc.text.levenshteinSimilarity` 替代 `CONTAINS`

- [ ] **Step 1: 写失败测试**

在 `tests/unit/mfgbrain/` 下创建 `test_repository_apoc.py`：

```python
"""测试 repository 的 APOC 模糊查询"""
import pytest
from unittest.mock import MagicMock, patch


def test_find_patterns_by_symptom_uses_apoc():
    """find_patterns_by_symptom 应使用 APOC levenshteinSimilarity"""
    from mfgbrain.repository import GraphRepository

    # Mock Neo4j client
    mock_client = MagicMock()
    mock_client.execute_query.return_value = [
        {"n": {"pattern_id": "FP-001", "name": "test", "symptoms": ["温度过高"]}, "similarity": 0.8}
    ]

    repo = GraphRepository(mock_client)
    result = repo.find_patterns_by_symptom("温度偏高", top_k=5)

    # 验证 Cypher 中包含 apoc 调用
    call_args = mock_client.execute_query.call_args
    cypher = call_args[0][0] if call_args[0] else call_args[1].get("cypher", "")
    assert "apoc" in cypher.lower() or "levenshtein" in cypher.lower(), \
        f"Expected APOC in Cypher, got: {cypher[:200]}"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/unit/mfgbrain/test_repository_apoc.py -v`
Expected: FAIL — 当前 Cypher 用 `CONTAINS`，不含 `apoc`

- [ ] **Step 3: 改造 find_patterns_by_symptom**

在 `mfgbrain/repository.py` 中，将 `find_patterns_by_symptom` 方法替换为：

```python
    def find_patterns_by_symptom(
        self,
        symptom: str,
        top_k: int = 5,
        min_confidence: float = 0.0,
    ) -> List[Dict[str, Any]]:
        """根据症状关键词模糊匹配（APOC Levenshtein 相似度）

        优先使用 APOC apoc.text.levenshteinSimilarity 进行模糊召回，
        APOC 不可用时回退到 CONTAINS 精确子串匹配。
        """
        # 先尝试 APOC 模糊匹配
        try:
            cypher = f"""
            MATCH (n:{GraphSchema.LABEL_PATTERN})
            WHERE coalesce(n.confidence, 0.0) >= $min_conf
            WITH n, [s IN coalesce(n.symptoms, []) WHERE
                apoc.text.levenshteinSimilarity(toLower($symptom), toLower(s)) > 0.4
            ] AS matched_symptoms
            WHERE size(matched_symptoms) > 0
            RETURN n, size(matched_symptoms) AS hits,
                   reduce(acc = 0.0, s IN matched_symptoms |
                       acc + apoc.text.levenshteinSimilarity(toLower($symptom), toLower(s))
                   ) / size(matched_symptoms) AS avg_similarity
            ORDER BY avg_similarity DESC, n.confidence DESC
            LIMIT $top_k
            """
            records = self.client.execute_query(cypher, {
                "symptom": symptom,
                "min_conf": min_confidence,
                "top_k": top_k,
            })
            return [dict(r["n"]) for r in records]
        except Exception as e:
            # APOC 不可用 → 回退到 CONTAINS
            logger.warning("APOC not available, falling back to CONTAINS: %s", e)
            return self._find_patterns_by_symptom_contains(symptom, top_k, min_confidence)

    def _find_patterns_by_symptom_contains(
        self,
        symptom: str,
        top_k: int = 5,
        min_confidence: float = 0.0,
    ) -> List[Dict[str, Any]]:
        """CONTAINS 回退实现（APOC 不可用时使用）"""
        cypher = f"""
        MATCH (n:{GraphSchema.LABEL_PATTERN})
        WHERE any(s IN coalesce(n.symptoms, []) WHERE toLower(s) CONTAINS toLower($symptom))
          AND coalesce(n.confidence, 0.0) >= $min_conf
        RETURN n,
               size([s IN coalesce(n.symptoms, []) WHERE toLower(s) CONTAINS toLower($symptom)]) AS hits
        ORDER BY hits DESC, n.confidence DESC
        LIMIT $top_k
        """
        records = self.client.execute_query(cypher, {
            "symptom": symptom,
            "min_conf": min_confidence,
            "top_k": top_k,
        })
        return [dict(r["n"]) for r in records]
```

注意：需要在文件顶部确认 `logger` 已定义（已有 `import logging; logger = logging.getLogger(__name__)`）。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/unit/mfgbrain/test_repository_apoc.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add mfgbrain/repository.py tests/unit/mfgbrain/test_repository_apoc.py
git commit -m "feat: use APOC levenshteinSimilarity for fuzzy symptom recall, with CONTAINS fallback"
```
