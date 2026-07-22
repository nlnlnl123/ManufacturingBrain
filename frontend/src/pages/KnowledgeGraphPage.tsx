import { useState, useEffect, useRef, useMemo } from 'react'
import {
  GitBranch,
  Loader2,
  AlertTriangle,
  Activity,
  TrendingUp,
  ListTodo,
  Zap,
  Target,
  ArrowRight,
  Package,
  AlertCircle,
  CheckCircle2,
} from 'lucide-react'
import * as echarts from 'echarts'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useIncidents } from '../hooks/useIncidents'
import { SingleSelect, MultiSelect } from '../components/Select'

interface GraphNode {
  id: string
  labels: string[]
  properties: Record<string, unknown>
}

interface GraphLink {
  source: string
  target: string
  type: string
  properties: Record<string, unknown>
}

interface DiagnoseMatch {
  pattern_id: string
  pattern_name: string
  confidence: number
  rank: number
  summary: string
  path_node_ids: string[]
  root_cause: string
  solutions: { id: string; description: string }[]
  required_parts: { part_id: string; name: string; quantity: number }[]
}

interface DiagnoseTraceData {
  query: Record<string, unknown>
  center_node: GraphNode
  matches: DiagnoseMatch[]
  graph: {
    nodes: GraphNode[]
    links: GraphLink[]
    highlight_paths: string[][]
  }
}

interface ImpactAnalysisData {
  equipment_id: string
  equipment_name: string
  direction: string
  upstream: {
    production_lines: { line_code: string; name: string }[]
    previous_equipment: { equipment_id: string; name: string }[]
    key_parts: { part_id: string; name: string; stock: number }[]
  }
  downstream: {
    next_equipment: { equipment_id: string; name: string }[]
    active_workorders: number
    affected_products: string[]
    estimated_impact: string
  }
  graph: {
    nodes: GraphNode[]
    links: GraphLink[]
  }
}

const API_BASE = '/api/mfgbrain/api/v1'
const MES_API_BASE = '/api/mes/api/v1'

const QUICK_SYMPTOMS = [
  '温度过高',
  '异响',
  '振动异常',
  '漏油',
  '压力不足',
  '转速异常',
  '电流异常',
  '噪音大',
]

const NODE_CATEGORIES = [
  { name: 'Equipment', itemStyle: { color: '#1c1917', borderColor: '#d6d3d1', borderWidth: 2 } },
  { name: 'AlarmCode', itemStyle: { color: '#dc2626', borderColor: '#fee2e2', borderWidth: 2 } },
  { name: 'FaultPattern', itemStyle: { color: '#b45309', borderColor: '#fef3c7', borderWidth: 2 } },
  { name: 'WorkOrder', itemStyle: { color: '#0369a1', borderColor: '#e0f2fe', borderWidth: 2 } },
  { name: 'SparePart', itemStyle: { color: '#15803d', borderColor: '#dcfce7', borderWidth: 2 } },
  { name: 'ProductionLine', itemStyle: { color: '#0891b2', borderColor: '#cffafe', borderWidth: 2 } },
  { name: 'Workshop', itemStyle: { color: '#7c3aed', borderColor: '#ede9fe', borderWidth: 2 } },
  { name: 'Solution', itemStyle: { color: '#059669', borderColor: '#d1fae5', borderWidth: 2 } },
]

function getCategoryIndex(label: string): number {
  const map: Record<string, number> = {
    equipment: 0,
    alarmcode: 1,
    faultpattern: 2,
    workorder: 3,
    sparepart: 4,
    productionline: 5,
    workshop: 6,
    solution: 7,
  }
  return map[label.toLowerCase()] ?? 0
}

function getNodeName(node: GraphNode): string {
  const p = node.properties
  const label = node.labels?.[0] || ''
  if (label === 'Solution') {
    const desc = (p.description as string) || ''
    return desc.length > 16 ? desc.slice(0, 15) + '…' : desc || (p.solution_id as string) || node.id
  }
  return (
    (p.name as string) ||
    (p.equipment_name as string) ||
    (p.equipment_id as string) ||
    (p.code as string) ||
    (p.pattern_name as string) ||
    (p.pattern_id as string) ||
    (p.workorder_id as string) ||
    (p.part_name as string) ||
    (p.name as string) ||
    (p.part_id as string) ||
    (p.line_code as string) ||
    node.id
  )
}

async function fetchDiagnoseTrace(
  equipmentId: string,
  symptomsInput: string,
  alarmCodes: string[],
): Promise<DiagnoseTraceData> {
  const symptoms = symptomsInput
    .split(/[,，]/)
    .map((s) => s.trim())
    .filter(Boolean)

  const res = await fetch(`${API_BASE}/diagnose/trace`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      equipment_id: equipmentId,
      symptoms,
      alarm_codes: alarmCodes,
      top_k: 5,
    }),
  })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

