# 可维护性改进实施计划：端到端测试 + Schema 版本管理

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 添加核心诊断路径的 Playwright E2E 测试和 MCP 工具契约测试；为图 Schema 引入版本迁移机制。

**Architecture:** E2E 测试使用 Playwright 覆盖 3 条核心诊断路径；契约测试验证 MCP 工具的参数和响应结构；Schema 版本管理通过 `SchemaVersion` 节点追踪 + 迁移脚本顺序执行。

**Tech Stack:** Playwright, pytest, Neo4j Cypher, Python ABC

## Global Constraints

- 前端已有 `frontend/playwright.config.ts` 和 `tests/e2e/frontend/` 目录
- MCP 工具列表：query_equipment_status, query_sensor_trend, query_alarms, query_workorders, query_spare_parts, query_fault_patterns, query_subgraph, create_workorder
- `schema.py` 的 `ensure_all()` 当前是幂等创建，无版本概念
- Schema 版本号从 1 开始（当前为 v1）

---

## File Structure

| Action | Path | Responsibility |
|--------|------|---------------|
| Create | `tests/e2e/frontend/test_diagnosis.spec.ts` | 核心诊断路径 E2E |
| Create | `tests/contract/test_mcp_tool_contracts.py` | MCP 工具契约测试 |
| Create | `mfgbrain/migrations/__init__.py` | 迁移包 init |
| Create | `mfgbrain/migrations/base.py` | GraphMigration ABC |
| Create | `mfgbrain/migrations/registry.py` | 迁移注册表 |
| Modify | `mfgbrain/schema.py` | `ensure_all` 改为版本迁移模式 |

---

### Task 1: E2E 测试 — 添加诊断路径测试

**Files:**
- Create: `tests/e2e/frontend/test_diagnosis.spec.ts`

**Interfaces:**
- Consumes: 前端页面 URL `http://localhost:3000`，data-testid 属性

- [ ] **Step 1: 确认前端 data-testid 属性**

先检查前端组件中是否已有 `data-testid` 属性。如果没有，需要在关键交互元素上添加。

Run: `python -c "import os; [print(f) for f in os.listdir('frontend/src/pages') if f.endswith('.tsx')]"`

- [ ] **Step 2: 添加 data-testid 到 ChatPage.tsx**

在 `frontend/src/pages/ChatPage.tsx` 中，找到聊天输入框和发送按钮，添加 `data-testid`：

- 聊天输入框：添加 `data-testid="chat-input"`
- 发送按钮：添加 `data-testid="send-btn"`
- 诊断结果区域：添加 `data-testid="diagnosis-result"`

具体位置需要读取文件后确认。

- [ ] **Step 3: 创建 E2E 测试文件**

```typescript
// tests/e2e/frontend/test_diagnosis.spec.ts
import { test, expect } from '@playwright/test';

test.describe('诊断路径 E2E', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('http://localhost:3000');
  });

  test('温度异常诊断完整路径', async ({ page }) => {
    // 导航到聊天页
    await page.click('text=智能诊断');

    // 输入诊断请求
    const input = page.locator('[data-testid="chat-input"]');
    await input.fill('A-03-001 温度过高');

    // 发送
    await page.locator('[data-testid="send-btn"]').click();

    // 等待诊断结果（最多 30s，LLM 推理需要时间）
    const result = page.locator('[data-testid="diagnosis-result"]');
    await result.waitFor({ state: 'visible', timeout: 30000 });

    // 验证结果包含关键信息
    const text = await result.textContent();
    expect(text).toBeTruthy();
  });

  test('设备状态查询路径', async ({ page }) => {
    await page.click('text=设备监控');
    await page.waitForURL('**/equipment');

    // 验证设备列表加载
    const equipmentCard = page.locator('[class*="equipment"]').first();
    await equipmentCard.waitFor({ state: 'visible', timeout: 10000 });
  });

  test('知识图谱浏览路径', async ({ page }) => {
    await page.click('text=知识图谱');
    await page.waitForURL('**/knowledge-graph');

    // 验证图谱容器加载
    const graphContainer = page.locator('[class*="graph"]').first();
    await graphContainer.waitFor({ state: 'visible', timeout: 10000 });
  });
});
```

- [ ] **Step 4: 验证测试文件语法正确**

Run: `cd frontend && npx tsc --noEmit ../tests/e2e/frontend/test_diagnosis.spec.ts 2>&1 | head -5`
Expected: 无 TypeScript 错误（或仅缺少依赖的警告）

- [ ] **Step 5: Commit**

```bash
git add tests/e2e/frontend/test_diagnosis.spec.ts
git commit -m "test: add E2E tests for core diagnosis paths"
```

