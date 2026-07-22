import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { AlertTriangle, CheckCircle2, Clock, Activity, Wrench, Brain } from 'lucide-react'
import { useIncidents, useIncidentTimeline } from '../hooks/useIncidents'

const statusBadge: Record<string, string> = {
  open: 'bg-danger-surface text-danger border-danger/30',
  in_progress: 'bg-warning-surface text-warning border-warning/30',
  resolved: 'bg-success-surface text-success border-success/30',
}

const statusLabel: Record<string, string> = {
  open: '未关闭',
  in_progress: '处理中',
  resolved: '已解决',
}

const eventIcon: Record<string, React.ReactNode> = {
  anomaly_start: <Activity className="w-3.5 h-3.5" />,
  alarm: <AlertTriangle className="w-3.5 h-3.5" />,
  workorder: <Wrench className="w-3.5 h-3.5" />,
  diagnosis: <Brain className="w-3.5 h-3.5" />,
  maintenance: <CheckCircle2 className="w-3.5 h-3.5" />,
}

export default function IncidentsPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const [selectedId, setSelectedId] = useState<string | null>(searchParams.get('incident_id'))
  const equipmentFilter = searchParams.get('equipment_id') || undefined
  const statusFilter = searchParams.get('status') || undefined

  const { items, loading } = useIncidents(equipmentFilter, statusFilter, 50)
  const { timeline, loading: timelineLoading } = useIncidentTimeline(selectedId)

  const deduplicatedItems = useMemo(() => {
    const seen = new Set<string>()
    return items.filter((item) => {
      const key = `${item.title}|${item.equipment_id}|${item.started_at}`
      if (seen.has(key)) return false
      seen.add(key)
      return true
    })
  }, [items])

  const selectIncident = (id: string) => {
    setSelectedId(id)
    const next = new URLSearchParams(searchParams)
    next.set('incident_id', id)
    setSearchParams(next)
  }

  return (
    <div className="h-full flex gap-4 p-4">
      <div className="w-80 flex-shrink-0 panel rounded-lg p-4 overflow-hidden flex flex-col">
        <div className="flex items-center gap-2 mb-3">
          <AlertTriangle className="w-4 h-4 text-brand-900" />
          <span className="label-terminal">Incidents</span>
        </div>
        <h2 className="page-title mb-4">事件中心</h2>

        {loading && <div className="text-xs text-text-muted">加载事件中...</div>}

        <div className="flex-1 overflow-y-auto space-y-2 pr-1">
          {deduplicatedItems.map((item) => (
            <button
              key={item.incident_id}
              onClick={() => selectIncident(item.incident_id)}
              className={`w-full text-left p-3 rounded-md border transition-colors ${
                selectedId === item.incident_id
                  ? 'bg-brand-50 border-brand-300'
                  : 'bg-bg border-border hover:border-brand-200'
              }`}
            >
              <div className="flex items-center justify-between mb-1">
                <span className="font-medium text-sm">{item.title}</span>
                <span className={`text-[10px] px-1.5 py-0.5 rounded border ${statusBadge[item.status]}`}>
                  {statusLabel[item.status]}
                </span>
              </div>
              <div className="text-xs text-text-muted mb-1">
                {item.equipment_name || item.equipment_id}
              </div>
              <div className="flex items-center gap-3 text-[10px] text-text-muted">
                <span className="flex items-center gap-1">
                  <Clock className="w-3 h-3" />
                  {new Date(item.started_at).toLocaleString()}
                </span>
                <span>报警 {item.alarm_count} 次</span>
              </div>
            </button>
          ))}
        </div>
      </div>

      <div className="flex-1 panel rounded-lg p-4 overflow-hidden flex flex-col">
        {selectedId && timeline ? (
          <>
            <div className="flex items-center justify-between mb-4">
              <div>
                <h3 className="page-title">{timeline.title}</h3>
                <div className="text-xs text-text-muted mt-0.5">
                  {timeline.equipment_id} · {statusLabel[timeline.status]}
                </div>
              </div>
              <span className={`text-xs px-2 py-1 rounded border ${statusBadge[timeline.status]}`}>
                {statusLabel[timeline.status]}
              </span>
            </div>

            {timelineLoading ? (
              <div className="text-xs text-text-muted">加载时间线...</div>
            ) : (
              <div className="flex-1 overflow-y-auto">
                <div className="relative pl-4 border-l border-border space-y-6">
                  {timeline.events.map((ev, idx) => (
                    <div key={idx} className="relative">
                      <div className="absolute -left-[21px] top-0 w-4 h-4 rounded-full bg-bg border border-brand-300 flex items-center justify-center text-brand-700">
                        {eventIcon[ev.type] || <Activity className="w-3 h-3" />}
                      </div>
                      <div className="text-[10px] text-text-muted mb-0.5">
                        {new Date(ev.timestamp).toLocaleString()}
                      </div>
                      <div className="font-medium text-sm">{ev.title}</div>
                      <div className="text-xs text-text-muted">{ev.description}</div>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </>
        ) : (
          <div className="h-full flex flex-col items-center justify-center text-text-muted">
            <Activity className="w-10 h-10 mb-3 opacity-30" />
            <div className="text-sm">选择一个事件查看完整故事时间线</div>
          </div>
        )}
      </div>
    </div>
  )
}
