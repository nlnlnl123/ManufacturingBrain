import { useEffect, useState } from 'react'

const API_BASE = '/api/mes/api/v1'

export interface IncidentListItem {
  incident_id: string
  equipment_id: string
  equipment_name?: string
  title: string
  status: 'open' | 'in_progress' | 'resolved'
  started_at: string
  duration_minutes?: number
  alarm_count: number
  workorder_id?: string
}

export interface IncidentTimelineEvent {
  type: string
  timestamp: string
  title: string
  description: string
  data?: Record<string, unknown>
}

export interface IncidentTimeline {
  incident_id: string
  correlation_id?: string
  equipment_id: string
  title: string
  status: string
  events: IncidentTimelineEvent[]
}

export interface IncidentSummary {
  equipment_id: string
  open_incidents: number
  critical_incidents: number
  warning_incidents: number
  resolved_today: number
  latest_incident?: IncidentListItem
}

export function useIncidents(equipment_id?: string, status?: string, limit = 20) {
  const [items, setItems] = useState<IncidentListItem[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const params = new URLSearchParams()
    if (equipment_id) params.set('equipment_id', equipment_id)
    if (status) params.set('status', status)
    params.set('limit', String(limit))

    setLoading(true)
    fetch(`${API_BASE}/incidents?${params.toString()}`)
      .then((r) => r.json())
      .then((data) => {
        setItems(data.items || [])
        setTotal(data.total || 0)
      })
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false))
  }, [equipment_id, status, limit])

  return { items, total, loading, error }
}

export function useIncidentTimeline(incident_id: string | null) {
  const [timeline, setTimeline] = useState<IncidentTimeline | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!incident_id) return
    setLoading(true)
    fetch(`${API_BASE}/incidents/${incident_id}/timeline`)
      .then((r) => r.json())
      .then(setTimeline)
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false))
  }, [incident_id])

  return { timeline, loading, error }
}

export function useEquipmentIncidentSummary(equipment_id: string) {
  const [summary, setSummary] = useState<IncidentSummary | null>(null)
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    setLoading(true)
    fetch(`${API_BASE}/equipment/${equipment_id}/incidents/summary`)
      .then((r) => r.json())
      .then(setSummary)
      .finally(() => setLoading(false))
  }, [equipment_id])

  return { summary, loading }
}
