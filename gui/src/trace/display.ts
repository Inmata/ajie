import type { TraceFlow, TraceNode, WechatObservation } from '../api'

export const labels = {
  ok: '完成', failed: '失败', skipped: '跳过', cancelled: '取消', pending: '等待', unknown: '未知',
}
export const precisionLabels = {minute: '分钟', second: '秒', millisecond: '毫秒'}
export const views = {flow: '流程图', timing: '耗时瀑布', scene: '对话现场'}
export type TraceView = keyof typeof views

export function elapsed(ms: number | null) {
  if (ms == null) return '未知'
  if (ms < 1000) return ms + ' 毫秒'
  if (ms < 60000) return +(ms / 1000).toFixed(3) + ' 秒'
  return Math.floor(ms / 60000) + ' 分 ' + +((ms % 60000) / 1000).toFixed(3) + ' 秒'
}

export function timestamp(at: string | null, precision: WechatObservation['precision'] = 'millisecond') {
  if (!at) return '—'
  const length = {minute: 16, second: 19, millisecond: 23}[precision]
  return at.replace(/(Z|[+-]\d\d:\d\d)$/, '').slice(0, length).replace('T', ' ')
}

export const zone = (at: string) => at.match(/[+-]\d\d:\d\d$/)?.[0] || '+00:00'

export function fromSent(record: WechatObservation, at: string | null) {
  if (!at) return record.no_answer ? '未收到正文' : '未记录'
  const diff = Date.parse(at) - Date.parse(record.sent)
  if (record.precision === 'minute') return diff ? Math.round(diff / 60000) + ' 分钟' : '同一分钟'
  if (record.precision === 'second' && !diff) return '同一秒'
  return elapsed(diff)
}

// 发起人的微信和本机后台各用自己的时钟，只连已配对的节点，不推算跨端耗时。
export function withWechat(flow: TraceFlow, record: WechatObservation | null): TraceFlow {
  if (!record) return flow
  const {precision} = record
  const nodes: TraceNode[] = []
  const attached = new Map<string, TraceNode[]>()
  const unmatched: TraceNode[] = []
  const sent = 'wx-sent'
  const incoming = flow.markers.find(m => m.kind === 'start')?.node
  const point = (id: string, title: string, at: string | null, parents: string[]): TraceNode => ({
    id, parents, events: [], lane: '发起人微信', title, at, status: at ? 'ok' : 'unknown',
    start_ms: null, duration_ms: null, wechat: id === sent ? '发出' : fromSent(record, at),
    detail: at ? '来自手工登记的微信记录' : '发起人登记未收到正文，未推算收件时刻',
    facts: [{label: '时间精度', value: precisionLabels[precision]}, {label: '时区', value: 'UTC' + zone(record.sent)}],
  })
  nodes.push(point(sent, '微信发出艾特', record.sent, []))
  for (const [kind, title] of [['progress', '微信收到进度提醒'], ['first', '微信收到首答'], ['complete', '微信收齐正文']] as const) {
    const at = record[kind]
    if (!at) continue
    const parent = flow.markers.find(m => m.kind === kind)?.node
    const event = point('wx-' + kind, title, at, parent ? [parent] : [])
    if (parent) attached.set(parent, [...attached.get(parent) || [], event])
    else unmatched.push(event)
  }
  for (const node of flow.nodes) {
    nodes.push(node.id === incoming ? {...node, parents: [...node.parents, sent]} : node)
    if (attached.has(node.id)) nodes.push(...attached.get(node.id)!)
  }
  nodes.push(...unmatched)
  if (record.no_answer) nodes.push(point('wx-absent', '微信未收到正文', null, [sent]))
  return {...flow, nodes}
}

export const rowHeight = 55

// 按服务给出的依赖连线。相邻步骤直连，跨行的边分配到没有重叠的轨道。
export function links(nodes: TraceNode[]) {
  const positions = new Map(nodes.map((node, i) => [node.id, i]))
  const edges = nodes.flatMap((node, to) => node.parents.flatMap(parent => {
    const from = positions.get(parent)
    if (from == null) return []
    return [{parent, child: node.id, from, to, start: Math.min(from, to), end: Math.max(from, to)}]
  })).sort((a, b) => a.start - b.start || a.end - b.end)
  const rails: number[] = []
  const placed = edges.map(edge => {
    if (edge.end - edge.start === 1) return {...edge, rail: -1}
    let rail = rails.findIndex(end => end < edge.start)
    if (rail === -1) rail = rails.length
    rails[rail] = edge.end
    return {...edge, rail}
  })
  const width = 38 + Math.min(rails.length * 10, 78)
  const x = width - 14
  const paths = placed.map(({parent, child, from, to, rail}) => {
    const y = (from + 0.5) * rowHeight
    const bottom = (to + 0.5) * rowHeight
    const sign = to > from ? 1 : -1
    const left = 7 + rail * (x - 20) / Math.max(1, rails.length)
    const path = rail === -1
      ? `M${x} ${y + sign * 6} V${bottom - sign * 9}`
      : `M${x - 6} ${y} H${left + 8} q-8 0 -8 ${sign * 8} V${bottom - sign * 8} q0 ${sign * 8} 8 ${sign * 8} H${x - 9}`
    return {parent, child, path}
  })
  return {width, paths}
}

export function timeline(flow: TraceFlow) {
  const ends = flow.nodes.map(node => (node.start_ms ?? 0) + (node.start_ms == null ? 0 : node.duration_ms ?? 0))
  const span = Math.max(0, flow.elapsed_ms ?? 0, ...flow.markers.map(m => m.ms), ...ends,
    ...flow.gaps.map(g => g.start_ms + g.duration_ms))
  const percent = (ms: number) => (span === 0 ? 0 : 100 * ms / span) + '%'
  const bars = flow.nodes.map(node => ({
    node,
    style: node.start_ms == null ? null : {
      left: percent(node.start_ms), width: node.duration_ms == null ? undefined : percent(node.duration_ms),
    },
  }))
  const gaps = flow.gaps.map(g => ({left: percent(g.start_ms), width: percent(g.duration_ms)}))
  const markers = flow.markers.map(m => ({...m, left: percent(m.ms)}))
  return {span, bars, gaps, markers}
}