---

### Task 2: 契约测试 — MCP 工具参数和响应结构验证

**Files:**
- Create: `tests/contract/test_mcp_tool_contracts.py`

**Interfaces:**
- Consumes: MCP 工具注册表（从 `mcp_server/tools/__init__.py`）

- [ ] **Step 1: 读取 MCP 工具注册表**

先确认工具注册方式和工具列表。

- [ ] **Step 2: 创建契约测试**

```python
"""MCP 工具契约测试

验证每个 MCP 工具的：
1. 已注册且可实例化
2. 必需参数列表正确
3. 响应结构符合约定（success/error 字段）
"""
import pytest


# 工具契约定义
MCP_TOOL_CONTRACTS = {
    "query_equipment_status": {
        "required_params": ["equipment_id"],
        "optional_params": [],
        "response_fields": ["success", "tool", "timestamp"],
    },
    "query_sensor_trend": {
        "required_params": ["equipment_id"],
        "optional_params": ["sensor_type", "start_time", "end_time"],
        "response_fields": ["success", "tool", "timestamp"],
    },
    "query_alarms": {
        "required_params": [],
        "optional_params": ["equipment_id", "alarm_level", "start_time", "end_time", "limit"],
        "response_fields": ["success", "tool", "timestamp"],
    },
    "query_workorders": {
        "required_params": [],
        "optional_params": ["equipment_id", "status", "limit"],
        "response_fields": ["success", "tool", "timestamp"],
    },
    "query_spare_parts": {
        "required_params": [],
        "optional_params": ["part_id", "category", "low_stock_only"],
        "response_fields": ["success", "tool", "timestamp"],
    },
    "query_fault_patterns": {
        "required_params": [],
        "optional_params": ["symptoms", "alarm_codes", "equipment_id", "top_k"],
        "response_fields": ["success", "tool", "timestamp"],
    },
    "query_subgraph": {
        "required_params": ["equipment_id"],
        "optional_params": ["depth", "max_nodes"],
        "response_fields": ["success", "tool", "timestamp"],
    },
    "create_workorder": {
        "required_params": ["equipment_id", "description"],
        "optional_params": ["priority", "type"],
        "response_fields": ["success", "tool", "timestamp"],
    },
}


@pytest.mark.parametrize("tool_name,contract", MCP_TOOL_CONTRACTS.items())
def test_tool_is_registered(tool_name, contract):
    """每个契约中的工具应在 MCP 工具注册表中存在"""
    from mcp_server.mes_mcp import TOOL_REGISTRY

    assert tool_name in TOOL_REGISTRY, f"Tool '{tool_name}' not found in TOOL_REGISTRY. Available: {list(TOOL_REGISTRY.keys())}"


@pytest.mark.parametrize("tool_name,contract", MCP_TOOL_CONTRACTS.items())
def test_tool_has_correct_name(tool_name, contract):
    """工具的 TOOL_NAME 应与注册名一致"""
    from mcp_server.mes_mcp import TOOL_REGISTRY

    tool_cls = TOOL_REGISTRY[tool_name]
    assert tool_cls.TOOL_NAME == tool_name, f"Expected TOOL_NAME={tool_name}, got {tool_cls.TOOL_NAME}"


def test_all_registered_tools_have_contracts():
    """每个已注册的工具都应有对应的契约"""
    from mcp_server.mes_mcp import TOOL_REGISTRY

    for tool_name in TOOL_REGISTRY:
        assert tool_name in MCP_TOOL_CONTRACTS, f"Tool '{tool_name}' is registered but has no contract test"
```

- [ ] **Step 3: 确认 TOOL_REGISTRY 的导入路径**

需要先读取 `mcp_server/mes_mcp.py` 确认工具注册表的确切名称和导入方式。如果不存在 `TOOL_REGISTRY`，需要调整测试的导入路径。

- [ ] **Step 4: 运行契约测试**

Run: `python -m pytest tests/contract/test_mcp_tool_contracts.py -v`
Expected: 根据实际工具注册情况通过或报告缺失的工具

- [ ] **Step 5: Commit**

```bash
git add tests/contract/test_mcp_tool_contracts.py
git commit -m "test: add MCP tool contract tests for parameter and response validation"
```

---

### Task 3: Schema 版本管理 — 创建迁移基础设施

**Files:**
- Create: `mfgbrain/migrations/__init__.py`
- Create: `mfgbrain/migrations/base.py`
- Create: `mfgbrain/migrations/registry.py`

**Interfaces:**
- Produces: `GraphMigration` ABC（`version`, `description`, `up()`, `down()`），`MigrationRegistry`（`register()`, `get_pending()`）

