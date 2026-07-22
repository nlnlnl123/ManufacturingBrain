import { useState, useCallback } from 'react'
import { ThumbsUp, ThumbsDown, Loader2, CheckCircle2, AlertCircle, X } from 'lucide-react'
import type { ToolCallStep } from '../stores/ChatContext'

// ---------------------------------------------------------------------------
// 类型
// ---------------------------------------------------------------------------

interface PatternData {
  pattern_id: string
  pattern_name: string
  score: number
  symptom_similarity?: number
  alarm_overlap?: number
  pattern_confidence?: number
  matched_symptoms?: string[]
  matched_alarms?: string[]
  solutions?: string[]
}

interface FeedbackState {
  patternId: string
  status: 'idle' | 'sending' | 'done' | 'error'
  action: 'accepted' | 'rejected' | null
  message?: string
}

// ---------------------------------------------------------------------------
// 解析工具步骤中的模式数据
// ---------------------------------------------------------------------------

function extractPatternsFromSteps(steps: ToolCallStep[]): PatternData[] {
  const patterns: PatternData[] = []
  const seen = new Set<string>()

  for (const step of steps) {
    if (!step.response) continue

    let data: unknown

    // 尝试解析 JSON 字符串
    if (typeof step.response === 'string') {
      try {
        data = JSON.parse(step.response)
      } catch {
        continue
      }
    } else {
      data = step.response
    }

    // 提取模式列表
    const candidates = extractPatternList(data)
    for (const p of candidates) {
      if (!seen.has(p.pattern_id)) {
        seen.add(p.pattern_id)
        patterns.push(p)
      }
    }
  }

  return patterns
}

function extractPatternList(data: unknown): PatternData[] {
  // 1. 直接是数组
  if (Array.isArray(data)) {
    return data.filter(isPatternData)
  }

  // 2. 对象包含 matches / results / patterns 字段
  if (data && typeof data === 'object') {
    const obj = data as Record<string, unknown>
    for (const key of ['matches', 'results', 'patterns', 'candidates']) {
      if (Array.isArray(obj[key])) {
        const found = obj[key].filter(isPatternData)
        if (found.length > 0) return found
      }
    }

    // 3. 对象本身包含 pattern_id
    if (isPatternData(obj)) return [obj]
  }

  return []
}

function isPatternData(obj: unknown): obj is PatternData {
  if (!obj || typeof obj !== 'object') return false
  const o = obj as Record<string, unknown>
  return (
    typeof o.pattern_id === 'string' &&
    !!o.pattern_id &&
    typeof o.pattern_name === 'string' &&
    typeof o.score === 'number'
  )
}

// ---------------------------------------------------------------------------
// 组件
// ---------------------------------------------------------------------------

interface PatternFeedbackProps {
  steps: ToolCallStep[]
  messageId: string
}

