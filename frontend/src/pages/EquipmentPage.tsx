import { useState, useEffect, useMemo } from 'react'
import { Factory, Search, AlertTriangle, BarChart3, ListTodo, Brain, TrendingUp } from 'lucide-react'
import { useAlarms } from '../hooks/useAlarms'
import { useEquipmentIncidentSummary } from '../hooks/useIncidents'
import { useNavigate } from 'react-router-dom'
import StatCard from '../components/StatCard'
import StatusBadge from '../components/StatusBadge'
import TooltipHint from '../components/TooltipHint'

interface SensorSummary {
  sensor_type: string
  label: string
  value: number
  unit: string
  status: 'normal' | 'warning' | 'critical'
}

interface MiniTrend {
  sensor_type: string
  label: string
  timestamps: string[]
  values: number[]
}

interface EquipmentItem {
  equipment_id: string
  name: string
  line_code: string
  status: 'running' | 'idle' | 'fault' | 'maintenance' | 'offline'
  health_score: number
  oee: number
  mtbf_hours: number
  alarms_24h: number
  active_workorders: number
  sensors_summary: SensorSummary[]
  mini_trend?: MiniTrend
}

interface LineStats {
  line_code: string
  name: string
  oee: number
  equipment_count: number
  alarms_24h: number
  active_workorders: number
}

interface RiskRankingItem {
  equipment_id: string
  name: string
  line_code: string
  health_score: number
  health_trend: number
  top_alarm: string
  alarms_24h: number
}

interface OverviewSummary {
  total: number
  running: number
  fault: number
  maintenance: number
  idle: number
  offline: number
  oee_avg: number
  alarms_24h: number
  active_workorders: number
  mtbf_avg_hours: number
}

interface OverviewResponse {
  summary: OverviewSummary
  by_line: LineStats[]
  risk_ranking: RiskRankingItem[]
  items: EquipmentItem[]
}

const API_BASE = '/api/mes/api/v1'

const SENSOR_COLORS: Record<string, string> = {
  temperature: '#dc2626',
  vibration: '#d97706',
  pressure: '#0891b2',
  current: '#15803d',
  voltage: '#7c3aed',
  spindle_load: '#db2777',
  flow_rate: '#0ea5e9',
  clamping_force: '#ea580c',
}

function MiniTrendSpark({ trend }: { trend: MiniTrend }) {
  const color = SENSOR_COLORS[trend.sensor_type] || '#dc2626'
  const min = Math.min(...trend.values)
  const max = Math.max(...trend.values)
  const range = max - min || 1
  const width = 120
  const height = 32
  const points = trend.values.map((v, i) => {
    const x = (i / (trend.values.length - 1)) * width
    const y = height - ((v - min) / range) * height
    return `${x},${y}`
  }).join(' ')

  return (
    <div className="flex items-center gap-2">
      <svg width={width} height={height} className="overflow-visible">
        <polyline
          fill="none"
          stroke={color}
          strokeWidth="1.5"
          points={points}
        />
      </svg>
      <div className="text-[10px] text-text-muted">
        {trend.label}
      </div>
    </div>
  )
}