async function fetchImpactAnalysis(equipmentId: string, direction: string): Promise<ImpactAnalysisData> {
  const res = await fetch(`${API_BASE}/equipment/${equipmentId}/impact-analysis?direction=${direction}`)
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

function getNodeTypeLabel(node: GraphNode): string {
  const label = node.labels?.[0] || 'Unknown'
  const map: Record<string, string> = {
    Equipment: '设备',
    AlarmCode: '报警',
    FaultPattern: '故障模式',
    WorkOrder: '工单',
    SparePart: '备件',
    ProductionLine: '产线',
    Workshop: '车间',
    Solution: '解决方案',
  }
  return map[label] || label
}

type SceneMode = 'diagnose' | 'impact'

export default function KnowledgeGraphPage() {
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()

  const [mode, setMode] = useState<SceneMode>(() => {
    const m = searchParams.get('mode')
    if (m === 'diagnose' || m === 'impact') return m
    return 'diagnose'
  })
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [selectedNode, setSelectedNode] = useState<GraphNode | null>(null)
  const [selectedMatch, setSelectedMatch] = useState<DiagnoseMatch | null>(null)

  const [equipmentOptions, setEquipmentOptions] = useState<Array<{ value: string; label: string; sublabel?: string }>>([])
  const [alarmOptions, setAlarmOptions] = useState<Array<{ value: string; label: string; sublabel?: string }>>([])
  const [equipmentLoading, setEquipmentLoading] = useState(true)
  const [alarmLoading, setAlarmLoading] = useState(true)
  const [equipmentError, setEquipmentError] = useState<string | null>(null)
  const [alarmError, setAlarmError] = useState<string | null>(null)

  const [equipmentId, setEquipmentId] = useState(() => searchParams.get('equipment_id') || 'A-03-001')
  const [symptomsInput, setSymptomsInput] = useState(() => {
    const s = searchParams.get('symptoms')
    return s ? s.replace(/,/g, '，') : '温度过高'
  })
  const [alarmCodesInput, setAlarmCodesInput] = useState<string[]>([])
  const [diagnoseData, setDiagnoseData] = useState<DiagnoseTraceData | null>(null)

  const [impactEquipmentId, setImpactEquipmentId] = useState(() => searchParams.get('equipment_id') || 'A-03-001')
  const [impactDirection, setImpactDirection] = useState<'upstream' | 'downstream' | 'both'>('both')
  const [impactData, setImpactData] = useState<ImpactAnalysisData | null>(null)

  // Hook 必须在组件顶层调用，不能在 renderRightPanel 等嵌套函数中调用
  const relatedEquipmentId = (selectedNode?.properties.equipment_id as string) || undefined
  const { items: relatedIncidents } = useIncidents(relatedEquipmentId, undefined, 5)

  const chartRef = useRef<HTMLDivElement>(null)
  const chartInstance = useRef<echarts.ECharts | null>(null)

  // 模式切换（侧栏展开/收起）后，手动触发一次 resize，确保 ECharts 使用最新容器尺寸
  useEffect(() => {
    if (!chartInstance.current) return
    const rafId = requestAnimationFrame(() => chartInstance.current?.resize())
    const timeoutId = setTimeout(() => chartInstance.current?.resize(), 150)
    return () => {
      cancelAnimationFrame(rafId)
      clearTimeout(timeoutId)
    }
  }, [mode])

  useEffect(() => {
    fetch(`${API_BASE}/equipments?limit=200`)
      .then((r) => r.json())
      .then((data: Array<{ equipment_id: string; name: string; model?: string; line_code?: string; status?: string }>) => {
        const opts = data.map((e) => ({
          value: e.equipment_id,
          label: e.name || e.equipment_id,
          sublabel: e.equipment_id + (e.line_code ? ` · ${e.line_code}` : ''),
        }))
        setEquipmentOptions(opts)
      })
      .catch((err) => setEquipmentError(err instanceof Error ? err.message : '加载设备列表失败'))
      .finally(() => setEquipmentLoading(false))
  }, [])

  useEffect(() => {
    fetch(`${MES_API_BASE}/alarms?hours=168&limit=200`)
      .then((r) => r.json())
      .then((data: { items?: Array<{ alarm_code: string; description: string; equipment_id: string }> }) => {
        const seen = new Set<string>()
        const opts: Array<{ value: string; label: string; sublabel?: string }> = []
        ;(data.items || []).forEach((a) => {
          if (!seen.has(a.alarm_code)) {
            seen.add(a.alarm_code)
            opts.push({
              value: a.alarm_code,
              label: a.alarm_code,
              sublabel: a.description,
            })
          }
        })
        setAlarmOptions(opts)
      })
      .catch((err) => setAlarmError(err instanceof Error ? err.message : '加载报警代码失败'))
      .finally(() => setAlarmLoading(false))
  }, [])

  const graphData = useMemo(() => {
    if (mode === 'diagnose' && diagnoseData) {
      return { nodes: diagnoseData.graph.nodes, links: diagnoseData.graph.links }
    }
    if (mode === 'impact' && impactData) {
      return { nodes: impactData.graph.nodes, links: impactData.graph.links }
    }
    return null
  }, [mode, diagnoseData, impactData])

  const highlightPathSet = useMemo(() => {
    const set = new Set<string>()
    if (mode === 'diagnose' && diagnoseData && selectedMatch) {
      selectedMatch.path_node_ids.forEach((id) => set.add(id))
    }
    return set
  }, [mode, diagnoseData, selectedMatch])

  const highlightLinkSet = useMemo(() => {
    const set = new Set<string>()
    if (mode === 'diagnose' && diagnoseData && selectedMatch && graphData) {
      const pathIds = selectedMatch.path_node_ids
      const linkMap = new Map<string, string>()
      graphData.links.forEach((l) => {
        linkMap.set(`${l.source}->${l.target}`, l.source + l.target)
        linkMap.set(`${l.target}->${l.source}`, l.source + l.target)
      })
      for (let i = 0; i < pathIds.length - 1; i++) {
        const key1 = `${pathIds[i]}->${pathIds[i + 1]}`
        const key2 = `${pathIds[i + 1]}->${pathIds[i]}`
        if (linkMap.has(key1)) set.add(linkMap.get(key1)!)
        if (linkMap.has(key2)) set.add(linkMap.get(key2)!)
      }
    }
    return set
  }, [mode, diagnoseData, selectedMatch, graphData])

  const handleDiagnose = () => {
    setLoading(true)
    setError(null)
    setSelectedNode(null)
    setSelectedMatch(null)

    fetchDiagnoseTrace(equipmentId, symptomsInput, alarmCodesInput)
      .then((data) => {
        setDiagnoseData(data)
        if (data.matches.length > 0) setSelectedMatch(data.matches[0])
      })
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false))
  }

  const handleImpactAnalysis = () => {
    setLoading(true)
    setError(null)
    setSelectedNode(null)

    fetchImpactAnalysis(impactEquipmentId, impactDirection)
      .then((data) => setImpactData(data))
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false))
  }

  const switchMode = (next: SceneMode) => {
    if (next === mode) return
    setError(null)
    setSelectedNode(null)
    setSelectedMatch(null)
    setMode(next)
  }

  useEffect(() => {
    if (!chartRef.current || !graphData || graphData.nodes.length === 0) return

    if (!chartInstance.current) {
      chartInstance.current = echarts.init(chartRef.current, undefined, { renderer: 'canvas' })
    }

    const visibleNodes = graphData.nodes
    const visibleLinks = graphData.links

    const ecNodes = visibleNodes.map((node) => {
      const label = node.labels?.[0] || 'Unknown'
      const category = getCategoryIndex(label)
      const name = getNodeName(node)
      const isHighlighted = highlightPathSet.has(node.id)
      const isSelected = selectedNode?.id === node.id
      const isCore = label === 'Equipment' || label === 'FaultPattern'
      const size = label.toLowerCase() === 'equipment' ? 48
        : label.toLowerCase() === 'faultpattern' ? 40
        : label.toLowerCase() === 'workshop' ? 36
        : label.toLowerCase() === 'productionline' ? 34
        : 28

      return {
        id: node.id,
        name: node.id,
        symbolSize: isHighlighted ? size * 1.25 : size,
        category,
        label: {
          show: isCore || isHighlighted || isSelected,
          position: 'right',
          distance: 6,
        },
        _raw: node,
        _displayName: name,
        itemStyle: isSelected
          ? { shadowBlur: 24, shadowColor: 'rgba(3, 105, 161, 0.5)' }
          : isHighlighted
          ? { shadowBlur: 14, shadowColor: 'rgba(220, 38, 38, 0.45)' }
          : undefined,
      }
    })

    const ecLinks = visibleLinks.map((link) => {
      const linkKey = link.source + link.target
      const isHighlighted = highlightLinkSet.has(linkKey)
      return {
        id: linkKey,
        source: link.source,
        target: link.target,
        _raw: link,
        lineStyle: isHighlighted
          ? { width: 3, color: '#dc2626', opacity: 0.9 }
          : { opacity: 0.5, color: '#a8a29e', width: 1 },
      }
    })

    const option: echarts.EChartsOption = {
      tooltip: {
        trigger: 'item',
        backgroundColor: 'transparent',
        borderWidth: 0,
        padding: 0,
        formatter: (params: unknown) => {
          const p = params as { dataType: string; data?: { _raw?: GraphNode; _displayName?: string } }
          if (p.dataType === 'node' && p.data?._raw) {
            const raw = p.data._raw
            const typeLabel = getNodeTypeLabel(raw)
            const name = p.data._displayName || raw.id
            const label = raw.labels?.[0] || ''
            const props = raw.properties

            const renderRow = (k: string, v: string) =>
              `<div class="flex justify-between gap-4"><span class="text-text-muted">${k}</span><span class="text-text font-medium">${v}</span></div>`

            let body: string
            switch (label) {
              case 'Equipment':
                body = [
                  props.equipment_id && renderRow('设备编号', String(props.equipment_id)),
                  props.name && renderRow('设备名称', String(props.name)),
                  props.type && renderRow('类型', String(props.type)),
                  props.status && renderRow('状态', String(props.status)),
                  props.location && renderRow('位置', String(props.location)),
                ].filter(Boolean).join('')
                break
              case 'AlarmCode':
                body = [
                  props.code && renderRow('报警代码', String(props.code)),
                  props.name && renderRow('报警名称', String(props.name)),
                  props.severity && renderRow('严重程度', String(props.severity)),
                  props.description && renderRow('描述', String(props.description)),
                ].filter(Boolean).join('')
                break
              case 'FaultPattern':
                body = [
                  props.pattern_id && renderRow('模式编号', String(props.pattern_id)),
                  props.pattern_name && renderRow('故障模式', String(props.pattern_name)),
                  props.root_cause && renderRow('根因', String(props.root_cause)),
                  props.description && renderRow('描述', String(props.description)),
                ].filter(Boolean).join('')
                break
              case 'Solution':
                body = `
                  <div class="text-text font-medium leading-relaxed">${props.description || name}</div>
                  ${props.solution_id ? `<div class="text-[10px] font-mono text-text-dim mt-2">${props.solution_id}</div>` : ''}
                `
                break
              case 'SparePart':
                body = [
                  props.part_id && renderRow('备件编号', String(props.part_id)),
                  props.name && renderRow('备件名称', String(props.name)),
                  props.stock !== undefined && renderRow('库存', String(props.stock)),
                  props.spec && renderRow('规格', String(props.spec)),
                ].filter(Boolean).join('')
                break
              case 'WorkOrder':
                body = [
                  props.workorder_id && renderRow('工单编号', String(props.workorder_id)),
                  props.status && renderRow('状态', String(props.status)),
                  props.type && renderRow('类型', String(props.type)),
                  props.priority && renderRow('优先级', String(props.priority)),
                ].filter(Boolean).join('')
                break
              case 'ProductionLine':
                body = [
                  props.line_code && renderRow('产线编号', String(props.line_code)),
                  props.name && renderRow('产线名称', String(props.name)),
                  props.workshop && renderRow('所属车间', String(props.workshop)),
                ].filter(Boolean).join('')
                break
              case 'Workshop':
                body = [
                  props.name && renderRow('车间名称', String(props.name)),
                  props.location && renderRow('位置', String(props.location)),
                ].filter(Boolean).join('')
                break
              default:
                body = Object.entries(props)
                  .slice(0, 5)
                  .map(([k, v]) => renderRow(k, String(v)))
                  .join('')
            }

            return `
              <div class="bg-white border border-border shadow-lg rounded-lg p-3.5 min-w-[220px] max-w-[300px]">
                <div class="flex items-center gap-2 mb-2.5 pb-2 border-b border-border">
                  <span class="inline-block w-1.5 h-1.5 rounded-full bg-brand-500"></span>
                  <span class="text-[10px] font-medium uppercase tracking-widest text-text-muted">${typeLabel}</span>
                </div>
                <div class="font-semibold text-text text-sm mb-2.5 leading-snug">${name}</div>
                <div class="space-y-1.5 text-xs">${body}</div>
              </div>
            `
          }
          return ''
        },
      },
      legend: {
        show: false,
      },
      series: [
        {
          type: 'graph',
          layout: 'force',
          roam: true,
          draggable: true,
          zoom: 1.0,
          label: {
            show: true,
            position: 'right' as const,
            formatter: (p: unknown) => {
              const params = p as { data?: { _displayName?: string } }
              const name = params.data?._displayName || ''
              return name.length > 12 ? name.slice(0, 11) + '…' : name
            },
            fontSize: 11,
            color: '#44403c',
            fontFamily: 'inherit',
            fontWeight: 500,
          },
          force: {
            repulsion: 520,
            gravity: 0.08,
            edgeLength: [90, 240],
            layoutAnimation: true,
            friction: 0.6,
          },
          emphasis: {
            focus: 'adjacency',
            itemStyle: {
              shadowBlur: 16,
              shadowColor: 'rgba(3,105,161,0.25)',
            },
          },
          categories: NODE_CATEGORIES,
          data: ecNodes as unknown as echarts.GraphSeriesOption['data'],
          links: ecLinks as unknown as echarts.GraphSeriesOption['links'],
          lineStyle: {
            curveness: 0.15,
          },
        },
      ],
    }

    // notMerge=false + 为节点/边设置 id，让 ECharts 做 diff，保留用户缩放与布局
    chartInstance.current.setOption(option, false)

    const handleClick = (params: unknown) => {
      const p = params as { dataType: string; data?: { _raw?: GraphNode } }
      if (p.dataType === 'node' && p.data?._raw) {
        setSelectedNode(p.data._raw)
      }
    }
    chartInstance.current.off('click')
    chartInstance.current.on('click', handleClick)

    const handleResize = () => chartInstance.current?.resize()
    window.addEventListener('resize', handleResize)

    const resizeObserver = new ResizeObserver(handleResize)
    if (chartRef.current) {
      resizeObserver.observe(chartRef.current)
    }

    return () => {
      window.removeEventListener('resize', handleResize)
      resizeObserver.disconnect()
    }
  }, [graphData, highlightPathSet, highlightLinkSet, selectedNode, mode])

  useEffect(() => {
    return () => {
      chartInstance.current?.dispose()
      chartInstance.current = null
    }
  }, [])

  const goToTrends = (eqId: string) => {
    navigate(`/trends?equipment_id=${eqId}&from=knowledge-graph`)
  }

  const goToWorkorders = (eqId: string) => {
    navigate(`/workorders?equipment_id=${eqId}&from=knowledge-graph`)
  }

  const toggleSymptom = (symptom: string) => {
    const current = symptomsInput
      .split(/[,，]/)
      .map((s) => s.trim())
      .filter(Boolean)
    if (current.includes(symptom)) {
      setSymptomsInput(current.filter((s) => s !== symptom).join('，'))
    } else {
      setSymptomsInput([...current, symptom].join('，'))
    }
  }

  const renderLeftPanel = () => {
    if (mode === 'diagnose') {
      return (
        <div className="space-y-4">
          <div>
            <label className="label-terminal text-xs mb-1.5 block">设备</label>
            <SingleSelect
              value={equipmentId}
              onChange={setEquipmentId}
              options={equipmentOptions}
              placeholder="选择设备"
              loading={equipmentLoading}
            />
            {equipmentError && (
              <div className="mt-1.5 text-[11px] text-danger flex items-center gap-1">
                <AlertCircle className="w-3 h-3" />
                {equipmentError}
              </div>
            )}
          </div>
          <div>
            <label className="label-terminal text-xs mb-1.5 block">症状关键词</label>
            <div className="flex flex-wrap gap-1.5 mb-2">
              {QUICK_SYMPTOMS.map((s) => {
                const active = symptomsInput.split(/[,，]/).map((x) => x.trim()).filter(Boolean).includes(s)
                return (
                  <button
                    key={s}
                    type="button"
                    onClick={() => toggleSymptom(s)}
                    className={`px-2 py-1 text-xs rounded-full border transition-colors ${
                      active
                        ? 'bg-brand-600 text-white border-brand-600'
                        : 'bg-surface text-text-muted border-border hover:border-border-strong hover:text-text'
                    }`}
                  >
                    {s}
                  </button>
                )
              })}
            </div>
            <textarea
              value={symptomsInput}
              onChange={(e) => setSymptomsInput(e.target.value)}
              className="input-text w-full font-mono text-sm h-16 resize-none"
              placeholder="点击上方标签，或手动输入（逗号分隔）"
            />
          </div>
          <div>
            <label className="label-terminal text-xs mb-1.5 block">报警代码（可选）</label>
            <MultiSelect
              value={alarmCodesInput}
              onChange={setAlarmCodesInput}
              options={alarmOptions}
              placeholder="选择报警代码"
              loading={alarmLoading}
            />
            {alarmError && (
              <div className="mt-1.5 text-[11px] text-danger flex items-center gap-1">
                <AlertCircle className="w-3 h-3" />
                {alarmError}
              </div>
            )}
          </div>
          <button
            onClick={handleDiagnose}
            disabled={loading}
            className="btn-primary w-full flex items-center justify-center gap-2 rounded-md"
          >
            {loading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Zap className="w-4 h-4" />}
            智能诊断
          </button>

          {diagnoseData && diagnoseData.matches.length > 0 && (
            <div className="pt-2">
              <div className="label-terminal text-xs mb-2 flex items-center gap-2">
                <Target className="w-3 h-3" />
                诊断结果 Top {diagnoseData.matches.length}
              </div>
              <div className="space-y-2">
                {diagnoseData.matches.map((m) => (
                  <div
                    key={m.pattern_id}
                    onClick={() => setSelectedMatch(m)}
                    className={`p-3 rounded-md cursor-pointer transition-colors border ${
                      selectedMatch?.pattern_id === m.pattern_id
                        ? 'border-brand-500 bg-brand-50'
                        : 'border-border hover:border-border-strong bg-surface'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2 mb-1">
                      <span className="font-mono text-sm font-semibold text-text">{m.pattern_name}</span>
                      <span className="label-terminal text-[10px]">#{m.rank}</span>
                    </div>
                    <div className="text-xs text-text-muted mb-2">{m.summary}</div>
                    <div className="flex items-center gap-2">
                      <div className="flex-1 h-1.5 bg-border rounded-full overflow-hidden">
                        <div
                          className="h-full bg-brand-600 rounded-full"
                          style={{ width: `${m.confidence * 100}%` }}
                        />
                      </div>
                      <span className="font-mono text-xs text-text-muted">{(m.confidence * 100).toFixed(0)}%</span>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )
    }

    if (mode === 'impact') {
      return (
        <div className="space-y-4">
          <div>
            <label className="label-terminal text-xs mb-1.5 block">设备</label>
            <SingleSelect
              value={impactEquipmentId}
              onChange={setImpactEquipmentId}
              options={equipmentOptions}
              placeholder="选择设备"
              loading={equipmentLoading}
            />
          </div>
          <div>
            <label className="label-terminal text-xs mb-1.5 block">分析方向</label>
            <div className="grid grid-cols-3 gap-1">
              {(['upstream', 'downstream', 'both'] as const).map((d) => (
                <button
                  key={d}
                  onClick={() => setImpactDirection(d)}
                  className={`px-2 py-1.5 text-xs font-mono rounded-md border transition-colors ${
                    impactDirection === d
                      ? 'bg-brand-600 text-white border-brand-600'
                      : 'bg-surface text-text-muted border-border hover:border-border-strong'
                  }`}
                >
                  {d === 'upstream' ? '上游' : d === 'downstream' ? '下游' : '全部'}
                </button>
              ))}
            </div>
          </div>
          <button
            onClick={handleImpactAnalysis}
            disabled={loading}
            className="btn-primary w-full flex items-center justify-center gap-2 rounded-md"
          >
            {loading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Activity className="w-4 h-4" />}
            影响分析
          </button>

          {impactData && (
            <div className="space-y-4 pt-2">
              {(impactDirection === 'upstream' || impactDirection === 'both') && (
                <div>
                  <div className="label-terminal text-xs mb-2 flex items-center gap-2 text-brand-700">
                    <ArrowRight className="w-3 h-3 rotate-180" />
                    上游影响
                  </div>
                  <div className="space-y-2 text-xs">
                    {impactData.upstream.production_lines.length > 0 && (
                      <div className="p-2 bg-surface rounded-md border border-border">
                        <div className="text-text-muted mb-1">所属产线</div>
                        {impactData.upstream.production_lines.map((l) => (
                          <div key={l.line_code} className="font-mono text-text">
                            {l.name} ({l.line_code})
                          </div>
                        ))}
                      </div>
                    )}
                    {impactData.upstream.key_parts.length > 0 && (
                      <div className="p-2 bg-surface rounded-md border border-border">
                        <div className="text-text-muted mb-1 flex items-center gap-1">
                          <Package className="w-3 h-3" />
                          关键备件
                        </div>
                        {impactData.upstream.key_parts.slice(0, 5).map((p) => (
                          <div key={p.part_id} className="font-mono text-text flex justify-between">
                            <span>{p.name}</span>
                            <span className={p.stock < 5 ? 'text-danger' : 'text-text-muted'}>库存: {p.stock}</span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              )}

              {(impactDirection === 'downstream' || impactDirection === 'both') && (
                <div>
                  <div className="label-terminal text-xs mb-2 flex items-center gap-2 text-warning-700">
                    <ArrowRight className="w-3 h-3" />
                    下游影响
                  </div>
                  <div className="space-y-2 text-xs">
                    <div className="p-2 bg-surface rounded-md border border-border">
                      <div className="text-text-muted mb-1">在制工单</div>
                      <div className="font-mono text-text text-lg font-semibold">
                        {impactData.downstream.active_workorders} 个
                      </div>
                    </div>
                    <div className="p-2 bg-warning-50 rounded-md border border-warning-200">
                      <div className="text-warning-700 mb-1 flex items-center gap-1">
                        <AlertTriangle className="w-3 h-3" />
                        影响预估
                      </div>
                      <div className="text-warning-800 text-xs">
                        {impactData.downstream.estimated_impact}
                      </div>
                    </div>
                    {impactData.downstream.affected_products.length > 0 && (
                      <div className="p-2 bg-surface rounded-md border border-border">
                        <div className="text-text-muted mb-1">受影响产品</div>
                        <div className="flex flex-wrap gap-1">
                          {impactData.downstream.affected_products.map((p, i) => (
                            <span key={i} className="px-2 py-0.5 bg-brand-100 text-brand-700 rounded text-xs font-mono">
                              {p}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )
    }

    return null
  }

  const renderRightPanel = () => {
    if (selectedMatch && mode === 'diagnose') {
      return (
        <div className="space-y-4">
          <div className="flex items-center gap-2 pb-2 border-b border-border">
            <AlertTriangle className="w-4 h-4 text-warning-600" />
            <span className="font-mono text-sm font-semibold text-text">{selectedMatch.pattern_name}</span>
          </div>

          <div>
            <div className="label-terminal text-xs mb-1.5">置信度</div>
            <div className="flex items-center gap-2">
              <div className="flex-1 h-2 bg-border rounded-full overflow-hidden">
                <div
                  className="h-full bg-gradient-to-r from-brand-500 to-brand-600 rounded-full"
                  style={{ width: `${selectedMatch.confidence * 100}%` }}
                />
              </div>
              <span className="font-mono text-sm font-semibold text-text">
                {(selectedMatch.confidence * 100).toFixed(1)}%
              </span>
            </div>
          </div>

          <div>
            <div className="label-terminal text-xs mb-1.5">根因分析</div>
            <div className="p-3 bg-warning-50 border border-warning-200 rounded-md text-sm text-warning-800">
              {selectedMatch.root_cause}
            </div>
          </div>

          <div>
            <div className="label-terminal text-xs mb-1.5">诊断摘要</div>
            <div className="p-3 bg-surface border border-border rounded-md text-sm text-text">
              {selectedMatch.summary}
            </div>
          </div>

          <div>
            <div className="label-terminal text-xs mb-2 flex items-center gap-1">
              <CheckCircle2 className="w-3 h-3 text-success-600" />
              解决方案
            </div>
            <div className="space-y-2">
              {selectedMatch.solutions.map((sol, i) => (
                <div key={sol.id} className="p-2.5 bg-success-50 border border-success-200 rounded-md">
                  <div className="flex items-start gap-2">
                    <span className="font-mono text-xs text-success-700 mt-0.5">#{i + 1}</span>
                    <span className="text-sm text-success-800">{sol.description}</span>
                  </div>
                </div>
              ))}
            </div>
          </div>

          {selectedMatch.required_parts.length > 0 && (
            <div>
              <div className="label-terminal text-xs mb-2 flex items-center gap-1">
                <Package className="w-3 h-3 text-brand-600" />
                所需备件
              </div>
              <div className="space-y-1.5">
                {selectedMatch.required_parts.map((p) => (
                  <div
                    key={p.part_id}
                    className="flex items-center justify-between p-2 bg-surface border border-border rounded-md"
                  >
                    <span className="text-sm text-text">{p.name}</span>
                    <span className="font-mono text-xs text-text-muted">× {p.quantity}</span>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="pt-2 space-y-2">
            <button
              onClick={() => goToTrends(equipmentId)}
              className="w-full btn-ghost flex items-center justify-center gap-2 rounded-md border border-border text-sm"
            >
              <TrendingUp className="w-4 h-4" />
              查看趋势数据
            </button>
            <button
              onClick={() => goToWorkorders(equipmentId)}
              className="w-full btn-ghost flex items-center justify-center gap-2 rounded-md border border-border text-sm"
            >
              <ListTodo className="w-4 h-4" />
              查看关联工单
            </button>
          </div>
        </div>
      )
    }

    if (selectedNode) {
      const typeLabel = getNodeTypeLabel(selectedNode)
      const name = getNodeName(selectedNode)
      const props = Object.entries(selectedNode.properties).filter(
        ([k]) => !['name'].includes(k),
      )

      const eqId = (selectedNode.properties.equipment_id as string) || ''

      return (
        <div className="space-y-4">
          <div className="flex items-center gap-2 pb-2 border-b border-border">
            <div className="w-8 h-8 rounded-md bg-brand-100 flex items-center justify-center">
              {typeLabel === '设备' && <Activity className="w-4 h-4 text-brand-700" />}
              {typeLabel === '报警' && <AlertCircle className="w-4 h-4 text-danger-600" />}
              {typeLabel === '故障模式' && <AlertTriangle className="w-4 h-4 text-warning-600" />}
              {typeLabel === '工单' && <ListTodo className="w-4 h-4 text-info-600" />}
              {typeLabel === '备件' && <Package className="w-4 h-4 text-success-600" />}
              {typeLabel === '产线' && <GitBranch className="w-4 h-4 text-brand-600" />}
              {typeLabel === '解决方案' && <CheckCircle2 className="w-4 h-4 text-success-600" />}
            </div>
            <div>
              <div className="font-mono text-sm font-semibold text-text">{name}</div>
              <div className="text-xs text-text-muted">{typeLabel}</div>
            </div>
          </div>

          <div>
            <div className="label-terminal text-xs mb-2">属性</div>
            <div className="space-y-1.5">
              {props.map(([k, v]) => (
                <div key={k} className="flex justify-between text-sm">
                  <span className="text-text-muted">{k}</span>
                  <span className="font-mono text-text text-right max-w-[60%] truncate" title={String(v)}>
                    {String(v)}
                  </span>
                </div>
              ))}
            </div>
          </div>

          {typeLabel === '设备' && eqId && (
            <div className="pt-2 space-y-2">
              <button
                onClick={() => goToTrends(eqId)}
                className="w-full btn-ghost flex items-center justify-center gap-2 rounded-md border border-border text-sm"
              >
                <TrendingUp className="w-4 h-4" />
                查看趋势
              </button>
              <button
                onClick={() => goToWorkorders(eqId)}
                className="w-full btn-ghost flex items-center justify-center gap-2 rounded-md border border-border text-sm"
              >
                <ListTodo className="w-4 h-4" />
                查看工单
              </button>
              <button
                onClick={() => {
                  setEquipmentId(eqId)
                  switchMode('diagnose')
                }}
                className="w-full btn-primary flex items-center justify-center gap-2 rounded-md text-sm"
              >
                <Zap className="w-4 h-4" />
                故障诊断
              </button>
            </div>
          )}

          {typeLabel === '设备' && relatedIncidents.length > 0 && (
            <div className="pt-4 border-t border-border">
              <div className="label-terminal text-xs mb-2">相关事件</div>
              <div className="space-y-2">
                {relatedIncidents.map((inc) => (
                  <button
                    key={inc.incident_id}
                    onClick={() => navigate(`/incidents?incident_id=${encodeURIComponent(inc.incident_id)}`)}
                    className="w-full text-left p-2 rounded-md border border-border hover:border-brand-300 bg-bg transition-colors"
                  >
                    <div className="text-xs font-medium truncate">{inc.title}</div>
                    <div className="text-[10px] text-text-muted mt-0.5">
                      {new Date(inc.started_at).toLocaleString()} · {inc.status}
                    </div>
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      )
    }

    return (
      <div className="h-full flex flex-col items-center justify-center text-center p-6">
        <Activity className="w-12 h-12 text-text-dim mb-3" />
        <div className="font-mono text-sm text-text-muted mb-1">
          {mode === 'diagnose' ? '选择诊断结果或节点' : '选择节点查看详情'}
        </div>
        <div className="text-xs text-text-dim">
          {mode === 'diagnose'
            ? '点击「智能诊断」生成结果后查看'
            : '点击图谱中的任意节点'}
        </div>
      </div>
    )
  }

  return (
    <div className="h-full flex flex-col">
      <div className="px-6 pt-6 pb-4">
        <div className="flex items-end justify-between">
          <div>
            <div className="flex items-center gap-2 mb-1">
              <GitBranch className="w-4 h-4 text-brand-900" />
              <span className="label-terminal">Graph</span>
            </div>
            <h2 className="page-title">知识图谱</h2>
            <p className="page-subtitle">故障溯源 · 影响分析</p>
          </div>

          <div className="flex gap-1 p-1 bg-surface rounded-lg border border-border">
            {([
              { key: 'diagnose', label: '故障溯源', icon: Zap },
              { key: 'impact', label: '影响分析', icon: Activity },
            ] as const).map(({ key, label, icon: Icon }) => (
              <button
                key={key}
                onClick={() => switchMode(key)}
                className={`px-3 py-1.5 text-xs font-mono rounded-md flex items-center gap-1.5 transition-colors ${
                  mode === key
                    ? 'bg-white text-brand-700 shadow-sm border border-border-strong'
                    : 'text-text-muted hover:text-text'
                }`}
              >
                <Icon className="w-3.5 h-3.5" />
                {label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {error && (
        <div className="mx-6 mb-4 p-3 border border-danger/20 bg-danger-surface text-danger font-mono text-sm flex items-center gap-2 rounded-md">
          <AlertTriangle className="w-4 h-4" />
          加载失败: {error}
        </div>
      )}

      <div className="flex-1 flex overflow-hidden px-6 pb-6 gap-4">
        <div className="w-64 flex-shrink-0 panel rounded-lg p-4 overflow-y-auto">
          <div className="label-terminal text-xs mb-3 pb-2 border-b border-border">
            {mode === 'diagnose' && '诊断配置'}
            {mode === 'impact' && '分析配置'}
          </div>
          {renderLeftPanel()}
        </div>

        <div className="flex-1 panel rounded-lg relative overflow-hidden min-w-0">
          {loading && (
            <div className="absolute inset-0 flex items-center justify-center bg-white/80 z-10">
              <Loader2 className="w-5 h-5 animate-spin mr-2 text-text-muted" />
              <span className="font-mono text-xs uppercase tracking-wider text-text-muted">
                {mode === 'diagnose' && '诊断分析中...'}
                {mode === 'impact' && '影响分析中...'}
              </span>
            </div>
          )}

          {!loading && (!graphData || graphData.nodes.length === 0) && (
            <div className="absolute inset-0 flex items-center justify-center z-[5]">
              <div className="text-center p-6 max-w-xs">
                <div className="w-12 h-12 mx-auto mb-3 rounded-full bg-surface border border-border flex items-center justify-center">
                  {mode === 'diagnose' && <Zap className="w-5 h-5 text-brand-600" />}
                  {mode === 'impact' && <Activity className="w-5 h-5 text-warning-600" />}
                </div>
                <div className="text-sm font-semibold text-text mb-1">暂无图谱数据</div>
                <div className="text-xs text-text-muted mb-4">
                  {mode === 'diagnose' && '选择设备与症状后，点击「智能诊断」生成根因路径。'}
                  {mode === 'impact' && '选择设备后，点击「影响分析」查看上下游关联。'}
                </div>
                <button
                  onClick={() => {
                    if (mode === 'diagnose') handleDiagnose()
                    if (mode === 'impact') handleImpactAnalysis()
                  }}
                  className="btn-primary px-4 py-1.5 text-xs rounded-md"
                >
                  {mode === 'diagnose' && '开始诊断'}
                  {mode === 'impact' && '开始分析'}
                </button>
              </div>
            </div>
          )}

          <div className="absolute top-3 right-3 z-[5] flex items-center gap-2 pointer-events-none">
            <div className="bg-white/95 backdrop-blur-sm border border-border rounded-lg shadow-sm px-3 py-2 pointer-events-none">
              <div className="flex flex-wrap gap-x-3 gap-y-1">
                {NODE_CATEGORIES.map((cat) => {
                  const labelZh = getNodeTypeLabel({ labels: [cat.name], id: '', properties: {} } as GraphNode)
                  const color = (cat.itemStyle as { color: string }).color
                  return (
                    <div key={cat.name} className="flex items-center gap-1.5">
                      <span className="w-2 h-2 rounded-full" style={{ backgroundColor: color }} />
                      <span className="text-[11px] text-text-muted">{labelZh}</span>
                    </div>
                  )
                })}
              </div>
            </div>
          </div>

          <div ref={chartRef} className="w-full h-full" />
        </div>

        <div className="w-72 flex-shrink-0 panel rounded-lg p-4 overflow-y-auto">
          <div className="label-terminal text-xs mb-3 pb-2 border-b border-border">
            {selectedMatch && mode === 'diagnose' ? '诊断结果' : selectedNode ? '节点详情' : '详情'}
          </div>
          {renderRightPanel()}
        </div>
      </div>
    </div>
  )
}
