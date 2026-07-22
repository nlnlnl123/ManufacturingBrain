import { createContext, useContext, useReducer, useRef, type ReactNode } from 'react'

// ---------------------------------------------------------------------------
// 类型定义（从 ChatPage 中复用）
// ---------------------------------------------------------------------------

export interface ToolCallStep {
  type: 'mcp_call' | 'kg_query' | 'thinking' | 'tool_result'
  id: string
  callId?: string
  kind?: 'mcp_call' | 'kg_query'
  timestamp: Date
  status: 'running' | 'done' | 'error'
  title: string
  request?: Record<string, unknown>
  response?: unknown
  error?: string
}

export interface SkillTrigger {
  name: string
  display: string
  description: string
}

export interface Message {
  id: string
  role: 'user' | 'assistant'
  content: string
  timestamp: Date
  isStreaming?: boolean
  steps?: ToolCallStep[]
  generationId?: string
  clarifyOptions?: string[]
  skillTrigger?: SkillTrigger
}

interface ChatState {
  messages: Message[]
  input: string
  isLoading: boolean
}

type ChatAction =
  | { type: 'SET_MESSAGES'; payload: Message[] }
  | { type: 'ADD_MESSAGE'; payload: Message }
  | { type: 'UPDATE_MESSAGE'; payload: { id: string; updater: (msg: Message) => Message } }
  | { type: 'SET_MESSAGE_GENERATION_ID'; payload: { id: string; generationId: string } }
  | { type: 'SET_INPUT'; payload: string }
  | { type: 'SET_LOADING'; payload: boolean }
  | { type: 'CLEAR' }

const initialState: ChatState = {
  messages: [
    {
      id: 'welcome',
      role: 'assistant',
      content: '您好，我是 MfgBrain 制造智能助手。您可以询问设备状态、故障原因分析、维护建议或查询生产趋势。',
      timestamp: new Date(),
      steps: [],
    },
  ],
  input: '',
  isLoading: false,
}

function chatReducer(state: ChatState, action: ChatAction): ChatState {
  switch (action.type) {
    case 'SET_MESSAGES':
      return { ...state, messages: action.payload }
    case 'ADD_MESSAGE':
      return { ...state, messages: [...state.messages, action.payload] }
    case 'UPDATE_MESSAGE': {
      const { id, updater } = action.payload
      return {
        ...state,
        messages: state.messages.map((m) => (m.id === id ? updater(m) : m)),
      }
    }
    case 'SET_MESSAGE_GENERATION_ID': {
      const { id, generationId } = action.payload
      return {
        ...state,
        messages: state.messages.map((m) =>
          m.id === id ? { ...m, generationId } : m
        ),
      }
    }
    case 'SET_INPUT':
      return { ...state, input: action.payload }
    case 'SET_LOADING':
      return { ...state, isLoading: action.payload }
    case 'CLEAR':
      return {
        ...initialState,
        messages: [
          {
            id: 'welcome-clear',
            role: 'assistant',
            content: '对话已清空。请问有什么可以帮您？',
            timestamp: new Date(),
            steps: [],
          },
        ],
      }
    default:
      return state
  }
}

// ---------------------------------------------------------------------------
// Context
// ---------------------------------------------------------------------------

interface ChatContextType {
  state: ChatState
  dispatch: React.Dispatch<ChatAction>
  abortControllerRef: React.MutableRefObject<AbortController | null>
  clear: () => void
}

const ChatContext = createContext<ChatContextType | null>(null)

export function ChatProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(chatReducer, initialState)
  const abortControllerRef = useRef<AbortController | null>(null)

  const clear = () => {
    abortControllerRef.current?.abort()
    abortControllerRef.current = null
    dispatch({ type: 'CLEAR' })
  }

  return (
    <ChatContext.Provider value={{ state, dispatch, abortControllerRef, clear }}>
      {children}
    </ChatContext.Provider>
  )
}

export function useChatStore() {
  const ctx = useContext(ChatContext)
  if (!ctx) throw new Error('useChatStore must be used within ChatProvider')
  return ctx
}
