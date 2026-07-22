import { useState, useRef, useEffect } from 'react'
import { Send, Bot, User, Loader2, Terminal, Trash2, Sparkles, Server, Database, BrainCircuit, ChevronDown, ChevronRight, ThumbsUp, ThumbsDown } from 'lucide-react'
import MarkdownContent from '../components/MarkdownContent'
import PatternFeedback from '../components/PatternFeedback'
import { useChatStore, type ToolCallStep, type Message } from '../stores/ChatContext'

// ---------------------------------------------------------------------------
// 类型定义
// ---------------------------------------------------------------------------

interface StreamEventData {
  type?: string
  content?: string
  id?: string
  name?: string
  kind?: ToolCallStep['kind']
  args?: Record<string, unknown>
  result?: unknown
  message?: string
  [key: string]: unknown
}

interface StreamEvent {
  type: string
  data: StreamEventData | string
}

// ---------------------------------------------------------------------------
// 常量
// ---------------------------------------------------------------------------

const CHAT_API = '/api/hermes/v1/chat/completions'

// ---------------------------------------------------------------------------
// 推荐指令池 — 来自 mfgbrain/evaluation/dataset.py 评测数据集（全部 8 个场景）
// 每次打开页面从中随机选取 4 条
// ---------------------------------------------------------------------------

const SUGGESTION_POOL = [
  // ── equipment_status: 设备状态查询 ──
  'A-03-001 当前状态如何？',
  '帮我查一下 A-03-002 的运行状态和健康度。',
  'A-03-003 现在在线吗？',
  'B-01-001 当前运行正常吗？',
  'B-01-002 的状态和健康评分是多少？',
  'A-03-001 当前是运行中还是待机？',
  'A-03-002 最近有没有报警？',

  // ── fault_diagnosis: 设备过热 ──
  'A-03-001 设备过热，temperature传感器出现异常，可能是什么原因？请给出最可能的故障模式编号。',
  '分析 A-03-001 的振动突增故障，vibration数据偏离正常范围。请给出最可能的故障模式编号。',
  'A-03-002 压力下降，帮忙诊断一下。请给出最可能的故障模式编号。',
  '分析 B-01-001 的夹紧力不足故障，clamping_force数据偏离正常范围。请给出最可能的故障模式编号。',

  // ── quality_analysis: 质量分析 ──
  'A-03-001 最近质量异常，帮我分析一下原因。',
  'A-03-002 的不良率有点高， defects 主要有哪些？',
  '分析 A-03-003 最近 24 小时的质量检测数据。',
  'B-01-001 产品缺陷分布如何？风险等级是什么？',
  'B-01-002 良品率下降，可能和哪些传感器异常有关？',

  // ── workorder: 工单管理 ──
  'A-03-001 有哪些待处理工单？',
  '查询 B-01-001 已完成的工单。',
  '有哪些高优先级的工单？',
  '帮我创建一条 A-03-003 的预防性维护工单。',
  '工单 WO-001 的详情是什么？',
  '过去 7 天 B-01-001 有哪些工单？',

  // ── spare_part: 备件查询 ──
  'SP-BEARING-001 备件库存还有多少？',
  '查询 SP-PUMP-001 的备件信息。',
  'A-03-001 有哪些兼容备件？',
  'SP-BELT-001 可以用在哪些设备上？',
  '哪些备件库存低于安全库存？',

  // ── report: 报告生成 ──
  '生成今天的工厂运营日报。',
  '给我一份全厂设备状态汇总报告。',
  '今天产线整体情况如何？',
  '生成本周的运营周报。',

  // ── ambiguous_intent: 模糊意图 ──
  '那台设备现在状态怎么样？',
  '帮我创建个维修工单',
  'A-03-001 怎么了？',
  'A-03-001 的温度和振动怎么样？',

  // ── complex_task: 复杂任务 ──
  '查 A-03-001 的运行状态和兼容备件，然后基于结果诊断故障原因。',
  'A-03-001 和 A-03-002 的健康度都查一下，然后给更差的设备创建保养工单。',
  '查 B-01-001 的运行状态和最近工单，如果状态异常就创建维修工单。',
]

