import { Outlet, NavLink } from 'react-router-dom'
import {
  MessageSquare,
  Activity,
  GitBranch,
  ClipboardList,
  TrendingUp,
  AlertTriangle,
  Factory,
} from 'lucide-react'

const navItems = [
  { to: '/', icon: MessageSquare, label: '智能诊断', code: 'DIAG' },
  { to: '/equipment', icon: Activity, label: '设备状态', code: 'EQPT' },
  { to: '/knowledge-graph', icon: GitBranch, label: '知识图谱', code: 'KNOW' },
  { to: '/incidents', icon: AlertTriangle, label: '事件中心', code: 'INCD' },
  { to: '/workorders', icon: ClipboardList, label: '工单管理', code: 'WORK' },
  { to: '/trends', icon: TrendingUp, label: '趋势分析', code: 'TREND' },
]

export default function Layout() {
  return (
    <div className="flex h-screen bg-bg text-text">
      {/* Sidebar */}
      <aside className="w-64 flex-shrink-0 border-r border-border bg-surface flex flex-col">
        {/* Logo block */}
        <div className="p-5 border-b border-border flex items-center gap-3">
          <div className="w-10 h-10 border border-border-strong bg-bg flex items-center justify-center">
            <Factory className="w-5 h-5 text-text" />
          </div>
          <div>
            <h1 className="font-semibold text-base tracking-tight leading-tight">MfgBrain</h1>
            <p className="text-[10px] font-mono uppercase tracking-widest text-text-muted">MES v2.6</p>
          </div>
        </div>

        {/* System ticker */}
        <div className="px-4 py-2 border-b border-border bg-bg">
          <div className="flex items-center justify-between text-[10px] font-mono uppercase tracking-wider text-text-muted">
            <span className="flex items-center gap-1.5">
              <span className="w-1.5 h-1.5 rounded-full bg-success" />
              系统在线
            </span>
            <span>{new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })}</span>
          </div>
        </div>

        {/* Navigation */}
        <nav className="flex-1 px-2 py-3 space-y-0.5">
          {navItems.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.to === '/'}
              className={({ isActive }) =>
                `group flex items-center gap-3 px-3 py-2.5 text-sm font-medium transition-colors rounded-md ${
                  isActive
                    ? 'bg-surface-raised text-text border-l-2 border-brand-900'
                    : 'text-text-muted hover:text-text hover:bg-surface-raised'
                }`
              }
            >
              <item.icon className="w-4 h-4" />
              <span>{item.label}</span>
              <span className="ml-auto text-[10px] font-mono text-text-dim opacity-60 group-hover:opacity-100">
                {item.code}
              </span>
            </NavLink>
          ))}
        </nav>

      </aside>

      {/* Main Content */}
      <main className="flex-1 overflow-auto scrollbar-thin relative">
        <Outlet />
      </main>
    </div>
  )
}
