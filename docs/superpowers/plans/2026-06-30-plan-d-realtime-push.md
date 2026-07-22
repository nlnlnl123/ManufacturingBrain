# 扩展能力改进实施计划：前端实时推送

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 通过 WebSocket + Redis Pub/Sub 实现报警实时推送，将报警延迟从 5s 降至 <200ms。

**Architecture:** 后端 `backend/api.py` 增加 WebSocket `/ws/alarms` 端点；`quality/alarm_engine.py` 触发报警时通过 Redis Pub/Sub 发布；后端订阅线程监听 Redis 频道并广播给 WebSocket 客户端；前端增加 `useAlarms` hook。

**Tech Stack:** FastAPI WebSocket, Redis Pub/Sub, React hooks

## Global Constraints

- Backend API 在 `backend/api.py`，端口 8002
- Redis 连接参数来自环境变量 `REDIS_HOST`/`REDIS_PORT`
- 前端是 React + Vite，运行在 Nginx 反向代理后
- WebSocket 路径需在 `frontend/nginx.conf` 中配置代理
- 报警数据格式需与现有 `GET /api/v1/alarms` 响应中的 `AlarmItem` 结构一致

---

## File Structure

| Action | Path | Responsibility |
|--------|------|---------------|
| Modify | `backend/api.py` | 新增 WebSocket 端点 + Redis Pub/Sub 订阅 |
| Modify | `quality/alarm_engine.py` | 触发报警时发布到 Redis |
| Create | `frontend/src/hooks/useAlarms.ts` | WebSocket hook |
| Modify | `frontend/src/pages/EquipmentPage.tsx` | 集成实时报警显示 |
| Modify | `frontend/nginx.conf` | WebSocket 代理配置 |

---

### Task 1: 后端 — 新增 WebSocket 端点和 AlarmConnectionManager

**Files:**
- Modify: `backend/api.py`

**Interfaces:**
- Produces: `AlarmConnectionManager` 类，`/ws/alarms` WebSocket 端点

- [ ] **Step 1: 写失败测试**

在 `tests/integration/test_backend_api.py` 追加：

```python
def test_ws_alarms_endpoint_exists(client):
    """WebSocket /ws/alarms 端点应可连接"""
    with client.websocket_connect("/ws/alarms") as websocket:
        # 连接成功即可
        pass


def test_alarm_connection_manager_broadcast():
    """AlarmConnectionManager 应能广播报警"""
    from backend.api import AlarmConnectionManager

    manager = AlarmConnectionManager()
    # 无活跃连接时广播不报错
    import asyncio
    asyncio.run(manager.broadcast({"test": "alarm"}))
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/integration/test_backend_api.py::test_ws_alarms_endpoint_exists -v`
Expected: FAIL

- [ ] **Step 3: 在 backend/api.py 中添加 AlarmConnectionManager 和 WebSocket 端点**

在 `backend/api.py` 中，`app = FastAPI(...)` 之前添加：

```python
# ---------------------------------------------------------------------------
# WebSocket 报警推送
# ---------------------------------------------------------------------------

from fastapi import WebSocket, WebSocketDisconnect


class AlarmConnectionManager:
    """管理 WebSocket 连接并广播报警"""

    def __init__(self):
        self.active: list[WebSocket] = []

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.active.append(ws)

    def disconnect(self, ws: WebSocket):
        if ws in self.active:
            self.active.remove(ws)

    async def broadcast(self, alarm: dict):
        for ws in self.active[:]:  # copy to avoid mutation during iteration
            try:
                await ws.send_json(alarm)
            except Exception:
                self.disconnect(ws)


alarm_manager = AlarmConnectionManager()
```

在路由区域添加 WebSocket 端点：

```python
@app.websocket("/ws/alarms")
async def ws_alarms(ws: WebSocket):
    """WebSocket 报警推送端点"""
    await alarm_manager.connect(ws)
    try:
        while True:
            await ws.receive_text()  # keep alive
    except WebSocketDisconnect:
        alarm_manager.disconnect(ws)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/integration/test_backend_api.py::test_alarm_connection_manager_broadcast -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/api.py tests/integration/test_backend_api.py
git commit -m "feat: add WebSocket /ws/alarms endpoint with AlarmConnectionManager"
```

---

### Task 2: 后端 — Redis Pub/Sub 桥接

**Files:**
- Modify: `backend/api.py`
- Modify: `quality/alarm_engine.py`

**Interfaces:**
- Produces: `quality/alarm_engine.py` 触发报警时 `redis.publish("alarm:triggered", ...)`；`backend/api.py` 后台线程监听该频道并广播

- [ ] **Step 1: 写失败测试**

在 `tests/unit/quality/test_alarm_engine.py` 追加：