function getRandomSuggestions(pool: string[], count: number): string[] {
  const shuffled = [...pool]
  for (let i = shuffled.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1))
    ;[shuffled[i], shuffled[j]] = [shuffled[j], shuffled[i]]
  }
  return shuffled.slice(0, count)
}

// ---------------------------------------------------------------------------
// 设备清单缓存（用于反问兜底：Hermes 未发 clarify_options 时前端自己拉）
// ---------------------------------------------------------------------------

const CLARIFY_REGEX = /请(问|提供|告诉)|哪(条|台)|设备ID|产线编号|设备编号/

let equipmentIdsCache: string[] | null = null

async function fetchEquipmentIds(): Promise<string[]> {
  if (equipmentIdsCache) return equipmentIdsCache
  try {
    const res = await fetch('/api/mes/api/v1/equipments')
    if (!res.ok) return []
    const data = await res.json()
    const items: { equipment_id: string }[] = Array.isArray(data) ? data : (data.items ?? [])
    equipmentIdsCache = items.map((i) => i.equipment_id).filter(Boolean)
    return equipmentIdsCache
  } catch {
    return []
  }
}

// ---------------------------------------------------------------------------
// Skill 触发标记解析
// ---------------------------------------------------------------------------

const SKILL_LABELS: Record<string, { display: string; description: string }> = {
  equipment_status: { display: '设备状态', description: '设备状态与报警概览' },
  fault_diagnosis: { display: '故障诊断', description: '设备故障智能诊断' },
  quality_analysis: { display: '质量分析', description: '质量异常根因分析' },
  workorder: { display: '工单管理', description: '工单查询与创建' },
  spare_part: { display: '备件查询', description: '备件库存查询' },
  report: { display: '运营日报', description: '综合日报一键生成' },
  complex_task: { display: '复杂任务', description: '复杂任务拆分与多步执行' },
}

const SKILL_RE = /^⚡ SKILL:\s*([a-z_]+)\s*\n?/i

function extractSkillTrigger(content: string): { name?: string; cleaned: string } {
  const match = content.match(SKILL_RE)
  if (!match) return { cleaned: content }
  const name = match[1].toLowerCase()
  return { name, cleaned: content.replace(SKILL_RE, '') }
}

const STEP_ICONS: Record<ToolCallStep['type'], typeof Server> = {
  mcp_call: Server,
  kg_query: Database,
  thinking: BrainCircuit,
  tool_result: Terminal,
}

const STEP_LABELS: Record<ToolCallStep['type'], string> = {
  mcp_call: 'MCP Server 调用',
  kg_query: '知识图谱查询',
  thinking: '思考过程',
  tool_result: '工具执行结果',
}

const STEP_COLORS: Record<ToolCallStep['type'], { border: string; bg: string; text: string; icon: string }> = {
  mcp_call: {
    border: 'border-blue-200',
    bg: 'bg-blue-50/60',
    text: 'text-blue-900',
    icon: 'text-blue-600',
  },
  kg_query: {
    border: 'border-purple-200',
    bg: 'bg-purple-50/60',
    text: 'text-purple-900',
    icon: 'text-purple-600',
  },
  thinking: {
    border: 'border-amber-200',
    bg: 'bg-amber-50/60',
    text: 'text-amber-900',
    icon: 'text-amber-600',
  },
  tool_result: {
    border: 'border-emerald-200',
    bg: 'bg-emerald-50/60',
    text: 'text-emerald-900',
    icon: 'text-emerald-600',
  },
}

// ---------------------------------------------------------------------------
// 辅助函数
// ---------------------------------------------------------------------------

function formatJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

