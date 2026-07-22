import { useState, useEffect, useMemo } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import {
  ClipboardList, Search, Clock, CheckCircle, AlertCircle,
  AlertTriangle, Network, LineChart, X
} from 'lucide-react'
import StatCard from '../components/StatCard'

interface GanttWorkorder {
  workorder_id: string
  type: string
  type_label: string
  status: string
  priority: number
  description: string
  planned_start: string | null
  planned_end: string | null
  actual_start: string | null
  actual_end: string | null
  assigned_to: string | null
  progress_pct: number
  is_delayed: boolean
  delay_minutes: number
  equipment_id?: string
  equipment_name?: string
}

interface GanttEquipment {
  equipment_id: string
  name: string
  workorders: GanttWorkorder[]
}

interface GanttLine {
  line_code: string
  name: string
  equipments: GanttEquipment[]
}

interface DelayedWorkorder {
  workorder_id: string
  equipment_id: string
  equipment_name: string
  description: string
  priority: number
  remaining_minutes: number
  status: string
}

interface GanttStats {
  total: number
  planned: number
  in_progress: number
  completed: number
  cancelled: number
  delayed: number
  completion_rate: number
  bottleneck_equipment: string
  bottleneck_reason: string
}

interface GanttResponse {
  time_range: { start: string; end: string }
  stats: GanttStats
  delayed_list: DelayedWorkorder[]
  by_line: GanttLine[]
}

const API_BASE = '/api/mes/api/v1'

const statusConfig: Record<string, { label: string; color: string; border: string; surface: string; bg: string; icon: typeof Clock }> = {
  planned: { label: '已计划', color: 'text-warning', border: 'border-warning/30', surface: 'bg-warning-surface', bg: '#f59e0b', icon: Clock },
  in_progress: { label: '进行中', color: 'text-info', border: 'border-info/30', surface: 'bg-info-surface', bg: '#3b82f6', icon: Clock },
  completed: { label: '已完成', color: 'text-success', border: 'border-success/30', surface: 'bg-success-surface', bg: '#10b981', icon: CheckCircle },
  cancelled: { label: '已取消', color: 'text-text-muted', border: 'border-border-strong', surface: 'bg-surface-raised', bg: '#6b7280', icon: AlertCircle },
  delayed: { label: '延期', color: 'text-danger', border: 'border-danger/30', surface: 'bg-danger-surface', bg: '#ef4444', icon: AlertTriangle },
}

function priorityLabel(priority: number) {
  if (priority >= 8) return { label: '紧急', color: 'text-danger', border: 'border-danger/30', surface: 'bg-danger-surface' }
  if (priority >= 5) return { label: '高', color: 'text-warning', border: 'border-warning/30', surface: 'bg-warning-surface' }
  if (priority >= 3) return { label: '中', color: 'text-info', border: 'border-info/30', surface: 'bg-info-surface' }
  return { label: '低', color: 'text-success', border: 'border-success/30', surface: 'bg-success-surface' }
}

const DUE_SOON_MINUTES = 4 * 60
const HIGH_PRIORITY_THRESHOLD = 8

type RiskClass = 'delayed' | 'dueSoon' | 'highPriority' | 'normal'

function classifyWorkorder(wo: GanttWorkorder, now: Date): RiskClass {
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
  const order: Record<RiskClass, number> = { delayed: 0, dueSoon: 1, highPriority: 2, normal: 3 }
  const ca = classifyWorkorder(a, now)
  const cb = classifyWorkorder(b, now)
  if (order[ca] !== order[cb]) return order[ca] - order[cb]
  return b.priority - a.priority
}

