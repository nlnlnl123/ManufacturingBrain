import { useState, useEffect, useRef, useCallback } from 'react'

interface Alarm {
  equipment_id: string
  alarm_type: string
  alarm_level: string
  message: string
  timestamp: string
}

interface UseAlarmsReturn {
  alarms: Alarm[]
  connected: boolean
  clearAlarms: () => void
}

const MAX_RECONNECT_ATTEMPTS = 5
const BASE_RECONNECT_DELAY_MS = 2000

export function useAlarms(maxAlarms: number = 50): UseAlarmsReturn {
  const [alarms, setAlarms] = useState<Alarm[]>([])
  const [connected, setConnected] = useState(false)
  const wsRef = useRef<WebSocket | null>(null)
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const reconnectAttemptsRef = useRef(0)
  const isMountedRef = useRef(true)

  const connect = useCallback(() => {
    if (!isMountedRef.current) return
    if (reconnectAttemptsRef.current >= MAX_RECONNECT_ATTEMPTS) {
      // 达到最大重连次数后停止，避免无限消耗资源
      setConnected(false)
      return
    }

    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const wsUrl = `${protocol}//${window.location.host}/ws/alarms`

    try {
      const ws = new WebSocket(wsUrl)
      wsRef.current = ws

      ws.onopen = () => {
        if (!isMountedRef.current) {
          ws.close()
          return
        }
        reconnectAttemptsRef.current = 0
        setConnected(true)
      }

      ws.onmessage = (event) => {
        if (!isMountedRef.current) return
        try {
          const alarm: Alarm = JSON.parse(event.data)
          setAlarms((prev) => [alarm, ...prev].slice(0, maxAlarms))
        } catch {
          // ignore parse errors
        }
      }

      ws.onclose = (event) => {
        if (!isMountedRef.current) return
        setConnected(false)
        // 非主动关闭（code !== 1000/1005）且未超限则重连
        if (!event.wasClean && reconnectAttemptsRef.current < MAX_RECONNECT_ATTEMPTS) {
          reconnectAttemptsRef.current += 1
          const delay = BASE_RECONNECT_DELAY_MS * reconnectAttemptsRef.current
          reconnectTimerRef.current = setTimeout(connect, delay)
        }
      }

      ws.onerror = () => {
        // 让 onclose 统一处理重连逻辑
        ws.close()
      }
    } catch {
      // WebSocket 构造失败（如 URL 非法）时优雅降级
      setConnected(false)
    }
  }, [maxAlarms])

  useEffect(() => {
    isMountedRef.current = true
    connect()
    return () => {
      isMountedRef.current = false
      wsRef.current?.close()
      if (reconnectTimerRef.current) {
        clearTimeout(reconnectTimerRef.current)
      }
    }
  }, [connect])

  const clearAlarms = useCallback(() => {
    setAlarms([])
  }, [])

  return { alarms, connected, clearAlarms }
}