function generateId(prefix = 'id'): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return `${prefix}-${crypto.randomUUID()}`
  }
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 9)}`
}

function parseStreamEvent(raw: string): StreamEvent | null {
  let eventType = 'message'
  const dataLines: string[] = []
  for (const line of raw.split('\n')) {
    if (line.startsWith('event:')) {
      eventType = line.slice(6).trim()
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).trim())
    }
  }
  const dataStr = dataLines.join('\n')
  if (!dataStr) return null
  try {
    return { type: eventType, data: JSON.parse(dataStr) as StreamEventData }
  } catch {
    return { type: eventType, data: dataStr }
  }
}

function classifyToolCall(name?: string, kind?: ToolCallStep['kind']): ToolCallStep['type'] {
  if (kind === 'kg_query') return 'kg_query'
  if (kind === 'mcp_call') return 'mcp_call'
  const n = (name ?? '').toLowerCase()
  if (n.includes('subgraph') || n.includes('knowledge') || n.includes('graph') || n.includes('neo4j')) {
    return 'kg_query'
  }
  return 'mcp_call'
}

// ---------------------------------------------------------------------------
// 组件
// ---------------------------------------------------------------------------

export default function ChatPage() {
  const { state, dispatch, abortControllerRef, clear } = useChatStore()
  const { messages, input, isLoading } = state
  const [suggestions] = useState(() => getRandomSuggestions(SUGGESTION_POOL, 4))
  const [sessionId, setSessionId] = useState<string>(() => {
    const saved = localStorage.getItem('chat_session_id')
    if (saved) return saved
    const id = 'sess-' + Math.random().toString(36).slice(2, 10)
    localStorage.setItem('chat_session_id', id)
    return id
  })
  const scrollRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLTextAreaElement>(null)

  // 自动滚动到最新消息
  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: 'smooth' })
  }, [messages])

  const sendText = async (text: string) => {
    const trimmed = text.trim()
    if (!trimmed || isLoading) return

    const userMsg: Message = {
      id: 'u-' + Date.now(),
      role: 'user',
      content: trimmed,
      timestamp: new Date(),
      steps: [],
    }
    dispatch({ type: 'ADD_MESSAGE', payload: userMsg })
    dispatch({ type: 'SET_INPUT', payload: '' })
    dispatch({ type: 'SET_LOADING', payload: true })

    const assistantId = 'a-' + Date.now()
    dispatch({
      type: 'ADD_MESSAGE',
      payload: {
        id: assistantId,
        role: 'assistant',
        content: '',
        timestamp: new Date(),
        isStreaming: true,
        steps: [],
      },
    })

    const history = messages
      .filter((m) => m.id !== 'welcome' && m.id !== 'welcome-clear')
      .map((m) => ({ role: m.role, content: m.content }))

    // 创建新的 AbortController，用于管理本次请求
    const controller = new AbortController()
    abortControllerRef.current = controller

    const token = localStorage.getItem('access_token') || ''
    const userId = localStorage.getItem('user_id') || ''

    try {
      const res = await fetch(CHAT_API, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
          ...(userId ? { 'X-User-Id': userId } : {}),
        },
        body: JSON.stringify({
          model: 'hermes-agent',
          messages: [...history, { role: 'user', content: trimmed }],
          stream: true,
          session_id: sessionId,
        }),
        signal: controller.signal,
      })

      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`)
      }

      const reader = res.body?.getReader()
      if (!reader) {
        throw new Error('响应流不可用')
      }

      const decoder = new TextDecoder('utf-8')
      let buffer = ''
      // 流式跟踪（用于 done 时的反问兜底）
      let hasToolCall = false
      let hasSkillTrigger = false
      let hasClarifyOptionsEvent = false
      let accumulatedContent = ''

      while (true) {
        const { done, value } = await reader.read()
        if (done) break

        buffer += decoder.decode(value, { stream: true })
        const parts = buffer.split('\n\n')
        buffer = parts.pop() ?? ''

        for (const part of parts) {
          const event = parseStreamEvent(part)
          if (!event) continue

          const data = typeof event.data === 'string' ? {} : event.data

          if (event.type === 'error') {
            const errMsg = data.message ?? event.data ?? '未知错误'
            dispatch({
              type: 'UPDATE_MESSAGE',
              payload: {
                id: assistantId,
                updater: (m) => ({ ...m, content: `请求失败: ${errMsg}`, isStreaming: false }),
              },
            })
            dispatch({ type: 'SET_LOADING', payload: false })
            return
          }

          if (event.type === 'generation_id' && data.generation_id) {
            dispatch({
              type: 'SET_MESSAGE_GENERATION_ID',
              payload: { id: assistantId, generationId: String(data.generation_id) },
            })
          }

          if (event.type === 'done') {
            dispatch({
              type: 'UPDATE_MESSAGE',
              payload: {
                id: assistantId,
                updater: (m) => ({ ...m, isStreaming: false, steps: markStepsDone(m.steps ?? []) }),
              },
            })
            // 兜底：流式结束时若判定为反问且未收到 clarify_options 事件，
            // 前端自己拉设备清单注入 clarifyOptions，让"快捷选设备"卡片一定出现
            if (
              !hasToolCall &&
              !hasSkillTrigger &&
              !hasClarifyOptionsEvent &&
              accumulatedContent &&
              CLARIFY_REGEX.test(accumulatedContent)
            ) {
              void fetchEquipmentIds().then((ids) => {
                if (ids.length > 0) {
                  dispatch({
                    type: 'UPDATE_MESSAGE',
                    payload: {
                      id: assistantId,
                      updater: (m) =>
                        m.clarifyOptions && m.clarifyOptions.length > 0
                          ? m
                          : { ...m, clarifyOptions: ids },
                    },
                  })
                }
              })
            }
          }

          if (event.type === 'clarify_options' && Array.isArray(data.options)) {
            hasClarifyOptionsEvent = true
            dispatch({
              type: 'UPDATE_MESSAGE',
              payload: {
                id: assistantId,
                updater: (m) => ({ ...m, clarifyOptions: data.options as string[] }),
              },
            })
          }

          if (event.type === 'message' && data.type === 'text' && data.content) {
            accumulatedContent += data.content
            if (!hasSkillTrigger && extractSkillTrigger(accumulatedContent).name) {
              hasSkillTrigger = true
            }
            dispatch({
              type: 'UPDATE_MESSAGE',
              payload: {
                id: assistantId,
                updater: (m) => {
                  const steps = markThinkingDone(m.steps ?? [])
                  const nextContent = m.content + data.content

                  // 首次检测到 ⚡ SKILL: <name> 标记时，抽出为 skillTrigger 状态
                  if (!m.skillTrigger) {
                    const { name, cleaned } = extractSkillTrigger(nextContent)
                    if (name) {
                      const label = SKILL_LABELS[name] ?? { display: name, description: '' }
                      return {
                        ...m,
                        content: cleaned,
                        skillTrigger: { name, ...label },
                        steps,
                      }
                    }
                  }

                  return { ...m, content: nextContent, steps }
                },
              },
            })
          }

          if (event.type === 'tool_call') {
            hasToolCall = true
            const stepType = classifyToolCall(data.name, data.kind)
            const step: ToolCallStep = {
              type: stepType,
              id: generateId('step'),
              callId: data.id,
              kind: data.kind,
              timestamp: new Date(),
              status: 'running',
              title: `${STEP_LABELS[stepType]}: ${data.name ?? 'unknown'}`,
              request: {
                name: data.name,
                arguments: data.args ?? {},
              },
            }
            dispatch({
              type: 'UPDATE_MESSAGE',
              payload: {
                id: assistantId,
                updater: (m) => ({ ...m, steps: [...(m.steps ?? []), step] }),
              },
            })
          }

          if (event.type === 'tool_result') {
            dispatch({
              type: 'UPDATE_MESSAGE',
              payload: {
                id: assistantId,
                updater: (m) => {
                  const steps = [...(m.steps ?? [])]
                  const callIdx = data.id
                    ? steps.findIndex((s) => s.callId === data.id && s.status === 'running')
                    : -1
                  const targetIdx = callIdx >= 0 ? callIdx : findLastRunningStepIndex(steps)
                  if (targetIdx >= 0) {
                    const resultPayload = data.result ?? event.data ?? ''
                    steps[targetIdx] = {
                      ...steps[targetIdx],
                      status: 'done',
                      response: resultPayload,
                    }
                    const resultStep: ToolCallStep = {
                      type: 'tool_result',
                      id: generateId('step-result'),
                      timestamp: new Date(),
                      status: 'done',
                      title: `工具返回: ${data.name ?? steps[targetIdx].title}`,
                      response: resultPayload,
                    }
                    steps.push(resultStep)
                  }
                  return { ...m, steps }
                },
              },
            })
          }

          if (event.type === 'thinking' && data.content) {
            const thinkingContent = data.content
            dispatch({
              type: 'UPDATE_MESSAGE',
              payload: {
                id: assistantId,
                updater: (m) => {
                  const steps = [...(m.steps ?? [])]
                  const lastThinkingIdx = steps.findIndex((s) => s.type === 'thinking' && s.status === 'running')
                  if (lastThinkingIdx >= 0) {
                    steps[lastThinkingIdx] = {
                      ...steps[lastThinkingIdx],
                      response: (steps[lastThinkingIdx].response ?? '') + thinkingContent,
                    }
                  } else {
                    steps.push({
                      type: 'thinking',
                      id: generateId('step-think'),
                      timestamp: new Date(),
                      status: 'running',
                      title: '助手思考中...',
                      response: thinkingContent,
                    })
                  }
                  return { ...m, steps }
                },
              },
            })
          }
        }
      }
    } catch (err) {
      // 如果是因为 abort 导致的取消，不显示错误信息
      if (err instanceof DOMException && err.name === 'AbortError') {
        dispatch({
          type: 'UPDATE_MESSAGE',
          payload: {
            id: assistantId,
            updater: (m) => ({ ...m, isStreaming: false }),
          },
        })
      } else {
        dispatch({
          type: 'UPDATE_MESSAGE',
          payload: {
            id: assistantId,
            updater: (m) => ({
              ...m,
              content: `请求失败: ${err instanceof Error ? err.message : String(err)}`,
              isStreaming: false,
            }),
          },
        })
      }
    } finally {
      // 仅当 ref 仍指向本次请求的 controller 时才清空，
      // 避免旧请求在页面切换后覆盖新请求的 controller / loading 状态。
      if (abortControllerRef.current === controller) {
        abortControllerRef.current = null
        dispatch({ type: 'SET_LOADING', payload: false })
        inputRef.current?.focus()
      }
    }
  }

  const handleSend = () => {
    void sendText(input.trim())
  }

  const handleClarifySelect = (equipmentId: string) => {
    void sendText(`${equipmentId} 的情况怎么样？`)
  }

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSend()
    }
  }

  return (
    <div className="flex h-full flex-col max-w-5xl mx-auto">
      {/* Header */}
      <div className="page-header flex items-end justify-between px-6 pt-6">
        <div>
          <div className="flex items-center gap-2 mb-1">
            <Sparkles className="w-4 h-4 text-brand-900" />
            <span className="label-terminal">Assistant</span>
          </div>
          <h2 className="page-title">智能诊断助手</h2>
          <p className="page-subtitle">自然语言设备诊断与制造知识问答 · 实时显示 MCP / 知识图谱交互</p>
        </div>
        <button
          onClick={() => {
            clear()
            const newId = 'sess-' + Math.random().toString(36).slice(2, 10)
            localStorage.setItem('chat_session_id', newId)
            setSessionId(newId)
          }}
          className="btn-ghost flex items-center gap-2 rounded-md"
        >
          <Trash2 className="w-3.5 h-3.5" />
          清空对话
        </button>
      </div>

      {/* Messages */}
      <div data-testid="diagnosis-result" ref={scrollRef} className="flex-1 overflow-y-auto scrollbar-thin px-6 space-y-5 pb-4">
        {messages.map((msg) => (
          <div key={msg.id} className="flex gap-3">
            <div
              className={`w-8 h-8 flex items-center justify-center flex-shrink-0 border rounded-md ${
                msg.role === 'user'
                  ? 'border-brand-900 bg-brand-900 text-white'
                  : 'border-border bg-surface-raised text-text-muted'
              }`}
            >
              {msg.role === 'user' ? <User className="w-4 h-4" /> : <Bot className="w-4 h-4" />}
            </div>
            <div className="flex-1 min-w-0 space-y-2">
              <div className="flex items-center gap-2">
                <span className="text-[10px] font-mono uppercase tracking-wider text-text-muted">
                  {msg.role === 'user' ? '操作员' : 'MfgBrain'}
                </span>
                <span className="text-[10px] font-mono text-text-dim">
                  {msg.timestamp.toLocaleTimeString('zh-CN')}
                </span>
                {msg.skillTrigger && (
                  <span
                    title={msg.skillTrigger.description}
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-amber-50 border border-amber-200 text-[10px] font-mono text-amber-700"
                  >
                    <Sparkles className="w-3 h-3" />
                    {msg.skillTrigger.display}
                  </span>
                )}
              </div>

              {msg.role === 'user' ? (
                <div className="text-sm leading-relaxed whitespace-pre-wrap text-text font-medium">
                  {msg.content}
                </div>
              ) : (
                <div className="text-sm leading-relaxed text-text">
                  {msg.isStreaming && !msg.content && (
                    <span className="inline-flex items-center gap-1.5 text-xs text-text-muted">
                      <Loader2 className="w-3 h-3 animate-spin" />
                      处理中...
                    </span>
                  )}
                  {msg.content && <MarkdownContent content={msg.content} />}
                  {msg.isStreaming && msg.content && (
                    <span className="inline-block w-1.5 h-4 ml-1 bg-brand-900 animate-pulse align-middle" />
                  )}

                  {msg.role === 'assistant' && msg.clarifyOptions && msg.clarifyOptions.length > 0 && (
                    <div className="mt-3 flex flex-wrap gap-2">
                      {msg.clarifyOptions.map((opt) => (
                        <button
                          key={opt}
                          onClick={() => handleClarifySelect(opt)}
                          className="px-3 py-1.5 border border-brand-600 bg-brand-50 text-brand-900 text-xs font-mono rounded-md hover:bg-brand-100 active:scale-[0.98] transition-colors"
                        >
                          {opt}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {msg.steps && msg.steps.length > 0 && <StepList steps={msg.steps} />}

              {msg.role === 'assistant' && !msg.isStreaming && msg.steps && msg.steps.length > 0 && (
                <PatternFeedback steps={msg.steps} messageId={msg.id} />
              )}

              {msg.role === 'assistant' && !msg.isStreaming && (
                <FeedbackButtons generationId={msg.generationId} sessionId={sessionId} />
              )}
            </div>
          </div>
        ))}
      </div>

      {/* Suggestions */}
      {messages.length <= 1 && (
        <div className="px-6 mb-4">
          <p className="text-[10px] font-mono uppercase tracking-widest text-text-muted mb-2">推荐指令</p>
          <div className="flex flex-wrap gap-2">
            {suggestions.map((s) => (
              <button
                key={s}
                onClick={() => {
                  dispatch({ type: 'SET_INPUT', payload: s })
                  inputRef.current?.focus()
                }}
                className="px-3 py-1.5 border border-border bg-surface hover:bg-surface-raised text-xs text-text-muted rounded-md transition-colors"
              >
                {s}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Input */}
      <div className="p-4 border-t border-border bg-surface">
        <div className="max-w-3xl mx-auto flex gap-3">
          <div className="flex items-center px-3 py-3 border border-border bg-bg text-text-muted rounded-md">
            <Terminal className="w-4 h-4" />
          </div>
          <textarea
            data-testid="chat-input"
            ref={inputRef}
            value={input}
            onChange={(e) => dispatch({ type: 'SET_INPUT', payload: e.target.value })}
            onKeyDown={handleKeyDown}
            placeholder="输入诊断指令或设备问题..."
            rows={1}
            className="flex-1 resize-none border border-border bg-bg px-4 py-3 text-sm text-text placeholder:text-text-dim focus:outline-none focus:border-brand-600 focus:ring-1 focus:ring-brand-600/10 rounded-md"
            style={{ minHeight: '48px', maxHeight: '120px' }}
          />
          <button
            data-testid="send-btn"
            onClick={handleSend}
            disabled={isLoading || !input.trim()}
            className="w-12 h-12 border border-brand-900 bg-brand-900 text-white flex items-center justify-center hover:bg-brand-800 active:scale-[0.98] transition-colors flex-shrink-0 rounded-md disabled:opacity-40 disabled:cursor-not-allowed"
          >
            {isLoading ? <Loader2 className="w-5 h-5 animate-spin" /> : <Send className="w-5 h-5" />}
          </button>
        </div>
        <p className="text-center text-[10px] font-mono text-text-dim mt-2">
          Enter 发送 · Shift + Enter 换行
        </p>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// 反馈按钮组件
// ---------------------------------------------------------------------------

function FeedbackButtons({ generationId, sessionId }: { generationId?: string; sessionId?: string }) {
  const [submitted, setSubmitted] = useState(false)

  if (!generationId || !sessionId) return null

  const submit = async (score: number) => {
    const token = localStorage.getItem('access_token') || ''
    const userId = localStorage.getItem('user_id') || ''
    try {
      await fetch(`/api/hermes/v1/chat/completions/${sessionId}/feedback`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
          ...(userId ? { 'X-User-Id': userId } : {}),
        },
        body: JSON.stringify({ generation_id: generationId, score }),
      })
      setSubmitted(true)
    } catch (err) {
      console.error('feedback failed', err)
    }
  }

  if (submitted) {
    return <span className="text-[10px] text-text-muted">已反馈</span>
  }

  return (
    <span className="flex items-center gap-1">
      <button
        onClick={() => submit(1)}
        className="p-1 text-text-muted hover:text-emerald-600 transition-colors"
        aria-label="赞"
      >
        <ThumbsUp className="w-3.5 h-3.5" />
      </button>
      <button
        onClick={() => submit(-1)}
        className="p-1 text-text-muted hover:text-red-600 transition-colors"
        aria-label="踩"
      >
        <ThumbsDown className="w-3.5 h-3.5" />
      </button>
    </span>
  )
}

// ---------------------------------------------------------------------------
// 步骤列表组件
// ---------------------------------------------------------------------------

function StepList({ steps }: { steps: ToolCallStep[] }) {
  if (steps.length === 0) return null
  return (
    <div className="pt-1 space-y-2">
      <div className="flex items-center gap-2 text-[10px] font-mono uppercase tracking-wider text-text-muted">
        <Terminal className="w-3 h-3" />
        <span>系统交互日志</span>
        <span className="px-1.5 py-0.5 rounded bg-surface-raised border border-border">{steps.length}</span>
      </div>
      {steps.map((step) => (
        <StepItem key={step.id} step={step} />
      ))}
    </div>
  )
}

function StepItem({ step }: { step: ToolCallStep }) {
  const [expanded, setExpanded] = useState(() => step.status === 'running')
  const Icon = STEP_ICONS[step.type]
  const colors = STEP_COLORS[step.type]

  return (
    <div className={`relative border rounded-md overflow-hidden pl-3 ${colors.border} ${colors.bg}`}>
      {/* 左侧彩色标记条，用于视觉区分交互类型 */}
      <div className={`absolute left-0 top-0 bottom-0 w-1 ${colors.icon.replace('text-', 'bg-')}`} />
      {step.status === 'running' && (
        <div className={`absolute left-0 top-0 bottom-0 w-1 animate-pulse ${colors.icon.replace('text-', 'bg-')}`} />
      )}

      <button
        onClick={() => setExpanded((v) => !v)}
        className="w-full flex items-center gap-2 px-3 py-2 text-left"
      >
        {expanded ? <ChevronDown className="w-3 h-3 text-text-muted" /> : <ChevronRight className="w-3 h-3 text-text-muted" />}
        <Icon className={`w-3.5 h-3.5 ${colors.icon}`} />
        <span className={`text-xs font-mono font-medium ${colors.text}`}>{step.title}</span>
        <span className={`ml-2 px-1.5 py-0.5 rounded text-[10px] font-mono border ${colors.border} ${colors.text} bg-white/60`}>
          {STEP_LABELS[step.type]}
        </span>
        {step.status === 'running' && <Loader2 className="w-3 h-3 animate-spin ml-auto text-text-muted" />}
        {step.status === 'done' && <span className="ml-auto text-[10px] font-mono text-emerald-600">完成</span>}
        {step.status === 'error' && <span className="ml-auto text-[10px] font-mono text-red-600">失败</span>}
      </button>

      {expanded && (
        <div className="px-3 pb-3 space-y-3">
          {step.request !== undefined && (
            <div className="space-y-1">
              <div className="flex items-center gap-2">
                <div className={`w-1.5 h-1.5 rounded-full ${colors.icon.replace('text-', 'bg-')}`} />
                <p className="text-[10px] font-mono uppercase tracking-wider text-text-muted">请求参数</p>
              </div>
              <pre className="bg-white/80 border border-border rounded p-2.5 text-[10px] font-mono text-text overflow-x-auto">
                {formatJson(step.request)}
              </pre>
            </div>
          )}

          {step.response !== undefined && (
            <div className="space-y-1">
              <div className="flex items-center gap-2">
                <div className={`w-1.5 h-1.5 rounded-full ${colors.icon.replace('text-', 'bg-')}`} />
                <p className="text-[10px] font-mono uppercase tracking-wider text-text-muted">响应数据</p>
              </div>
              <pre className="bg-white/80 border border-border rounded p-2.5 text-[10px] font-mono text-text overflow-x-auto">
                {typeof step.response === 'string' ? step.response : formatJson(step.response)}
              </pre>
            </div>
          )}

          {step.error && (
            <div className="space-y-1">
              <p className="text-[10px] font-mono uppercase tracking-wider text-red-600">错误信息</p>
              <pre className="bg-red-50 border border-red-100 rounded p-2.5 text-[10px] font-mono text-red-700 overflow-x-auto">
                {step.error}
              </pre>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
// 辅助函数
// ---------------------------------------------------------------------------

function findLastRunningStepIndex(steps: ToolCallStep[]): number {
  for (let i = steps.length - 1; i >= 0; i--) {
    if (steps[i].status === 'running' && (steps[i].type === 'mcp_call' || steps[i].type === 'kg_query')) {
      return i
    }
  }
  return -1
}

function markStepsDone(steps: ToolCallStep[]): ToolCallStep[] {
  return steps.map((s) => (s.status === 'running' ? { ...s, status: 'done' as const } : s))
}

function markThinkingDone(steps: ToolCallStep[]): ToolCallStep[] {
  return steps.map((s) => (s.type === 'thinking' && s.status === 'running' ? { ...s, status: 'done' as const } : s))
}
