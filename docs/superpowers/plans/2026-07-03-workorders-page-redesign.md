# 工单管理页面重构实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 重构工单管理页面，首屏突出展示"需要立即行动"的工单，移除甘特图，精简关键指标，让页面重点清晰。

**Architecture:** 在 `frontend/src/pages/WorkordersPage.tsx` 中实现前端分层信息架构：顶部行动区按已延期/即将到期/高优先级分类展示卡片；中部保留总工单数和完成率两个指标；下方为完整工单列表，默认按风险排序。所有分类和排序逻辑纯前端完成，无需后端改动。

**Tech Stack:** React + TypeScript + Tailwind CSS + Vite

## Global Constraints

- 不新增后端接口，复用现有 `/api/v1/workorders/gantt?days=3`。
- 不引入新的依赖。
- 保持现有路由和跳转逻辑不变。
- 构建后通过 `docker cp` 同步到 `frontend-dev` 容器。

---

### Task 1: 清理甘特图代码

**Files:**
- Modify: `frontend/src/pages/WorkordersPage.tsx:1-9`（imports）
- Modify: `frontend/src/pages/WorkordersPage.tsx:94-100`（state/ref）
- Modify: `frontend/src/pages/WorkordersPage.tsx:143-260`（甘特图 effect）
- Modify: `frontend/src/pages/WorkordersPage.tsx:281-300`（视图切换按钮）
- Modify: `frontend/src/pages/WorkordersPage.tsx:402-406`（甘特图容器）

**Interfaces:**
- Removes: `viewMode` state, `ganttRef`, `chartInst`, `setViewMode` usages.
- Keeps: all data fetching and filtering logic.

- [ ] **Step 1: Remove unused imports**

```tsx
// Remove from imports:
// import * as echarts from 'echarts'
// import { GanttChart, List } from 'lucide-react'
```

- [ ] **Step 2: Remove view mode state and refs**

```tsx
// Remove:
// const [viewMode, setViewMode] = useState<'gantt' | 'list'>('list')
// const ganttRef = useRef<HTMLDivElement>(null)
// const chartInst = useRef<echarts.ECharts | null>(null)
```

- [ ] **Step 3: Remove entire gantt chart useEffect block (lines 143-260)**

- [ ] **Step 4: Remove view mode toggle buttons (lines 281-300)**

- [ ] **Step 5: Remove gantt chart container (lines 402-406)**

- [ ] **Step 6: Verify build still compiles**

Run: `cd d:/6月项目/frontend && npm run build`
Expected: Build succeeds, no TypeScript errors.

- [ ] **Step 7: Commit**

```bash
git add frontend/src/pages/WorkordersPage.tsx
git commit -m "refactor(workorders): remove gantt chart view"
```

---

### Task 2: 提取风险分类工具函数

**Files:**
- Create: `frontend/src/pages/WorkordersPage.tsx` (add helper functions near top, before component)

**Interfaces:**
- Consumes: `GanttWorkorder` interface fields (`is_delayed`, `status`, `planned_end`, `priority`).
- Produces: `classifyWorkorder(wo, now)` returning one of `'delayed' | 'dueSoon' | 'highPriority' | 'normal'`.

- [ ] **Step 1: Add classification helper**

```tsx
const DUE_SOON_MINUTES = 4 * 60 // 4 hours
const HIGH_PRIORITY_THRESHOLD = 8

function classifyWorkorder(wo: GanttWorkorder, now: Date): 'delayed' | 'dueSoon' | 'highPriority' | 'normal' {
  if (wo.status === 'completed' || wo.status === 'cancelled') return 'normal'
  if (wo.is_delayed) return 'delayed'
  if (wo.planned_end) {
    const endTime = new Date(wo.planned_end).getTime()
    const diffMinutes = (endTime - now.getTime()) / 1000 / 60
    if (diffMinutes < DUE_SOON_MINUTES && diffMinutes >= 0) return 'dueSoon'
  }
  if (wo.priority >= HIGH_PRIORITY_THRESHOLD) return 'highPriority'
  return 'normal'
}

function sortByRisk(a: GanttWorkorder, b: GanttWorkorder, now: Date): number {
  const order = { delayed: 0, dueSoon: 1, highPriority: 2, normal: 3 }
  const ca = classifyWorkorder(a, now)
  const cb = classifyWorkorder(b, now)
  if (order[ca] !== order[cb]) return order[ca] - order[cb]
  return b.priority - a.priority
}
```

- [ ] **Step 2: Verify build compiles**

Run: `cd d:/6月项目/frontend && npm run build`
Expected: Build succeeds.

- [ ] **Step 3: Commit**

```bash
git add frontend/src/pages/WorkordersPage.tsx
git commit -m "feat(workorders): add workorder risk classification helper"
```

---

### Task 3: 实现"需要关注"行动区

