import type { TraceDetail, TraceNode, TraceReplay } from '../src/api'
import { fixtureTime, makeState } from './fixture'

const incoming: TraceNode = {
  id: 'a', title: '收到艾特', lane: '接收', detail: '已入队', events: ['incoming'], parents: [],
  status: 'ok', at: fixtureTime, start_ms: 0, duration_ms: 0, facts: [],
}

export function traceDetail(): TraceDetail {
  return {
    task: {...makeState().tasks[0]!, status: 'success', duration_ms: 2000, first_answer_ms: 1800},
    record: {frozen_at: null, version: null, label: null, todo: null, note: '', observation: null},
    scene: {state: 'hidden', partial: false, items: []},
    flow: {
      outcome: '已提交首答', elapsed_ms: 2000, first_ms: 1800, complete_ms: 2000, warnings: [],
      nodes: [
        incoming,
        {...incoming, id: 'b', title: '生成正文', lane: '模型', detail: '已返回', events: ['write'], parents: ['a'],
          start_ms: 200, duration_ms: 1000, facts: [{label: '输入词元', value: '120'}]},
        {...incoming, id: 'c', title: '等待发送锁', lane: '发送', detail: '部分等待', events: ['wait'], parents: ['a'],
          start_ms: 600, duration_ms: 1200},
        {...incoming, id: 'd', title: '确认发送', lane: '发送', detail: '两段正文', events: ['deliver'], parents: ['b', 'c'],
          start_ms: 1800, duration_ms: 200},
        {...incoming, id: 'e', title: '旧记录', status: 'unknown', detail: '', events: [], start_ms: null, duration_ms: null, at: null},
      ],
      gaps: [{start_ms: 0, duration_ms: 200}],
      markers: [
        {kind: 'start', title: '后台接收', at: fixtureTime, ms: 0, node: 'a'},
        {kind: 'progress', title: '进度提交确认', at: '2026-01-01T12:00:00.400+08:00', ms: 400, node: 'b'},
        {kind: 'first', title: '首答提交确认', at: '2026-01-01T12:00:01.800+08:00', ms: 1800, node: 'd'},
        {kind: 'complete', title: '全部正文提交确认', at: '2026-01-01T12:00:02.000+08:00', ms: 2000, node: 'd'},
      ],
    },
    incomplete: false, pending_write: false,
  }
}

export function withScene(detail: TraceDetail): TraceDetail {
  return {
    ...detail,
    scene: {
      partial: true, state: 'visible',
      items: [
        {event: 'incoming', kind: 'front.snapshot', title: '原消息', sections: [{label: '提问', value: '合成提问原文'}]},
        {event: 'write', kind: 'writer.begin', title: '本轮模型', sections: [{label: '输入', value: '合成模型原文'}]},
      ],
    },
  }
}

export const replay: TraceReplay = {
  baseline: '0.1', candidate: '0.1',
  steps: [{title: '正文', before: '合成冻结原文', after: '合成回放原文'}, {title: '缺少比较项', before: '有效', after: null},
    {title: '新规则', before: null, after: '有效'}, {title: '未知', before: null, after: null},
    {title: '相同', before: '未变', after: '未变'}],
  limits: ['仅核对已记录的步骤'],
}