```python
def test_alarm_engine_publishes_to_redis():
    """AlarmEngine.evaluate 触发报警时应在 Redis 发布消息"""
    from unittest.mock import MagicMock, patch
    from quality.alarm_engine import AlarmEngine, AlarmRule, AlarmCondition, AlarmSeverity
    from adapters.scada_adapter import SensorReading
    from datetime import datetime

    engine = AlarmEngine()
    engine.add_rule(AlarmRule(
        name="temp_high",
        sensor_type="temperature",
        condition=AlarmCondition.GREATER_THAN,
        threshold=80.0,
        severity=AlarmSeverity.CRITICAL,
    ))
    engine.set_redis_pub(MagicMock())

    readings = [SensorReading(
        equipment_id="A-03-001",
        sensor_type="temperature",
        value=95.0,
        unit="°C",
        timestamp=datetime.now(),
    )]

    with patch.object(engine, '_redis_pub') as mock_pub:
        engine.evaluate(readings)
        # 应该调用 publish
        assert mock_pub.publish.called
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/unit/quality/test_alarm_engine.py::test_alarm_engine_publishes_to_redis -v`
Expected: FAIL

- [ ] **Step 3: 在 alarm_engine.py 中添加 Redis 发布**

在 `AlarmEngine.__init__` 中添加：

```python
        self._redis_pub = None
```

添加方法：

```python
    def set_redis_pub(self, redis_client) -> None:
        """设置 Redis 发布客户端（可选，用于实时推送）"""
        self._redis_pub = redis_client
```

在 `evaluate()` 方法的 `return alarms` 之前添加：

```python
        # 发布到 Redis（实时推送）
        if self._redis_pub and alarms:
            import json
            for alarm in alarms:
                try:
                    self._redis_pub.publish("alarm:triggered", json.dumps({
                        "equipment_id": alarm.equipment_id,
                        "alarm_type": alarm.alarm_type,
                        "alarm_level": alarm.alarm_level,
                        "message": alarm.message,
                        "timestamp": alarm.timestamp.isoformat() if hasattr(alarm.timestamp, 'isoformat') else str(alarm.timestamp),
                    }))
                except Exception as e:
                    logger.warning("Failed to publish alarm to Redis: %s", e)
```

- [ ] **Step 4: 在 backend/api.py 中添加 Redis 订阅后台线程**

在 `backend/api.py` 的 `lifespan` 函数中启动 Redis 监听线程：

```python
import threading
import json
import asyncio


def _start_redis_alarm_listener():
    """后台线程：监听 Redis alarm:triggered 频道，广播给 WebSocket 客户端"""
    try:
        import redis as redis_lib
        redis_client = redis_lib.Redis(
            host=DB_CONFIG.get("redis_host", os.getenv("REDIS_HOST", "localhost")),
            port=int(DB_CONFIG.get("redis_port", os.getenv("REDIS_PORT", 6379))),
            decode_responses=True,
            socket_connect_timeout=3,
        )
        redis_client.ping()
    except Exception as e:
        logger.warning("Redis alarm listener not started: %s", e)
        return

    pubsub = redis_client.pubsub()
    pubsub.subscribe("alarm:triggered")

    for msg in pubsub.listen():
        if msg["type"] == "message":
            try:
                alarm = json.loads(msg["data"])
                # 在事件循环中广播
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    asyncio.ensure_future(alarm_manager.broadcast(alarm))
            except Exception as e:
                logger.warning("Failed to broadcast alarm: %s", e)
```

在 `lifespan` 中添加：

```python
@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("MES REST API starting, DB: %s:%s", DB_CONFIG["host"], DB_CONFIG["port"])
    # 启动 Redis 报警监听线程
    listener_thread = threading.Thread(target=_start_redis_alarm_listener, daemon=True)
    listener_thread.start()
    yield
    logger.info("MES REST API stopped")
```

- [ ] **Step 5: 运行测试确认通过**

Run: `python -m pytest tests/unit/quality/test_alarm_engine.py -v`
Expected: all passed

- [ ] **Step 6: Commit**

```bash
git add backend/api.py quality/alarm_engine.py tests/unit/quality/test_alarm_engine.py
git commit -m "feat: Redis Pub/Sub bridge for real-time alarm push"
```

---

### Task 3: 前端 — Nginx WebSocket 代理配置

**Files:**
- Modify: `frontend/nginx.conf`

**Interfaces:**
- Produces: Nginx 代理 `/ws/` 路径到 backend WebSocket

- [ ] **Step 1: 读取当前 nginx.conf**

- [ ] **Step 2: 添加 WebSocket 代理配置**

在 `frontend/nginx.conf` 的 `location /api/` 块之后添加：