export default function PatternFeedback({ steps, messageId }: PatternFeedbackProps) {
  const [feedbackMap, setFeedbackMap] = useState<Record<string, FeedbackState>>({})
  const [rejectInput, setRejectInput] = useState<Record<string, string>>({})
  const [showRejectInput, setShowRejectInput] = useState<Record<string, boolean>>({})

  const patterns = extractPatternsFromSteps(steps)
  if (patterns.length === 0) return null

  const getState = (pid: string) => feedbackMap[pid] ?? { patternId: pid, status: 'idle', action: null }

  const sendFeedback = useCallback(
    async (patternId: string, accepted: boolean, actualPatternId?: string) => {
      setFeedbackMap((prev) => ({
        ...prev,
        [patternId]: { patternId, status: 'sending', action: accepted ? 'accepted' : 'rejected' },
      }))

      try {
        const body: Record<string, unknown> = {
          pattern_id: patternId,
          accepted,
        }
        if (!accepted && actualPatternId) {
          body.actual_pattern_id = actualPatternId
        }

        const res = await fetch('/api/mfgbrain/api/v1/feedback', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        })

        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: { message: `HTTP ${res.status}` } }))
          throw new Error(err.detail?.message ?? `HTTP ${res.status}`)
        }

        const data = await res.json()
        setFeedbackMap((prev) => ({
          ...prev,
          [patternId]: {
            patternId,
            status: 'done',
            action: accepted ? 'accepted' : 'rejected',
            message: `置信度: ${data.changes?.[patternId]?.before ?? '?'} → ${data.changes?.[patternId]?.after ?? '?'}`,
          },
        }))
      } catch (err) {
        setFeedbackMap((prev) => ({
          ...prev,
          [patternId]: {
            patternId,
            status: 'error',
            action: accepted ? 'accepted' : 'rejected',
            message: err instanceof Error ? err.message : '请求失败',
          },
        }))
      }
    },
    [],
  )

  const handleAccept = (pid: string) => sendFeedback(pid, true)

  const handleRejectClick = (pid: string) => {
    setShowRejectInput((prev) => {
      const next = { ...prev, [pid]: !prev[pid] }
      if (!next[pid]) setRejectInput((r) => ({ ...r, [pid]: '' }))
      return next
    })
  }

  const handleRejectSubmit = (pid: string) => {
    const input = rejectInput[pid]?.trim() || undefined
    sendFeedback(pid, false, input)
    setShowRejectInput((prev) => ({ ...prev, [pid]: false }))
  }

  // 如果有全部已反馈，统一显示完成状态
  const allDone = patterns.every((p) => feedbackMap[p.pattern_id]?.status === 'done')

  return (
    <div className="pt-3 space-y-2">
      <div className="flex items-center gap-2 text-[10px] font-mono uppercase tracking-wider text-text-muted">
        <ThumbsUp className="w-3 h-3" />
        <span>诊断结果反馈</span>
        {allDone && (
          <span className="flex items-center gap-1 px-1.5 py-0.5 rounded bg-emerald-50 border border-emerald-200 text-emerald-700">
            <CheckCircle2 className="w-3 h-3" />
            已全部反馈
          </span>
        )}
      </div>

      <div className="flex flex-wrap gap-2">
        {patterns.map((p) => {
          const state = getState(p.pattern_id)
          const isSending = state.status === 'sending'
          const isDone = state.status === 'done'
          const isError = state.status === 'error'

          return (
            <div
              key={`${messageId}-${p.pattern_id}`}
              className={`border rounded-md overflow-hidden ${
                isDone
                  ? state.action === 'accepted'
                    ? 'border-emerald-200 bg-emerald-50/30'
                    : 'border-red-200 bg-red-50/30'
                  : 'border-border bg-surface'
              }`}
            >
              {/* 头部：模式名 + 置信度 */}
              <div className="flex items-center gap-2 px-2.5 py-1.5 border-b border-border/50">
                <span className="text-[11px] font-mono font-medium text-text truncate max-w-[140px]">
                  {p.pattern_name}
                </span>
                <span className="px-1 py-0.5 rounded bg-surface-raised border border-border text-[9px] font-mono text-text-muted">
                  {(p.pattern_confidence ?? 0.5 * p.score).toFixed(2)}
                </span>
                {isDone && (
                  <span className="ml-auto">
                    {state.action === 'accepted' ? (
                      <CheckCircle2 className="w-3 h-3 text-emerald-600" />
                    ) : (
                      <X className="w-3 h-3 text-red-500" />
                    )}
                  </span>
                )}
                {isError && <AlertCircle className="w-3 h-3 text-red-500 ml-auto" />}
              </div>

              {/* 操作区 */}
              <div className="px-2.5 py-2">
                {isDone ? (
                  <p className="text-[10px] font-mono text-text-muted">{state.message}</p>
                ) : isSending ? (
                  <div className="flex items-center gap-1.5 text-[10px] font-mono text-text-muted">
                    <Loader2 className="w-3 h-3 animate-spin" />
                    提交中...
                  </div>
                ) : (
                  <div className="flex flex-wrap items-center gap-1.5">
                    <button
                      onClick={() => handleAccept(p.pattern_id)}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded border border-emerald-200 bg-emerald-50 text-emerald-700 hover:bg-emerald-100 text-[10px] font-mono transition-colors"
                    >
                      <ThumbsUp className="w-2.5 h-2.5" />
                      确认命中
                    </button>
                    <button
                      onClick={() => handleRejectClick(p.pattern_id)}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded border border-red-200 bg-red-50 text-red-600 hover:bg-red-100 text-[10px] font-mono transition-colors"
                    >
                      <ThumbsDown className="w-2.5 h-2.5" />
                      误判
                    </button>

                    {showRejectInput[p.pattern_id] && (
                      <div className="flex items-center gap-1.5 w-full mt-1.5">
                        <input
                          type="text"
                          value={rejectInput[p.pattern_id] ?? ''}
                          onChange={(e) =>
                            setRejectInput((prev) => ({ ...prev, [p.pattern_id]: e.target.value }))
                          }
                          placeholder="标注真实模式 ID（可选）"
                          className="flex-1 min-w-0 px-2 py-1 border border-border bg-bg text-[10px] font-mono text-text placeholder:text-text-dim rounded focus:outline-none focus:border-brand-600"
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') handleRejectSubmit(p.pattern_id)
                          }}
                          autoFocus
                        />
                        <button
                          onClick={() => handleRejectSubmit(p.pattern_id)}
                          className="px-2 py-1 rounded bg-red-500 text-white text-[10px] font-mono hover:bg-red-600 transition-colors"
                        >
                          提交
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}
