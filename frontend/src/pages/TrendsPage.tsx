import { useState, useEffect, useRef, useMemo, useCallback } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import {
  TrendingUp, AlertTriangle, Activity, RefreshCw, Pause,
  Network, ArrowRight, Clock, AlertCircle, Wifi, WifiOff, ChevronDown, ChevronUp
} from 'lucide-react'
import * as echarts from 'echarts'
import StatCard from '../components/StatCard'
import StatusBadge from '../components/StatusBadge'
import TooltipHint from '../components/TooltipHint'
import { useAlarms } from '../hooks/useAlarms'

const API_BASE = '/api/mes/api/v1'

interface Equipment {
  equipment_id: string
  name: string
  line_code: string
  status: string
  health_score: number
  sensor_types?: string[]
}

interface SensorSeries {
  equipment_id: string
  sensor_type: string
  label: string
  unit: string
  color: string
  timestamps: string[]
  values: number[]
  avg: number
  max: number
  min: number
  warning_high: number
  warning_low: number
}

interface BaselineSeries {
  sensor_type: string
  label: string
  unit: string
  timestamps: string[]
  values: number[]
  avg: number
  upper_band: number[]
  lower_band: number[]
}

interface AnomalyEvent {
  time: string
  equipment_id: string
  sensor_type: string
  value: number
  threshold: number
  type: string
  description: string
}

interface CompareData {
  time_range: { start: string; end: string }
  series: SensorSeries[]
  baseline: BaselineSeries | null
  anomalies: AnomalyEvent[]
  correlation_matrix: number[][]
}

// 设备运营指标（来自 /equipments/overview，当前快照值）
interface KpiItem {
  equipment_id: string
  name: string
  line_code: string
  status: string
  health_score: number
  oee: number
  oee_availability: number
  oee_performance: number
  oee_quality: number
  mtbf_hours: number
  alarms_24h: number
  active_workorders: number
  defect_rate: number
  completion_rate: number
  top_alarm: string
}

type Tone = 'ok' | 'warn' | 'bad' | 'neutral'

function toneClass(tone: Tone): string {
  switch (tone) {
    case 'ok': return 'text-success'
    case 'warn': return 'text-warning'
    case 'bad': return 'text-danger'
    default: return 'text-text'
  }
}

function oeeTone(v: number): Tone { return v >= 75 ? 'ok' : v >= 50 ? 'warn' : 'bad' }
function healthTone(v: number): Tone { return v >= 80 ? 'ok' : v >= 50 ? 'warn' : 'bad' }
function alarmTone(v: number): Tone { return v === 0 ? 'ok' : v >= 5 ? 'bad' : 'warn' }
function defectTone(v: number): Tone { return v === 0 ? 'ok' : v > 8 ? 'bad' : v > 5 ? 'warn' : 'neutral' }
function completionTone(v: number): Tone { return v >= 90 ? 'ok' : v >= 60 ? 'warn' : 'bad' }

function KpiCard({ label, value, tone, hint }: {
  label: React.ReactNode
  value: React.ReactNode
  tone?: Tone
  hint?: React.ReactNode
}) {
  return (
    <div className="panel rounded-lg p-3 flex flex-col justify-between min-h-[92px]">
      <div className="text-[10px] font-mono uppercase tracking-widest text-text-muted mb-1">{label}</div>
      <div className={`text-2xl font-semibold tracking-tight ${tone ? toneClass(tone) : 'text-text'}`}>{value}</div>
      {hint && <div className="text-[10px] font-mono text-text-muted mt-1 truncate">{hint}</div>}
    </div>
  )
}

const ALL_SENSORS = [
  { sensor_type: 'temperature', label: '温度', unit: '°C', color: '#dc2626' },
  { sensor_type: 'vibration', label: '振动', unit: 'mm/s', color: '#f59e0b' },
  { sensor_type: 'current', label: '电流', unit: 'A', color: '#10b981' },
  { sensor_type: 'pressure', label: '压力', unit: 'MPa', color: '#3b82f6' },
  { sensor_type: 'flow_rate', label: '流量', unit: 'L/min', color: '#8b5cf6' },
  { sensor_type: 'spindle_load', label: '主轴负载', unit: '%', color: '#ec4899' },
  { sensor_type: 'clamping_force', label: '合模力', unit: 'kN', color: '#ea580c' },
]

const TIME_RANGES = [
  { label: '12H', hours: 12 },
  { label: '24H', hours: 24 },
]