**Files:**
- Modify: `frontend/src/pages/WorkordersPage.tsx:310-365`（延期预警区域）

**Interfaces:**
- Consumes: `data.delayed_list`, `allWorkorders`, `classifyWorkorder`, `setSelectedWo`.
- Produces: `AttentionSection` component rendered in place of the old delayed warning panel.

- [ ] **Step 1: Add computed risk groups inside component**

```tsx
const now = useMemo(() => new Date(), [])
const riskGroups = useMemo(() => {
  const delayed: GanttWorkorder[] = []
  const dueSoon: GanttWorkorder[] = []
  const highPriority: GanttWorkorder[] = []
  for (const wo of allWorkorders) {
    const c = classifyWorkorder(wo, now)
    if (c === 'delayed') delayed.push(wo)
    else if (c === 'dueSoon') dueSoon.push(wo)
    else if (c === 'highPriority') highPriority.push(wo)
  }
  return { delayed, dueSoon, highPriority }
}, [allWorkorders, now])
```

- [ ] **Step 2: Replace delayed warning panel with AttentionSection**

```tsx
function AttentionCard({ wo, type }: { wo: GanttWorkorder; type: 'delayed' | 'dueSoon' | 'highPriority' }) {
  const configs = {
    delayed: { border: 'border-l-danger', badge: 'bg-danger', label: '已延期' },
    dueSoon: { border: 'border-l-warning', badge: 'bg-warning', label: '即将到期' },
    highPriority: { border: 'border-l-info', badge: 'bg-info', label: '高优先级' },
  }
  const cfg = configs[type]
  const minutes = type === 'delayed'
    ? wo.delay_minutes
    : wo.planned_end
      ? Math.max(0, Math.round((new Date(wo.planned_end).getTime() - Date.now()) / 1000 / 60))
      : 0
  const timeText = type === 'delayed'
    ? `已延期 ${minutes} 分钟`
    : `剩余 ${minutes} 分钟`
  const prio = priorityLabel(wo.priority)

  return (
    <div className={`bg-bg border border-border border-l-4 ${cfg.border} rounded p-3 flex flex-col gap-1`}>
      <div className="flex items-center justify-between">
        <span className="font-mono font-bold text-sm text-text">{wo.workorder_id}</span>
        <span className={`text-[10px] text-bg px-1.5 py-0.5 rounded ${cfg.badge}`}>{cfg.label}</span>
      </div>
      <div className="text-xs text-text-muted">{wo.equipment_name || wo.equipment_id}</div>
      <div className="flex items-center justify-between mt-1">
        <span className={`text-[10px] px-1.5 py-0.5 border rounded ${prio.border} ${prio.color} ${prio.surface}`}>
          {prio.label}
        </span>
        <span className="text-[10px] font-mono text-text-muted">{timeText}</span>
      </div>
      <button
        onClick={() => setSelectedWo(wo)}
        className="mt-2 text-[10px] font-mono text-brand-900 hover:underline text-left"
      >
        查看详情 →
      </button>
    </div>
  )
}
```

- [ ] **Step 3: Render the attention section**

Replace the old delayed warning panel (lines 325-363) with:

```tsx
{data && (
  <div className="panel rounded-lg p-4 mb-5">
    <div className="flex items-center gap-2 mb-3">
      <AlertTriangle className="w-4 h-4 text-danger" />
      <h3 className="text-sm font-bold text-text">需要关注</h3>
      <span className="text-xs text-text-muted">
        {riskGroups.delayed.length + riskGroups.dueSoon.length + riskGroups.highPriority.length} 条
      </span>
    </div>
    <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
      <div>
        <div className="text-[10px] font-mono text-danger mb-2 uppercase tracking-wider">已延期</div>
        {riskGroups.delayed.length === 0 ? (
          <div className="text-xs text-text-muted py-4">暂无已延期工单</div>
        ) : (
          <div className="space-y-2">
            {riskGroups.delayed.map((wo) => <AttentionCard key={wo.workorder_id} wo={wo} type="delayed" />)}
          </div>
        )}
      </div>
      <div>
        <div className="text-[10px] font-mono text-warning mb-2 uppercase tracking-wider">即将到期</div>
        {riskGroups.dueSoon.length === 0 ? (
          <div className="text-xs text-text-muted py-4">暂无即将到期工单</div>
        ) : (
          <div className="space-y-2">
            {riskGroups.dueSoon.map((wo) => <AttentionCard key={wo.workorder_id} wo={wo} type="dueSoon" />)}
          </div>
        )}
      </div>
      <div>
        <div className="text-[10px] font-mono text-info mb-2 uppercase tracking-wider">高优先级</div>
        {riskGroups.highPriority.length === 0 ? (
          <div className="text-xs text-text-muted py-4">暂无高优先级工单</div>
        ) : (
          <div className="space-y-2">
            {riskGroups.highPriority.map((wo) => <AttentionCard key={wo.workorder_id} wo={wo} type="highPriority" />)}
          </div>
        )}
      </div>
    </div>
  </div>
)}
```

