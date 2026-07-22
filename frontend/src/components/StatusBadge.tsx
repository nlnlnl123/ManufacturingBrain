import { Activity, AlertTriangle, Clock, Pause, Wrench } from 'lucide-react'

interface StatusBadgeProps {
  status: string
  showLabel?: boolean
  size?: 'sm' | 'md'
}

const config: Record<string, { label: string; color: string; border: string; surface: string; icon: typeof Activity }> = {
  running: { label: '运行中', color: 'text-success', border: 'border-success/30', surface: 'bg-success-surface', icon: Activity },
  idle: { label: '待机', color: 'text-warning', border: 'border-warning/30', surface: 'bg-warning-surface', icon: Pause },
  fault: { label: '故障', color: 'text-danger', border: 'border-danger/30', surface: 'bg-danger-surface', icon: AlertTriangle },
  maintenance: { label: '维护中', color: 'text-info', border: 'border-info/30', surface: 'bg-info-surface', icon: Wrench },
  offline: { label: '离线', color: 'text-text-muted', border: 'border-border-strong', surface: 'bg-surface-raised', icon: Clock },
}

export default function StatusBadge({ status, showLabel = true, size = 'md' }: StatusBadgeProps) {
  const c = config[status] || config.offline
  const Icon = c.icon
  const padding = size === 'sm' ? 'px-1.5 py-0.5' : 'px-2 py-1'
  const textSize = size === 'sm' ? 'text-[10px]' : 'text-xs'
  const iconSize = size === 'sm' ? 'w-3 h-3' : 'w-3.5 h-3.5'

  return (
    <span className={`inline-flex items-center gap-1 rounded border ${padding} ${c.border} ${c.color} ${c.surface}`}>
      <Icon className={iconSize} />
      {showLabel && <span className={`${textSize} font-medium`}>{c.label}</span>}
    </span>
  )
}