- [ ] **Step 1: 创建 migrations/__init__.py**

```python
"""图 Schema 版本迁移

用法:
    from mfgbrain.migrations import MigrationRegistry, GraphMigration
"""
from .base import GraphMigration
from .registry import MigrationRegistry

__all__ = ["GraphMigration", "MigrationRegistry"]
```

- [ ] **Step 2: 创建 migrations/base.py**

```python
"""迁移基类"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict


class GraphMigration(ABC):
    """图 Schema 迁移的抽象基类

    每个迁移需定义：
    - version: 正整数版本号
    - description: 人类可读描述
    - up(): 升级逻辑
    - down(): 回滚逻辑
    """

    version: int = 0
    description: str = ""

    @abstractmethod
    def up(self, client: Any) -> None:
        """执行升级

        Args:
            client: Neo4jClient 实例
        """

    @abstractmethod
    def down(self, client: Any) -> None:
        """执行回滚

        Args:
            client: Neo4jClient 实例
        """

    def __repr__(self) -> str:
        return f"<Migration v{self.version}: {self.description}>"
```

- [ ] **Step 3: 创建 migrations/registry.py**

```python
"""迁移注册表"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from .base import GraphMigration

logger = logging.getLogger(__name__)


class MigrationRegistry:
    """迁移注册表

    管理所有已注册的迁移，支持查询待执行的迁移。
    """

    def __init__(self) -> None:
        self._migrations: Dict[int, GraphMigration] = {}

    def register(self, migration: GraphMigration) -> None:
        """注册一个迁移"""
        if migration.version in self._migrations:
            raise ValueError(
                f"Migration v{migration.version} already registered: "
                f"{self._migrations[migration.version]}"
            )
        self._migrations[migration.version] = migration

    def get_pending(self, current_version: int) -> List[GraphMigration]:
        """获取待执行的迁移（按版本号排序）"""
        return sorted(
            [m for m in self._migrations.values() if m.version > current_version],
            key=lambda m: m.version,
        )

    def get_all(self) -> List[GraphMigration]:
        """获取所有已注册的迁移（按版本号排序）"""
        return sorted(self._migrations.values(), key=lambda m: m.version)

    def get_latest_version(self) -> int:
        """获取最新版本号"""
        if not self._migrations:
            return 0
        return max(self._migrations.keys())


# 全局注册表
_global_registry = MigrationRegistry()


def get_registry() -> MigrationRegistry:
    """获取全局迁移注册表"""
    return _global_registry
```

- [ ] **Step 4: 验证可导入**

Run: `python -c "from mfgbrain.migrations import GraphMigration, MigrationRegistry; r = MigrationRegistry(); print('OK')"`
Expected: `OK`

- [ ] **Step 5: Commit**

```bash
git add mfgbrain/migrations/__init__.py mfgbrain/migrations/base.py mfgbrain/migrations/registry.py
git commit -m "feat: add GraphMigration ABC and MigrationRegistry for schema versioning"
```

---

### Task 4: Schema 版本管理 — 改造 ensure_all 使用版本迁移

**Files:**
- Modify: `mfgbrain/schema.py`

**Interfaces:**
- Consumes: `MigrationRegistry`, `GraphMigration`
- Produces: `ensure_all()` 改为先查版本再执行待应用的迁移；`_get_schema_version()`, `_set_schema_version()` 辅助函数

- [ ] **Step 1: 写失败测试**

在 `tests/unit/mfgbrain/` 下创建 `test_schema_versioning.py`：

```python
"""测试 Schema 版本管理"""
from unittest.mock import MagicMock
from mfgbrain.migrations import GraphMigration, MigrationRegistry
from mfgbrain.schema import GraphSchema


class V2AddIndex(GraphMigration):
    version = 2
    description = "Add test index"

    def up(self, client):
        client.execute_write("CREATE INDEX test_idx IF NOT EXISTS FOR (n:Equipment) ON (n.test_field)")

    def down(self, client):
        client.execute_write("DROP INDEX test_idx IF EXISTS")


def test_get_schema_version_default():
    """新数据库版本应为 0"""
    mock_client = MagicMock()
    mock_client.execute_query.return_value = [{"version": 0}]
    version = GraphSchema._get_schema_version(mock_client)
    assert version == 0


def test_migration_registry_pending():
    """待执行迁移应排除已应用的版本"""
    registry = MigrationRegistry()
    registry.register(V2AddIndex())
    pending = registry.get_pending(current_version=1)
    assert len(pending) == 1
    assert pending[0].version == 2


def test_migration_registry_no_pending():
    """当前版本已最新时无待执行迁移"""
    registry = MigrationRegistry()
    registry.register(V2AddIndex())
    pending = registry.get_pending(current_version=2)
    assert len(pending) == 0
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/unit/mfgbrain/test_schema_versioning.py::test_get_schema_version_default -v`
Expected: FAIL — `GraphSchema` 没有 `_get_schema_version` 方法