- [ ] **Step 4: Verify build compiles**

Run: `cd d:/6月项目/frontend && npm run build`
Expected: Build succeeds.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/pages/WorkordersPage.tsx
git commit -m "feat(workorders): add attention section for delayed, due-soon, and high-priority workorders"
```

---

### Task 4: 精简关键指标区

**Files:**
- Modify: `frontend/src/pages/WorkordersPage.tsx:312-323`（统计卡片区域）

**Interfaces:**
- Consumes: `data.stats.total`, `data.stats.completion_rate`.
- Produces: simplified stats row with only 2 cards.

- [ ] **Step 1: Replace 5-card grid with 2-card grid**

```tsx
<div className="grid grid-cols-2 gap-3 mb-5">
  <StatCard label="总工单" value={data.stats.total} />
  <StatCard label="完成率" value={`${data.stats.completion_rate}%`} accent="text-success" />
</div>
```

- [ ] **Step 2: Verify build compiles**

Run: `cd d:/6月项目/frontend && npm run build`
Expected: Build succeeds.

- [ ] **Step 3: Commit**

```bash
git add frontend/src/pages/WorkordersPage.tsx
git commit -m "refactor(workorders): simplify stats to total and completion rate"
```

---

### Task 5: 列表默认按风险排序并精简列

**Files:**
- Modify: `frontend/src/pages/WorkordersPage.tsx:134-141`（filtered memo）
- Modify: `frontend/src/pages/WorkordersPage.tsx:455-463`（进度列）

**Interfaces:**
- Consumes: `filtered`, `sortByRisk`, `now`.
- Produces: `sortedFiltered` used for table rendering.

- [ ] **Step 1: Add sorted list memo**

```tsx
const sortedFiltered = useMemo(() => {
  return [...filtered].sort((a, b) => sortByRisk(a, b, now))
}, [filtered, now])
```

- [ ] **Step 2: Replace table data source from filtered to sortedFiltered**

Change table rendering to use `sortedFiltered.map((wo) => ...)` instead of `filtered.map((wo) => ...)`.

- [ ] **Step 3: Remove progress percentage text**

```tsx
<td className="px-4 py-3">
  <div className="w-20 h-1.5 bg-bg rounded-full overflow-hidden">
    <div
      className="h-full rounded-full"
      style={{ width: `${wo.progress_pct}%`, backgroundColor: status.bg }}
    />
  </div>
</td>
```

- [ ] **Step 4: Verify build compiles**

Run: `cd d:/6月项目/frontend && npm run build`
Expected: Build succeeds.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/pages/WorkordersPage.tsx
git commit -m "feat(workorders): sort list by risk and simplify progress column"
```

---

### Task 6: 构建并部署

**Files:**
- None (deployment only)

- [ ] **Step 1: Build frontend**

Run: `cd d:/6月项目/frontend && npm run build`
Expected: Build succeeds.

- [ ] **Step 2: Copy assets to nginx container and reload**

Run:
```powershell
docker cp d:/6月项目/frontend/dist/index.html frontend-dev:/usr/share/nginx/html/index.html
docker cp d:/6月项目/frontend/dist/assets frontend-dev:/usr/share/nginx/html/assets
docker exec frontend-dev nginx -s reload
```
Expected: `nginx -s reload` returns success.

- [ ] **Step 3: Visual verification**

Open the workorders page in browser. Verify:
- Gantt toggle button is gone.
- Top section shows "需要关注" with 3 columns.
- Only 2 stat cards remain: total and completion rate.
- Workorder list is sorted by risk.

- [ ] **Step 4: Final commit**

```bash
git add frontend/src/pages/WorkordersPage.tsx docs/superpowers/plans/2026-07-03-workorders-page-redesign.md
git commit -m "feat(workorders): redesign workorders page with attention-first layout"
```

---

## Self-Review

**Spec coverage:**
- [x] 移除甘特图 → Task 1
- [x] 行动区 3 列（已延期/即将到期/高优先级） → Task 3
- [x] 关键指标只保留 2 个 → Task 4
- [x] 列表按风险排序 → Task 5
- [x] 分类阈值 4 小时 / priority >= 8 → Task 2 helper
- [x] 部署验证 → Task 6

**Placeholder scan:** No TBD, TODO, or vague steps. Every step includes exact file paths, code snippets, and commands.

**Type consistency:** `GanttWorkorder` interface is used consistently. `classifyWorkorder` and `sortByRisk` operate on the same type. Risk group keys match the union type `'delayed' | 'dueSoon' | 'highPriority' | 'normal'`.