export default function WorkordersPage() {
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const [data, setData] = useState<GanttResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState<string>('all')
  const [selectedWo, setSelectedWo] = useState<GanttWorkorder | null>(null)
  const [selectedEq, setSelectedEq] = useState<string | null>(null)

  const urlEquipmentId = searchParams.get('equipment_id')

  useEffect(() => {
    fetch(`${API_BASE}/workorders/gantt?days=3`)
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        return res.json()
      })
      .then((d: GanttResponse) => {
        setError(null)
        setData(d)
        if (urlEquipmentId) {
          setSelectedEq(urlEquipmentId)
        }
      })
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false))
  }, [urlEquipmentId])

  const allWorkorders = useMemo(() => {
    if (!data) return []
    const list: (GanttWorkorder & { equipment_id: string; equipment_name: string; line_code: string })[] = []
    for (const line of data.by_line) {
      for (const eq of line.equipments) {
        for (const wo of eq.workorders) {
          list.push({ ...wo, equipment_id: eq.equipment_id, equipment_name: eq.name, line_code: line.line_code })
        }
      }
    }
    return list
  }, [data])

  const filtered = useMemo(() => {
    return allWorkorders.filter((wo) => {
      const matchesSearch = `${wo.workorder_id} ${wo.equipment_id} ${wo.description || ''}`.toLowerCase().includes(search.toLowerCase())
      const matchesStatus = statusFilter === 'all' || wo.status === statusFilter
      const matchesEq = !selectedEq || wo.equipment_id === selectedEq
      return matchesSearch && matchesStatus && matchesEq
    })
  }, [allWorkorders, search, statusFilter, selectedEq])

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

  const sortedFiltered = useMemo(() => {
    return [...filtered].sort((a, b) => sortByRisk(a, b, now))
  }, [filtered, now])

  const AttentionCard = ({ wo, type }: { wo: GanttWorkorder & { equipment_id?: string; equipment_name?: string }; type: 'delayed' | 'dueSoon' | 'highPriority' }) => {
    const configs = {
      delayed: { border: 'border-l-danger', badge: 'bg-danger', label: '已延期', text: 'text-danger' },
      dueSoon: { border: 'border-l-warning', badge: 'bg-warning', label: '即将到期', text: 'text-warning' },
      highPriority: { border: 'border-l-info', badge: 'bg-info', label: '高优先级', text: 'text-info' },
    }
    const cfg = configs[type]
    const minutes = type === 'delayed'
      ? wo.delay_minutes
      : wo.planned_end
        ? Math.max(0, Math.round((new Date(wo.planned_end).getTime() - Date.now()) / 1000 / 60))
        : 0
    const timeText = type === 'delayed' ? `已延期 ${minutes} 分钟` : `剩余 ${minutes} 分钟`
    const prio = priorityLabel(wo.priority)

    return (
      <div className={`bg-bg border border-border border-l-4 ${cfg.border} rounded p-3 flex flex-col gap-1`}>
        <div className="flex items-center justify-between">
          <span className="font-mono font-bold text-sm text-text">{wo.workorder_id}</span>
          <span className={`text-[10px] text-bg px-1.5 py-0.5 rounded ${cfg.badge}`}>{cfg.label}</span>
        </div>
        <div className="text-xs text-text-muted">{wo.equipment_name || wo.equipment_id || '-'}</div>
        <div className="flex items-center justify-between mt-1">
          <span className={`text-[10px] px-1.5 py-0.5 border rounded ${prio.border} ${prio.color} ${prio.surface}`}>
            {prio.label}
          </span>
          <span className={`text-[10px] font-mono ${cfg.text}`}>{timeText}</span>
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

  if (!data && loading) {
    return (
      <div className="p-6 max-w-7xl mx-auto">
        <div className="text-center py-16 text-text-muted font-mono text-sm">加载中...</div>
      </div>
    )
  }

  return (
    <div className="p-6 max-w-7xl mx-auto">
      <div className="page-header mb-6">
        <div className="flex items-center gap-2 mb-1">
          <ClipboardList className="w-4 h-4 text-brand-900" />
          <span className="label-terminal">Workorders</span>
        </div>
        <h2 className="page-title">工单管理</h2>
        <p className="page-subtitle">优先处理延期、即将到期和高优先级工单</p>
      </div>

      {error && (
        <div className="mb-4 p-3 border border-danger/20 bg-danger-surface text-danger font-mono text-sm flex items-center gap-2 rounded-md">
          <AlertCircle className="w-4 h-4" />
          加载失败: {error}
        </div>
      )}

      {data && (
        <>
          <div className="grid grid-cols-2 gap-3 mb-5">
            <StatCard label="总工单" value={data.stats.total} />
            <StatCard label="完成率" value={`${data.stats.completion_rate}%`} accent="text-success" />
          </div>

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

          <div className="flex flex-wrap items-center gap-3 mb-4">
            <div className="relative">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-text-dim" />
              <input
                type="text"
                placeholder="搜索工单编号 / 设备 / 描述..."
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                className="input-brutal text-xs pl-9 min-w-[240px]"
              />
            </div>
            <select
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
              className="input-brutal text-xs min-w-[100px] px-3"
            >
              <option value="all">全部状态</option>
              {Object.entries(statusConfig).map(([k, v]) => (
                <option key={k} value={k}>{v.label}</option>
              ))}
            </select>
            {selectedEq && (
              <button
                onClick={() => setSelectedEq(null)}
                className="text-xs font-mono px-2 py-1 border border-brand-900/30 bg-brand-900/10 text-brand-900 rounded hover:bg-brand-900/20 transition-colors flex items-center gap-1"
              >
                设备: {selectedEq}
                <span className="text-text-muted">×</span>
              </button>
            )}
            {loading && (
              <span className="text-[10px] font-mono text-text-muted uppercase tracking-wider ml-auto">
                加载中...
              </span>
            )}
          </div>

          <div className="panel rounded-lg overflow-hidden mb-5">
            <table className="w-full text-sm">
                <thead className="bg-bg border-b border-border">
                  <tr>
                    <th className="px-4 py-3 text-left text-xs font-medium text-text-muted">工单编号</th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-text-muted">设备</th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-text-muted">类型</th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-text-muted">状态</th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-text-muted">优先级</th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-text-muted">进度</th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-text-muted">计划时间</th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-text-muted">操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {sortedFiltered.map((wo) => {
                    const status = wo.is_delayed ? statusConfig.delayed : (statusConfig[wo.status] || statusConfig.planned)
                    const priority = priorityLabel(wo.priority)
                    const StatusIcon = status.icon
                    return (
                      <tr key={wo.workorder_id} className="hover:bg-surface-raised transition-colors">
                        <td className="px-4 py-3 font-mono text-xs text-text">{wo.workorder_id}</td>
                        <td className="px-4 py-3">
                          <button
                            onClick={() => navigate(`/equipment?equipment_id=${wo.equipment_id}`)}
                            className="font-mono text-xs text-info hover:underline"
                          >
                            {wo.equipment_id}
                          </button>
                        </td>
                        <td className="px-4 py-3">
                          <span className="text-xs text-text-muted border border-border px-1.5 py-0.5 rounded">
                            {wo.type_label}
                          </span>
                        </td>
                        <td className="px-4 py-3">
                          <span className={`inline-flex items-center gap-1.5 px-2 py-1 border rounded-md text-xs font-medium ${status.border} ${status.color} ${status.surface}`}>
                            <StatusIcon className="w-3 h-3" />
                            {status.label}
                          </span>
                        </td>
                        <td className="px-4 py-3">
                          <span className={`inline-flex px-2 py-1 border rounded-md text-xs font-medium ${priority.border} ${priority.color} ${priority.surface}`}>
                            {priority.label}
                          </span>
                        </td>
                        <td className="px-4 py-3">
                          <div className="w-20 h-1.5 bg-bg rounded-full overflow-hidden">
                            <div
                              className="h-full rounded-full"
                              style={{ width: `${wo.progress_pct}%`, backgroundColor: status.bg }}
                            />
                          </div>
                        </td>
                        <td className="px-4 py-3 text-text-muted font-mono text-xs">
                          {wo.planned_start
                            ? new Date(wo.planned_start).toLocaleDateString('zh-CN')
                            : '-'}
                        </td>
                        <td className="px-4 py-3">
                          <button
                            onClick={() => setSelectedWo(wo)}
                            className="text-xs font-medium text-brand-900 hover:underline"
                          >
                            详情
                          </button>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
              {sortedFiltered.length === 0 && (
                <div className="text-center py-12 text-text-muted font-mono text-sm">未找到匹配工单</div>
              )}
            </div>

          {selectedWo && (
            <WorkorderDetailModal
              wo={selectedWo}
              onClose={() => setSelectedWo(null)}
            />
          )}
        </>
      )}
    </div>
  )
}

function WorkorderDetailModal({ wo, onClose }: { wo: GanttWorkorder & { equipment_id?: string; equipment_name?: string; assigned_to?: string | null }; onClose: () => void }) {
  const navigate = useNavigate()
  const status = wo.is_delayed ? statusConfig.delayed : (statusConfig[wo.status] || statusConfig.planned)
  const priority = priorityLabel(wo.priority)

  return (
    <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4" onClick={onClose}>
      <div className="panel rounded-lg w-full max-w-lg max-h-[90vh] overflow-y-auto" onClick={(e) => e.stopPropagation()}>
        <div className="p-4 border-b border-border flex items-center justify-between">
          <div>
            <div className="text-xs text-text-muted mb-0.5">工单详情</div>
            <h3 className="text-lg font-bold text-text font-mono">{wo.workorder_id}</h3>
          </div>
          <button onClick={onClose} className="text-text-muted hover:text-text">
            <X className="w-5 h-5" />
          </button>
        </div>

        <div className="p-4 space-y-5">
          <div className="flex items-center gap-2 flex-wrap">
            <span className={`inline-flex items-center gap-1.5 px-2 py-1 border rounded-md text-xs font-medium ${status.border} ${status.color} ${status.surface}`}>
              {status.label}
            </span>
            <span className={`inline-flex px-2 py-1 border rounded-md text-xs font-medium ${priority.border} ${priority.color} ${priority.surface}`}>
              {priority.label}
            </span>
            {wo.is_delayed && (
              <span className="text-xs text-danger font-medium">
                已延期 {wo.delay_minutes} 分钟
              </span>
            )}
          </div>

          <div>
            <h4 className="text-xs font-semibold text-text mb-2">基本信息</h4>
            <div className="grid grid-cols-2 gap-3 text-sm">
              <div>
                <span className="text-xs text-text-muted block">设备</span>
                <button
                  onClick={() => wo.equipment_id && navigate(`/equipment?equipment_id=${wo.equipment_id}`)}
                  className="text-info hover:underline font-mono"
                >
                  {wo.equipment_id || '-'}
                </button>
              </div>
              <div>
                <span className="text-xs text-text-muted block">类型</span>
                <span className="text-text">{wo.type_label || '-'}</span>
              </div>
              <div>
                <span className="text-xs text-text-muted block">负责人</span>
                <span className="text-text">{wo.assigned_to || '未分配'}</span>
              </div>
              <div>
                <span className="text-xs text-text-muted block">计划时间</span>
                <span className="text-text font-mono text-xs">
                  {wo.planned_start ? new Date(wo.planned_start).toLocaleString('zh-CN') : '-'}
                  {' ~ '}
                  {wo.planned_end ? new Date(wo.planned_end).toLocaleString('zh-CN') : '-'}
                </span>
              </div>
            </div>
            <div className="mt-3">
              <span className="text-xs text-text-muted block mb-1">描述</span>
              <p className="text-sm text-text">{wo.description}</p>
            </div>
          </div>

          <div>
            <h4 className="text-xs font-semibold text-text mb-2">进度</h4>
            <div className="flex items-center gap-3">
              <div className="flex-1 h-2 bg-bg rounded-full overflow-hidden">
                <div className="h-full rounded-full bg-info" style={{ width: `${wo.progress_pct}%` }} />
              </div>
              <span className="text-sm font-mono text-text-muted">{wo.progress_pct}%</span>
            </div>
          </div>

          <div>
            <h4 className="text-xs font-semibold text-text mb-2">快捷操作</h4>
            <div className="flex flex-wrap gap-2">
              <button
                onClick={() => wo.equipment_id && navigate(`/trends?equipment_id=${wo.equipment_id}&time_start=${wo.planned_start}&time_end=${wo.planned_end}`)}
                className="flex-1 min-w-[120px] px-3 py-2 border border-border rounded text-xs hover:bg-surface-raised transition-colors flex items-center justify-center gap-1.5"
              >
                <LineChart className="w-3.5 h-3.5" />
                查看趋势
              </button>
              <button
                onClick={() => wo.equipment_id && navigate(`/knowledge-graph?mode=diagnose&equipment_id=${wo.equipment_id}`)}
                className="flex-1 min-w-[120px] px-3 py-2 border border-border rounded text-xs hover:bg-surface-raised transition-colors flex items-center justify-center gap-1.5"
              >
                <Network className="w-3.5 h-3.5" />
                故障溯源
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
