interface StatCardProps {
  label: React.ReactNode
  value: React.ReactNode
  accent?: string
  hint?: React.ReactNode
}

export default function StatCard({ label, value, accent = 'text-text', hint }: StatCardProps) {
  return (
    <div className="panel rounded-lg p-4">
      <div className="flex items-center gap-1 mb-1">
        <span className="text-xs text-text-muted">{label}</span>
        {hint && <span className="text-[10px]">{hint}</span>}
      </div>
      <p className={`text-3xl font-semibold tracking-tight ${accent}`}>{value}</p>
    </div>
  )
}