export default function EquipmentPage() {
  const [overview, setOverview] = useState<OverviewResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState<string>('all')
  const [activeLine, setActiveLine] = useState<string>('all')
  const [sortBy, setSortBy] = useState<string>('health')
  const { alarms: realtimeAlarms, connected: wsConnected } = useAlarms()
  const navigate = useNavigate()

  useEffect(() => {
    const params = activeLine !== 'all' ? `?line_code=${encodeURIComponent(activeLine)}` : ''
    fetch(`${API_BASE}/equipments/overview${params}`)
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        return res.json()
      })
      .then((data: OverviewResponse) => {
        setError(null)
        setOverview(data)
      })
      .catch((err) => {
        setError(err.message)
      })
      .finally(() => setLoading(false))
  }, [activeLine])

  const filtered = useMemo(() => {
    if (!overview) return []
    return overview.items.filter((eq) => {
      const matchesSearch = `${eq.name} ${eq.equipment_id} ${eq.line_code}`.toLowerCase().includes(search.toLowerCase())
      const matchesStatus = statusFilter === 'all' || eq.status === statusFilter
      return matchesSearch && matchesStatus
    })
  }, [overview, search, statusFilter])

  const sorted = useMemo(() => {
    const list = [...filtered]
    switch (sortBy) {
      case 'health':
        return list.sort((a, b) => a.health_score - b.health_score)
      case 'alarms':
        return list.sort((a, b) => b.alarms_24h - a.alarms_24h)
      case 'oee':
        return list.sort((a, b) => b.oee - a.oee)
      default:
        return list
    }
  }, [filtered, sortBy])

  const statuses = useMemo(() => {
    if (!overview) return []
    return Array.from(new Set(overview.items.map((e) => e.status)))
  }, [overview])

  const summary = overview?.summary
  const byLine = overview?.by_line ?? []
  const riskRanking = overview?.risk_ranking ?? []

  const goToTrends = (equipmentId: string) => {
    navigate(`/trends?equipment_id=${encodeURIComponent(equipmentId)}&from=equipment`)
  }

  const goToWorkorders = (equipmentId: string) => {
    navigate(`/workorders?equipment_id=${encodeURIComponent(equipmentId)}&from=equipment`)
  }

  const goToKnowledgeGraph = (equipmentId: string) => {
    navigate(`/knowledge-graph?equipment_id=${encodeURIComponent(equipmentId)}&mode=diagnose&from=equipment`)
  }

  const riskReason = (item: RiskRankingItem) => {
    if (item.alarms_24h > 0 && item.top_alarm) {
      return `${item.top_alarm}，24h报警 ${item.alarms_24h} 次`
    }
    return '健康分偏低，建议关注'
  }

  return (
    <div className="p-6 max-w-7xl mx-auto">
      <div className="page-header flex items-end justify-between mb-6">
        <div>
          <div className="flex items-center gap-2 mb-1">
            <Factory className="w-4 h-4 text-brand-900" />
            <span className="label-terminal">Assets</span>
          </div>
          <h2 className="page-title">设备状态监控</h2>
          <p className="page-subtitle">查看全厂设备运行状态、健康分和待处理异常</p>
        </div>
      </div>

      {error && (
        <div className="mb-4 p-3 border border-danger/20 bg-danger-surface text-danger font-mono text-sm flex items-center gap-2 rounded-md">
          <AlertTriangle className="w-4 h-4" />
          加载失败: {error}
        </div>
      )}

      <div className="flex items-center gap-1 mb-4 border-b border-border pb-3 overflow-x-auto">
        <button
          onClick={() => setActiveLine('all')}
          className={`px-4 py-2 text-xs rounded-md transition-colors whitespace-nowrap ${
            activeLine === 'all'
              ? 'bg-brand-900 text-white'
              : 'text-text-muted hover:text-text hover:bg-surface-raised'
          }`}
        >
          全部产线
        </button>
        {byLine.map((line) => (
          <button
            key={line.line_code}
            onClick={() => setActiveLine(line.line_code)}
            className={`px-4 py-2 text-xs rounded-md transition-colors whitespace-nowrap ${
              activeLine === line.line_code
                ? 'bg-brand-900 text-white'
                : 'text-text-muted hover:text-text hover:bg-surface-raised'
            }`}
          >
            {line.name} ({line.equipment_count})
          </button>
        ))}
        {loading && (
          <span className="ml-auto text-[10px] font-mono text-text-muted uppercase tracking-wider">
            加载数据中...
          </span>
        )}
      </div>

      {summary && (
        <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-5 gap-3 mb-5">
          <StatCard label="设备总数" value={summary.total} />
          <StatCard label="运行中" value={summary.running} accent="text-success" />
          <StatCard label="故障" value={summary.fault} accent="text-danger" />
          <StatCard label="24h报警" value={summary.alarms_24h} accent="text-warning" />
          <StatCard label="在做工单" value={summary.active_workorders} accent="text-info" />
        </div>
      )}

      {wsConnected && realtimeAlarms.length > 0 && (
        <div className="mb-5 p-3 rounded-lg border border-danger/30 bg-danger-surface flex items-center gap-3">
          <AlertTriangle className="w-4 h-4 text-danger flex-shrink-0" />
          <span className="text-sm text-danger">
            当前有 <strong>{realtimeAlarms.length}</strong> 条实时报警：
            {realtimeAlarms.slice(0, 3).map((a, i) => (
              <span key={i} className="ml-2">
                {a.equipment_id} {a.message}
              </span>
            ))}
            {realtimeAlarms.length > 3 && <span className="ml-2">等</span>}
          </span>
        </div>
      )}

      {riskRanking.length > 0 && (
        <div className="mb-6 panel rounded-lg p-4">
          <div className="flex items-center gap-2 mb-3">
            <AlertTriangle className="w-4 h-4 text-danger" />
            <span className="text-sm font-semibold text-text">今日重点关注</span>
            <span className="text-xs text-text-muted">健康分最低 / 报警最多的设备</span>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            {riskRanking.slice(0, 3).map((item, idx) => (
              <div
                key={item.equipment_id}
                className="bg-bg border border-danger/20 rounded-md p-3"
              >
                <div className="flex items-center justify-between mb-2">
                  <div className="flex items-center gap-2">
                    <span className={`w-6 h-6 rounded-full flex items-center justify-center text-xs font-bold text-white ${
                      idx === 0 ? 'bg-danger' : idx === 1 ? 'bg-warning' : 'bg-text-dim'
                    }`}>
                      {idx + 1}
                    </span>
                    <span className="font-semibold text-sm">{item.name}</span>
                  </div>
                  <span className="text-danger font-mono text-sm">{item.health_score.toFixed(1)}</span>
                </div>
                <div className="h-1.5 bg-border-subtle rounded-full overflow-hidden mb-2">
                  <div className="h-full bg-danger rounded-full" style={{ width: `${item.health_score}%` }} />
                </div>
                <p className="text-xs text-text-muted">主因：{riskReason(item)}</p>
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-3 mb-6">
        <div className="relative">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-text-dim" />
          <input
            type="text"
            placeholder="搜索设备名称 / 编号 / 产线..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="input-brutal text-xs pl-9 min-w-[260px]"
          />
        </div>
        <div className="flex items-center gap-2">
          <span className="text-xs text-text-muted">状态</span>
          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="input-brutal text-xs min-w-[120px] px-3"
          >
            <option value="all">全部</option>
            {statuses.map((s) => (
              <option key={s} value={s}>
                {s === 'running' ? '运行中' : s === 'idle' ? '待机' : s === 'fault' ? '故障' : s === 'maintenance' ? '维护中' : s === 'offline' ? '离线' : s}
              </option>
            ))}
          </select>
        </div>
        <div className="flex items-center gap-2">
          <span className="text-xs text-text-muted">排序</span>
          <select
            value={sortBy}
            onChange={(e) => setSortBy(e.target.value)}
            className="input-brutal text-xs min-w-[140px] px-3"
          >
            <option value="health">健康分（低→高）</option>
            <option value="alarms">报警数（多→少）</option>
            <option value="oee">OEE（高→低）</option>
          </select>
        </div>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
        {sorted.map((eq) => {
          const healthLow = eq.health_score < 60

          return (
            <div
              key={eq.equipment_id}
              id={`eq-card-${eq.equipment_id}`}
              className="panel rounded-lg hover:bg-surface-raised transition-colors flex flex-col"
            >
              <div className="flex items-start justify-between p-4 border-b border-border">
                <div>
                  <h3 className="font-semibold text-base text-text">{eq.name}</h3>
                  <p className="text-xs text-text-muted mt-0.5">{eq.equipment_id}</p>
                </div>
                <StatusBadge status={eq.status} />
              </div>

              <div className="px-4 pt-4 pb-3">
                <div className="flex items-center justify-between mb-2">
                  <span className="text-xs text-text-muted flex items-center gap-0.5">
                    健康评分
                    <TooltipHint>近 24h 报警扣分：critical 扣 8 分/次，warning 扣 3 分/次，保底 30 分</TooltipHint>
                  </span>
                  <span className={`text-sm font-semibold ${healthLow ? 'text-danger' : 'text-success'}`}>
                    {eq.health_score.toFixed(1)} / 100
                  </span>
                </div>
                <div className="h-2 bg-border-subtle rounded-full overflow-hidden">
                  <div
                    className={`h-full rounded-full transition-all ${healthLow ? 'bg-danger' : 'bg-success'}`}
                    style={{ width: `${eq.health_score}%` }}
                  />
                </div>
              </div>

              <div className="px-4 pb-4 grid grid-cols-3 gap-3">
                <div>
                  <p className="text-[10px] text-text-muted mb-0.5 flex items-center gap-0.5">
                    OEE
                    <TooltipHint>设备综合效率，数值越高说明设备利用率越好</TooltipHint>
                  </p>
                  <p className="text-sm font-semibold text-text">{eq.oee}%</p>
                </div>
                <div>
                  <p className="text-[10px] text-text-muted mb-0.5 flex items-center gap-0.5">
                    MTBF
                    <TooltipHint>平均无故障运行时间</TooltipHint>
                  </p>
                  <p className="text-sm font-semibold text-text">{eq.mtbf_hours}h</p>
                </div>
                <div>
                  <p className="text-[10px] text-text-muted mb-0.5">24h报警</p>
                  <p className="text-sm font-semibold text-text">{eq.alarms_24h}</p>
                </div>
              </div>

              {eq.mini_trend && (
                <div className="px-4 pb-4 border-t border-border">
                  <div className="flex items-center justify-between mt-3 mb-1">
                    <p className="text-[10px] text-text-muted">最近24小时趋势</p>
                    <TrendingUp className="w-3 h-3 text-text-dim" />
                  </div>
                  <MiniTrendSpark trend={eq.mini_trend} />
                </div>
              )}

              {eq.sensors_summary.length > 0 && (
                <div className="px-4 pb-4 border-t border-border">
                  <p className="text-[10px] text-text-muted mt-3 mb-2">实时读数</p>
                  <div className="space-y-1.5">
                    {eq.sensors_summary.slice(0, 4).map((s) => {
                      const colorClass = s.status === 'critical' ? 'text-danger' : s.status === 'warning' ? 'text-warning' : 'text-text'
                      return (
                        <div key={s.sensor_type} className="flex items-center justify-between text-xs">
                          <span className="text-text-muted">{s.label}</span>
                          <span className={`font-medium ${colorClass}`}>
                            {s.value.toFixed(1)} <span className="text-text-muted">{s.unit}</span>
                          </span>
                        </div>
                      )
                    })}
                  </div>
                </div>
              )}

              <div className="px-4 py-3 border-t border-border mt-auto">
                <div className="grid grid-cols-3 gap-2">
                  <button
                    onClick={() => goToTrends(eq.equipment_id)}
                    className="flex items-center justify-center gap-1 px-2 py-2 text-xs border border-border rounded-md hover:bg-surface-raised transition-colors text-text"
                    title="查看趋势"
                  >
                    <BarChart3 className="w-3.5 h-3.5" /> 趋势
                  </button>
                  <button
                    onClick={() => goToWorkorders(eq.equipment_id)}
                    className="flex items-center justify-center gap-1 px-2 py-2 text-xs border border-border rounded-md hover:bg-surface-raised transition-colors text-text"
                    title="关联工单"
                  >
                    <ListTodo className="w-3.5 h-3.5" /> 工单
                  </button>
                  <button
                    onClick={() => goToKnowledgeGraph(eq.equipment_id)}
                    className="flex items-center justify-center gap-1 px-2 py-2 text-xs border border-brand-900/30 bg-brand-900/5 rounded-md hover:bg-brand-900/10 transition-colors text-brand-900"
                    title="智能诊断"
                  >
                    <Brain className="w-3.5 h-3.5" /> 诊断
                  </button>
                </div>
                <IncidentBadge equipmentId={eq.equipment_id} />
              </div>
            </div>
          )
        })}
      </div>

      {sorted.length === 0 && !loading && (
        <div className="text-center py-16 border border-dashed border-border rounded-lg">
          <Factory className="w-8 h-8 text-text-dim mx-auto mb-3" />
          <p className="text-sm text-text-muted">未找到匹配设备</p>
        </div>
      )}
    </div>
  )
}

function IncidentBadge({ equipmentId }: { equipmentId: string }) {
  const { summary } = useEquipmentIncidentSummary(equipmentId)
  const navigate = useNavigate()

  if (!summary) return null
  if (summary.open_incidents === 0 && summary.resolved_today === 0) return null

  if (summary.open_incidents > 0) {
    const hasCritical = summary.critical_incidents > 0
    const hasWarning = summary.warning_incidents > 0
    const severityClass = hasCritical
      ? 'border-danger/30 bg-danger-surface text-danger hover:bg-danger-surface/80'
      : 'border-warning/30 bg-warning-surface text-warning hover:bg-warning-surface/80'
    return (
      <button
        onClick={() => navigate(`/incidents?equipment_id=${encodeURIComponent(equipmentId)}`)}
        className={`mt-2 w-full flex items-center justify-center gap-1.5 px-2 py-1.5 text-xs rounded-md transition-colors border ${severityClass}`}
      >
        <AlertTriangle className="w-3 h-3" />
        {hasCritical && `危急 · ${summary.critical_incidents}`}
        {hasCritical && hasWarning && ' / '}
        {hasWarning && `警告 · ${summary.warning_incidents}`}
      </button>
    )
  }

  return (
    <div className="mt-2 text-[10px] text-text-muted text-center">
      今日已解决 {summary.resolved_today} 个事件
    </div>
  )
}
