import { HelpCircle } from 'lucide-react'

interface TooltipHintProps {
  children: React.ReactNode
}

export default function TooltipHint({ children }: TooltipHintProps) {
  return (
    <span className="group relative inline-flex items-center ml-1">
      <HelpCircle className="w-3 h-3 text-text-dim cursor-help" />
      <span className="pointer-events-none absolute left-full top-1/2 -translate-y-1/2 ml-2 w-48 p-2 bg-surface border border-border-strong rounded shadow-lg text-[11px] text-text-muted opacity-0 group-hover:opacity-100 transition-opacity z-50">
        {children}
      </span>
    </span>
  )
}