```nginx
    # WebSocket 代理
    location /ws/ {
        proxy_pass http://backend:8002;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_read_timeout 86400;  # 24h keep-alive
    }
```

- [ ] **Step 3: 验证 nginx 配置语法**

Run: `docker exec frontend nginx -t`
Expected: `syntax is ok`

- [ ] **Step 4: Commit**

```bash
git add frontend/nginx.conf
git commit -m "feat: add Nginx WebSocket proxy for /ws/ path"
```

---

### Task 4: 前端 — 创建 useAlarms hook

**Files:**
- Create: `frontend/src/hooks/useAlarms.ts`

**Interfaces:**
- Produces: `useAlarms()` hook 返回 `{ alarms: Alarm[], connected: boolean }`

- [ ] **Step 1: 创建 useAlarms hook**

```typescript
// frontend/src/hooks/useAlarms.ts
import { useState, useEffect, useRef, useCallback } from 'react'

interface Alarm {
  equipment_id: string
  alarm_type: string
  alarm_level: string
  message: string
  timestamp: string
}

interface UseAlarmsReturn {
  alarms: Alarm[]
  connected: boolean
  clearAlarms: () => void
}

export function useAlarms(maxAlarms: number = 50): UseAlarmsReturn {
  const [alarms, setAlarms] = useState<Alarm[]>([])
  const [connected, setConnected] = useState(false)
  const wsRef = useRef<WebSocket | null>(null)
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout>>()

  const connect = useCallback(() => {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const wsUrl = `${protocol}//${window.location.host}/ws/alarms`

    const ws = new WebSocket(wsUrl)
    wsRef.current = ws

    ws.onopen = () => {
      setConnected(true)
      console.log('[useAlarms] WebSocket connected')
    }

    ws.onmessage = (event) => {
      try {
        const alarm: Alarm = JSON.parse(event.data)
        setAlarms(prev => [alarm, ...prev].slice(0, maxAlarms))
      } catch (e) {
        console.error('[useAlarms] Failed to parse alarm:', e)
      }
    }

    ws.onclose = () => {
      setConnected(false)
      console.log('[useAlarms] WebSocket closed, reconnecting in 3s...')
      reconnectTimerRef.current = setTimeout(connect, 3000)
    }

    ws.onerror = () => {
      ws.close()
    }
  }, [maxAlarms])

  useEffect(() => {
    connect()
    return () => {
      wsRef.current?.close()
      if (reconnectTimerRef.current) {
        clearTimeout(reconnectTimerRef.current)
      }
    }
  }, [connect])

  const clearAlarms = useCallback(() => {
    setAlarms([])
  }, [])

  return { alarms, connected, clearAlarms }
}
```

- [ ] **Step 2: 验证 TypeScript 编译**

Run: `cd frontend && npx tsc --noEmit`
Expected: 无错误

- [ ] **Step 3: Commit**

```bash
git add frontend/src/hooks/useAlarms.ts
git commit -m "feat: add useAlarms WebSocket hook for real-time alarm display"
```

---

### Task 5: 前端 — 集成 useAlarms 到设备监控页

**Files:**
- Modify: `frontend/src/pages/EquipmentPage.tsx`

**Interfaces:**
- Consumes: `useAlarms` from `frontend/src/hooks/useAlarms.ts`

- [ ] **Step 1: 在 EquipmentPage.tsx 中导入并使用 useAlarms**

在文件顶部 import 区域添加：

```typescript
import { useAlarms } from '../hooks/useAlarms'
```

在组件函数体内（其他 hooks 之后）添加：

```typescript
  const { alarms: realtimeAlarms, connected: wsConnected } = useAlarms()
```

在设备列表区域上方添加实时报警指示器：

```tsx
      {/* 实时报警指示 */}
      {wsConnected && realtimeAlarms.length > 0 && (
        <div className="mb-4 p-3 rounded-lg border border-danger/30 bg-danger-surface">
          <div className="flex items-center gap-2 text-danger font-medium">
            <AlertTriangle className="w-4 h-4" />
            <span>{realtimeAlarms.length} 条实时报警</span>
          </div>
          <div className="mt-2 space-y-1 max-h-40 overflow-y-auto">
            {realtimeAlarms.slice(0, 5).map((alarm, i) => (
              <div key={i} className="text-sm text-danger/80">
                [{alarm.alarm_level}] {alarm.equipment_id}: {alarm.message}
              </div>
            ))}
          </div>
        </div>
      )}
```

- [ ] **Step 2: 验证 TypeScript 编译**

Run: `cd frontend && npx tsc --noEmit`
Expected: 无错误

- [ ] **Step 3: Commit**

```bash
git add frontend/src/pages/EquipmentPage.tsx
git commit -m "feat: integrate real-time alarm display on EquipmentPage"
```