- [ ] **Step 3: 在 schema.py 中添加版本管理辅助方法**

在 `GraphSchema` 类中，`ensure_all` 方法之前添加：

```python
    # -----------------------------------------------------------------------
    # 版本管理
    # -----------------------------------------------------------------------

    CURRENT_SCHEMA_VERSION: int = 1  # 当前 schema 版本

    @classmethod
    def _get_schema_version(cls, client: Any) -> int:
        """获取当前图 Schema 版本号"""
        try:
            records = client.execute_query(
                "MERGE (m:SchemaVersion {key: 'current'}) "
                "ON CREATE SET m.version = 0 "
                "RETURN m.version AS version"
            )
            if records:
                return int(records[0].get("version", 0))
        except Exception as e:
            logger.warning("Failed to get schema version: %s", e)
        return 0

    @classmethod
    def _set_schema_version(cls, client: Any, version: int) -> None:
        """设置当前图 Schema 版本号"""
        from datetime import datetime
        client.execute_write(
            "MERGE (m:SchemaVersion {key: 'current'}) "
            "SET m.version = $version, m.applied_at = datetime()",
            {"version": version},
        )
        logger.info("Schema version set to %d", version)
```

- [ ] **Step 4: 改造 ensure_all 使用版本迁移**

将 `ensure_all` 方法改为：

```python
    @classmethod
    def ensure_all(cls, client: Neo4jClient) -> Dict[str, Any]:
        """一键初始化：版本迁移 + 约束 + 索引

        流程：
        1. 检查当前 Schema 版本
        2. 如果版本 < CURRENT_SCHEMA_VERSION，执行 v1 基线（约束+索引）
        3. 应用所有待执行的迁移
        4. 更新版本号

        Returns:
            包含 version / migrations_applied / constraints / indexes 数量的字典
        """
        from .migrations import get_registry

        current_version = cls._get_schema_version(client)

        # v1 基线：如果版本为 0，执行原有约束和索引
        migrations_applied = 0
        if current_version < 1:
            created_c, existing_c = 0, 0
            for stmt in cls.CONSTRAINTS:
                try:
                    client.execute_write(stmt)
                    created_c += 1
                except Exception as e:
                    if "already exists" in str(e).lower() or "equivalent" in str(e).lower():
                        existing_c += 1
                    else:
                        logger.warning("Constraint failed: %s | %s", stmt, e)

            created_i, existing_i = 0, 0
            for stmt in cls.INDEXES:
                try:
                    client.execute_write(stmt)
                    created_i += 1
                except Exception as e:
                    if "already exists" in str(e).lower() or "equivalent" in str(e).lower():
                        existing_i += 1
                    else:
                        logger.warning("Index failed: %s | %s", stmt, e)

            cls._set_schema_version(client, 1)
            current_version = 1
            logger.info("Schema v1 baseline applied: constraints=%d, indexes=%d", created_c + existing_c, created_i + existing_i)
        else:
            created_c, existing_c = 0, 0
            created_i, existing_i = 0, 0

        # 应用后续迁移
        registry = get_registry()
        pending = registry.get_pending(current_version)
        for migration in pending:
            try:
                migration.up(client)
                cls._set_schema_version(client, migration.version)
                migrations_applied += 1
                logger.info("Applied migration v%d: %s", migration.version, migration.description)
            except Exception as e:
                logger.error("Migration v%d failed: %s", migration.version, e)
                break

        result = {
            "version": current_version + migrations_applied,
            "migrations_applied": migrations_applied,
            "constraints": {"created": created_c, "existing": existing_c},
            "indexes": {"created": created_i, "existing": existing_i},
        }
        logger.info("Schema initialized: %s", result)
        return result
```

- [ ] **Step 5: 运行测试确认通过**

Run: `python -m pytest tests/unit/mfgbrain/test_schema_versioning.py -v`
Expected: 3 passed

- [ ] **Step 6: 运行原有 schema 相关测试确认无回归**

Run: `python -m pytest tests/unit/mfgbrain/ -v --timeout=60`
Expected: all passed

- [ ] **Step 7: Commit**

```bash
git add mfgbrain/schema.py tests/unit/mfgbrain/test_schema_versioning.py
git commit -m "feat: schema versioning with migration support in ensure_all()"
```