export default function TrendsPage() {
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const [equipments, setEquipments] = useState<Equipment[]>([])
  const [selectedEquipment, setSelectedEquipment] = useState<string>('')
  const [selectedSensors, setSelectedSensors] = useState<string[]>(['temperature', 'vibration'])
  const [compareData, setCompareData] = useState<CompareData | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [showBaseline] = useState(true)
  const [autoRefresh, setAutoRefresh] = useState(true)
  const [rangeIdx, setRangeIdx] = useState(1)
  const [kpiMap, setKpiMap] = useState<Record<string, KpiItem>>({})
  const [oeeExpanded, setOeeExpanded] = useState(false)
  const { alarms: realtimeAlarms, connected: wsConnected } = useAlarms()

  const chartRef = useRef<HTMLDivElement>(null)
  const chartInstance = useRef<echarts.ECharts | null>(null)
  const refreshTimerRef = useRef<number | null>(null)

  const urlEquipmentId = searchParams.get('equipment_id')

  const currentEquipment = equipments.find((e) => e.equipment_id === selectedEquipment)
  const selectedKpi = kpiMap[selectedEquipment]
  const liveAlarmCount = useMemo(
    () => realtimeAlarms.filter((a) => a.equipment_id === selectedEquipment).length,
    [realtimeAlarms, selectedEquipment]
  )
  const availableSensorTypes = useMemo(() => {
    const types = currentEquipment?.sensor_types
    if (types && types.length > 0) return new Set(types)
    return new Set(ALL_SENSORS.map((s) => s.sensor_type))
  }, [currentEquipment])

  useEffect(() => {
    fetch(`${API_BASE}/equipments`)
      .then((res) => res.json())
      .then((data: Equipment[] | { items?: Equipment[] }) => {
        const items = Array.isArray(data) ? data : (data.items ?? [])
        setEquipments(items)
        const target = urlEquipmentId || items[0]?.equipment_id
        if (target) setSelectedEquipment(target)
      })
      .catch((err) => setError(err.message))
  }, [urlEquipmentId])

  useEffect(() => {
    if (!currentEquipment?.sensor_types) return
    const valid = new Set(currentEquipment.sensor_types)
    setSelectedSensors((prev) => {
      const next = prev.filter((s) => valid.has(s))
      if (next.length === 0 && valid.size > 0) {
        const first = ALL_SENSORS.find((s) => valid.has(s.sensor_type))?.sensor_type
        if (first) next.push(first)
      }
      return next
    })
  }, [selectedEquipment, equipments])

  const fetchCompareData = useCallback(() => {
    if (!selectedEquipment || selectedSensors.length === 0) return
    const hours = TIME_RANGES[rangeIdx].hours
    const sensors = selectedSensors.join(',')
    fetch(`${API_BASE}/sensors/compare?equipment_id=${selectedEquipment}&sensor_types=${sensors}&hours=${hours}&include_baseline=${showBaseline}`)
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        return res.json()
      })
      .then((data: CompareData) => {
        setError(null)
        setCompareData(data)
      })
      .catch((err) => setError(err.message))
  }, [selectedEquipment, selectedSensors, rangeIdx, showBaseline])

  // 拉取设备运营指标快照（OEE / 健康分 / MTBF / 24h 报警 / 活跃工单），按设备 id 建索引
  const fetchKpi = useCallback(() => {
    fetch(`${API_BASE}/equipments/overview`)
      .then((res) => res.json())
      .then((data: { items?: KpiItem[] }) => {
        const map: Record<string, KpiItem> = {}
        for (const it of data.items ?? []) map[it.equipment_id] = it
        setKpiMap(map)
      })
      .catch(() => {})
  }, [])

  useEffect(() => {
    if (refreshTimerRef.current) {
      window.clearTimeout(refreshTimerRef.current)
    }
    refreshTimerRef.current = window.setTimeout(() => {
      fetchCompareData()
      fetchKpi()
    }, 300)
    return () => {
      if (refreshTimerRef.current) {
        window.clearTimeout(refreshTimerRef.current)
      }
    }
  }, [fetchCompareData, fetchKpi])

  useEffect(() => {
    if (!autoRefresh) return
    // 加快轮询：15s 拉取传感器曲线 + 运营指标快照，兼顾实时性与后端压力
    const id = setInterval(() => {
      fetchCompareData()
      fetchKpi()
    }, 15000)
    return () => clearInterval(id)
  }, [autoRefresh, fetchCompareData, fetchKpi])

  useEffect(() => {
    if (!chartRef.current || !compareData || compareData.series.length === 0) return

    if (!chartInstance.current) {
      chartInstance.current = echarts.init(chartRef.current, undefined, { renderer: 'canvas' })
    }

    // Build yAxis: one per sensor (multi-axis 解决不同量纲传感器被压扁问题)
    const yAxes: any[] = []
    const sensorYAxisIndex: Record<string, number> = {}
    const series: echarts.SeriesOption[] = []
    const legend: string[] = []

    compareData.series.forEach((s, i) => {
      sensorYAxisIndex[s.sensor_type] = i
      yAxes.push({
        type: 'value',
        name: `${s.label} (${s.unit})`,
        position: i === 0 ? 'left' : 'right',
        offset: i === 0 ? 0 : (i - 1) * 64,
        min: 0,
        max: Math.max(s.max * 1.1, 1),
        axisLine: { show: true, lineStyle: { color: s.color } },
        splitLine: i === 0 ? { lineStyle: { color: '#1e1e1e' } } : { show: false },
        axisLabel: { color: s.color, fontFamily: 'monospace', fontSize: 10 },
        nameTextStyle: { color: s.color, fontFamily: 'monospace', fontSize: 10, padding: [0, 0, 6, 0] },
      })
      legend.push(s.label)
    })

    // Baseline 共用第一路传感器的 Y 轴（基线本来就是按第一路量纲算的）
    if (showBaseline && compareData.baseline && compareData.series.length > 0) {
      const bl = compareData.baseline
      series.push({
        name: '上基线',
        type: 'line',
        yAxisIndex: 0,
        data: bl.timestamps.map((ts, i) => [new Date(ts).getTime(), bl.upper_band[i]]),
        lineStyle: { color: '#10b981', width: 1.5, type: 'dashed' },
        symbol: 'none',
      })
      series.push({
        name: '下基线',
        type: 'line',
        yAxisIndex: 0,
        data: bl.timestamps.map((ts, i) => [new Date(ts).getTime(), bl.lower_band[i]]),
        lineStyle: { color: '#10b981', width: 1.5, type: 'dashed' },
        symbol: 'none',
      })
      legend.push('上基线', '下基线')
    }

    for (const s of compareData.series) {
      series.push({
        name: s.label,
        type: 'line',
        yAxisIndex: sensorYAxisIndex[s.sensor_type],
        data: s.timestamps.map((ts, i) => [new Date(ts).getTime(), s.values[i]]),
        smooth: true,
        symbol: 'none',
        sampling: 'lttb',
        lineStyle: { color: s.color, width: 2 },
        itemStyle: { color: s.color },
      })
    }

    const option: echarts.EChartsOption = {
      backgroundColor: 'transparent',
      grid: {
        left: 60,
        right: 30 + Math.max(0, compareData.series.length - 1) * 64,
        top: 50,
        bottom: 60,
        containLabel: false,
      },
      legend: {
        data: legend,
        top: 6,
        left: 'center',
        textStyle: { color: '#999', fontFamily: 'monospace', fontSize: 11 },
        icon: 'line',
        itemWidth: 18,
        itemHeight: 8,
        itemGap: 12,
      },
      tooltip: {
        trigger: 'axis',
        backgroundColor: 'rgba(0,0,0,0.9)',
        borderColor: '#333',
        textStyle: { color: '#eee', fontFamily: 'monospace', fontSize: 11 },
        axisPointer: {
          type: 'cross',
          label: { backgroundColor: '#555', color: '#fff' },
        },
      },
      dataZoom: [
        { type: 'inside' },
        { type: 'slider', bottom: 10, height: 16, borderColor: '#333', fillerColor: 'rgba(59,130,246,0.2)', handleStyle: { color: '#3b82f6' } },
      ],
      xAxis: {
        type: 'time',
        axisLine: { lineStyle: { color: '#333' } },
        axisTick: { lineStyle: { color: '#333' } },
        axisLabel: { color: '#888', fontFamily: 'monospace', fontSize: 10 },
        splitLine: { show: false },
      },
      yAxis: yAxes,
      series,
    }

    chartInstance.current.setOption(option, true)

    const handleResize = () => chartInstance.current?.resize()
    window.addEventListener('resize', handleResize)
    return () => {
      window.removeEventListener('resize', handleResize)
    }
  }, [compareData, showBaseline])

  const toggleSensor = (st: string) => {
    setSelectedSensors((prev) =>
      prev.includes(st)
        ? prev.filter((s) => s !== st)
        : prev.length < 6 ? [...prev, st] : prev
    )
  }

  return (
    <div className="p-6 max-w-7xl mx-auto">
      {/* Header */}
      <div className="page-header flex items-end justify-between mb-6">
        <div>
          <div className="flex items-center gap-2 mb-1">
            <TrendingUp className="w-4 h-4 text-brand-900" />
            <span className="label-terminal">Trends</span>
          </div>
          <h2 className="page-title">趋势分析</h2>
          <p className="page-subtitle">查看设备传感器历史曲线和异常点</p>
        </div>
        <div className="flex items-center gap-2">
          <span
            className={`inline-flex items-center gap-1.5 px-2 py-1.5 text-[10px] font-mono rounded border ${
              wsConnected ? 'border-success/30 bg-success-surface text-success' : 'border-border text-text-muted'
            }`}
            title={wsConnected ? '实时报警通道已连接' : '实时报警通道未连接'}
          >
            {wsConnected ? <Wifi className="w-3.5 h-3.5" /> : <WifiOff className="w-3.5 h-3.5" />}
            {wsConnected ? '实时通道' : '离线'}
          </span>
          {liveAlarmCount > 0 && (
            <span className="inline-flex items-center gap-1.5 px-2 py-1.5 text-[10px] font-mono rounded border border-danger/30 bg-danger-surface text-danger animate-pulse">
              <span className="w-2 h-2 rounded-full bg-danger" />
              实时报警 {liveAlarmCount}
            </span>
          )}
          <button
            onClick={() => setAutoRefresh(!autoRefresh)}
            className={`px-3 py-1.5 text-xs font-mono rounded border flex items-center gap-1.5 transition-colors ${
              autoRefresh
                ? 'border-brand-900/30 bg-brand-900/10 text-brand-900'
                : 'border-border text-text-muted hover:text-text'
            }`}
          >
            {autoRefresh ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Pause className="w-3.5 h-3.5" />}
            {autoRefresh ? '实时' : '暂停'}
          </button>
        </div>
      </div>

      {error && (
        <div className="mb-4 p-3 border border-danger/20 bg-danger-surface text-danger font-mono text-sm flex items-center gap-2 rounded-md">
          <AlertCircle className="w-4 h-4" />
          加载失败: {error}
        </div>
      )}

      {/* Controls */}
      <div className="panel rounded-lg p-3 mb-4">
        <div className="flex flex-wrap items-center gap-4">
          <div>
            <div className="text-[10px] font-mono uppercase tracking-widest text-text-muted mb-1">设备</div>
            <select
              value={selectedEquipment}
              onChange={(e) => setSelectedEquipment(e.target.value)}
              className="input-brutal text-xs min-w-[180px] px-3"
            >
              {equipments.map((e) => (
                <option key={e.equipment_id} value={e.equipment_id}>{e.name || e.equipment_id}</option>
              ))}
            </select>
          </div>

          <div>
            <div className="text-[10px] font-mono uppercase tracking-widest text-text-muted mb-1">时间范围</div>
            <div className="flex items-center gap-1 p-1 border border-border rounded-md bg-bg">
              {TIME_RANGES.map((r, i) => (
                <button
                  key={r.label}
                  onClick={() => setRangeIdx(i)}
                  className={`px-2 py-1 text-[10px] font-mono rounded transition-colors ${
                    rangeIdx === i ? 'bg-brand-900 text-bg' : 'text-text-muted hover:text-text'
                  }`}
                >
                  {r.label}
                </button>
              ))}
            </div>
          </div>

          <div className="flex-1 min-w-[260px]">
            <div className="text-[10px] font-mono uppercase tracking-widest text-text-muted mb-1">传感器选择</div>
            <div className="flex flex-wrap gap-1">
              {ALL_SENSORS.filter((s) => availableSensorTypes.has(s.sensor_type)).map((s) => {
                const active = selectedSensors.includes(s.sensor_type)
                return (
                  <button
                    key={s.sensor_type}
                    onClick={() => toggleSensor(s.sensor_type)}
                    className={`px-2 py-1 text-[10px] font-mono rounded border transition-colors ${
                      active
                        ? 'border-transparent text-white'
                        : 'border-border text-text-muted hover:text-text'
                    }`}
                    style={active ? { backgroundColor: s.color } : {}}
                  >
                    {s.label}
                  </button>
                )
              })}
            </div>
          </div>
        </div>
      </div>

      {/* KPI 指标带 */}
      {selectedKpi && (
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-3 mb-4">
          {/* 设备状态 */}
          <div className="panel rounded-lg p-3 flex flex-col justify-between min-h-[92px]">
            <div className="text-[10px] font-mono uppercase tracking-widest text-text-muted mb-1">设备状态</div>
            <div className="mt-2"><StatusBadge status={selectedKpi.status} /></div>
            <div className="text-[10px] font-mono text-text-muted mt-1 truncate" title={selectedKpi.top_alarm}>{selectedKpi.top_alarm}</div>
          </div>

          {/* OEE — 点击展开/收起 3 个子维度 */}
          <div
            className={`panel rounded-lg p-3 flex flex-col justify-start min-h-[92px] cursor-pointer hover:border-brand-900/30 transition-colors ${oeeExpanded ? 'border-brand-900/30' : ''}`}
            onClick={() => setOeeExpanded(!oeeExpanded)}
          >
            <div className="flex items-center justify-between mb-1">
              <span className="text-[10px] font-mono uppercase tracking-widest text-text-muted">OEE</span>
              {oeeExpanded ? <ChevronUp className="w-3.5 h-3.5 text-text-dim" /> : <ChevronDown className="w-3.5 h-3.5 text-text-dim" />}
            </div>
            <div className={`text-2xl font-semibold tracking-tight ${toneClass(oeeTone(selectedKpi.oee))}`}>
              {selectedKpi.oee.toFixed(1)}%
            </div>
            <div className="text-[10px] font-mono text-text-muted truncate">综合效率{selectedKpi.oee_availability > 0 ? '' : ' · 点击展开子维度'}</div>
            {oeeExpanded && (
              <div className="mt-2 pt-2 border-t border-border grid grid-cols-3 gap-1.5">
                <div className="flex flex-col items-center">
                  <span className="text-[9px] font-mono text-text-muted uppercase">可用率</span>
                  <span className={`text-xs font-semibold ${toneClass(oeeTone(selectedKpi.oee_availability))}`}>{selectedKpi.oee_availability.toFixed(1)}%</span>
                </div>
                <div className="flex flex-col items-center">
                  <span className="text-[9px] font-mono text-text-muted uppercase">效率</span>
                  <span className={`text-xs font-semibold ${toneClass(oeeTone(selectedKpi.oee_performance))}`}>{selectedKpi.oee_performance.toFixed(1)}%</span>
                </div>
                <div className="flex flex-col items-center">
                  <span className="text-[9px] font-mono text-text-muted uppercase">质量</span>
                  <span className={`text-xs font-semibold ${toneClass(oeeTone(selectedKpi.oee_quality))}`}>{selectedKpi.oee_quality.toFixed(1)}%</span>
                </div>
              </div>
            )}
          </div>

          {/* 健康分（hover 展示扣分规则） */}
          <KpiCard
            label={<span className="flex items-center">
              健康分
              <TooltipHint>近 24h 报警扣分：critical 扣 8 分/次，warning 扣 3 分/次，保底 30 分</TooltipHint>
            </span>}
            value={selectedKpi.health_score.toFixed(0)}
            tone={healthTone(selectedKpi.health_score)}
            hint="近24h报警估算"
          />

          {/* MTBF — 真实值：近 7 天报警间隔均值 */}
          <KpiCard label="MTBF" value={`${selectedKpi.mtbf_hours}h`} tone="neutral" hint="近7天报警间隔均值" />

          {/* 24h 报警 */}
          <KpiCard label="24h报警" value={selectedKpi.alarms_24h} tone={alarmTone(selectedKpi.alarms_24h)} hint="近24小时" />

          {/* 活跃工单 */}
          <KpiCard label="活跃工单" value={selectedKpi.active_workorders} tone="neutral" hint="进行中" />

          {/* 不良率（来自 quality_records 真实数据） */}
          <KpiCard label="不良率" value={`${selectedKpi.defect_rate.toFixed(1)}%`} tone={defectTone(selectedKpi.defect_rate)} hint="近24h质检" />

          {/* 工单完成率 */}
          <KpiCard label="完成率" value={`${selectedKpi.completion_rate.toFixed(1)}%`} tone={completionTone(selectedKpi.completion_rate)} hint="累计达成" />
        </div>
      )}

      {/* Chart + Sidebar */}
      <div className="flex flex-col lg:flex-row gap-4 mb-4">
        <div className="flex-1 panel rounded-lg overflow-hidden min-w-0">
          <div ref={chartRef} className="w-full h-[340px] lg:h-[400px]" />
        </div>

        {/* Anomaly Timeline */}
        <div className="w-full lg:w-72 panel rounded-lg p-3 overflow-hidden flex flex-col max-h-[360px] lg:max-h-[440px]">
          <div className="flex items-center gap-2 mb-3">
            <AlertTriangle className="w-4 h-4 text-danger" />
            <span className="text-xs font-mono uppercase tracking-widest text-danger font-bold">异常时间线</span>
            <span className="ml-auto text-[10px] font-mono text-text-muted">
              {compareData?.anomalies.length || 0} 条
            </span>
          </div>
          <div className="flex-1 overflow-y-auto space-y-2 min-h-0">
            {compareData?.anomalies.slice(0, 20).map((a, idx) => {
              const sensor = ALL_SENSORS.find((s) => s.sensor_type === a.sensor_type)
              return (
                <div key={idx} className="p-2 bg-bg rounded border border-border text-xs">
                  <div className="flex items-center gap-2 mb-1">
                    <div
                      className="w-2 h-2 rounded-full"
                      style={{ backgroundColor: sensor?.color || '#888' }}
                    />
                    <span className="font-mono text-text">{sensor?.label || a.sensor_type}</span>
                    <span className={`ml-auto font-mono text-[10px] ${
                      a.type === 'high' ? 'text-danger' : 'text-warning'
                    }`}>
                      {a.type === 'high' ? '超限' : '过低'}
                    </span>
                  </div>
                  <div className="font-mono text-[10px] text-text-muted">
                    {new Date(a.time).toLocaleTimeString('zh-CN')}
                  </div>
                  <div className="font-mono text-[10px] text-text-dim mt-0.5">
                    当前: <span className="text-text">{a.value.toFixed(2)}</span> / 阈值: {a.threshold.toFixed(2)}
                  </div>
                </div>
              )
            })}
            {compareData && compareData.anomalies.length === 0 && (
              <div className="text-center py-8 text-text-muted font-mono text-xs">暂无异常</div>
            )}
          </div>
        </div>
      </div>

      {/* Current Averages */}
      {compareData && (
        <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-3 mb-4">
          {compareData.series.map((s) => (
            <StatCard
              key={s.sensor_type}
              label={
                <span className="flex items-center gap-1.5">
                  <span className="w-2 h-2 rounded-full" style={{ backgroundColor: s.color }} />
                  {s.label}
                </span>
              }
              value={
                <span style={{ color: s.color }}>
                  {s.avg.toFixed(1)}
                  <span className="text-[10px] text-text-muted ml-1">{s.unit}</span>
                </span>
              }
              hint={
                <span className="text-[10px] font-mono text-text-muted">
                  最高 {s.max.toFixed(1)} · 最低 {s.min.toFixed(1)}
                </span>
              }
            />
          ))}
        </div>
      )}

      {/* Quick Navigation */}
      <div className="panel rounded-lg p-3">
        <div className="flex items-center gap-2 mb-3">
          <Activity className="w-4 h-4 text-brand-900" />
          <span className="text-xs font-mono uppercase tracking-widest text-brand-900 font-bold">快速联动</span>
        </div>
        <div className="flex flex-wrap gap-2">
          <button
            onClick={() => navigate(`/equipment?equipment_id=${selectedEquipment}`)}
            className="px-3 py-2 border border-border rounded text-xs font-mono hover:bg-surface-raised transition-colors flex items-center gap-1.5"
          >
            <TrendingUp className="w-3.5 h-3.5" />
            设备状态
            <ArrowRight className="w-3 h-3 text-text-dim" />
          </button>
          <button
            onClick={() => navigate(`/knowledge-graph?mode=diagnose&equipment_id=${selectedEquipment}`)}
            className="px-3 py-2 border border-border rounded text-xs font-mono hover:bg-surface-raised transition-colors flex items-center gap-1.5"
          >
            <Network className="w-3.5 h-3.5" />
            故障溯源
            <ArrowRight className="w-3 h-3 text-text-dim" />
          </button>
          <button
            onClick={() => navigate(`/workorders?equipment_id=${selectedEquipment}`)}
            className="px-3 py-2 border border-border rounded text-xs font-mono hover:bg-surface-raised transition-colors flex items-center gap-1.5"
          >
            <Clock className="w-3.5 h-3.5" />
            关联工单
            <ArrowRight className="w-3 h-3 text-text-dim" />
          </button>
        </div>
      </div>
    </div>
  )
}
