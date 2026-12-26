import type { Values } from './api'

export const options = {A: 'A 更好', B: 'B 更好', both_good: '都好', both_bad: '都差', skip: '跳过'}
export type Choice = keyof typeof options
export type Vote = Choice | null
export type Side = 'A' | 'B'
export type ReviewEvent = {
  kind: string
  purpose?: string
  status?: string
  stage?: string
  medium?: string
  text?: string
  at_ms?: number
  duration_ms?: number
  verified?: boolean
  ref?: string
  comparison?: {
    category: string
    strict_match: boolean | null
    tail: string
    numbers_match?: boolean
    operators_match?: boolean
    text_matches_fixture?: boolean | null
    review?: string[]
    changes?: {op: string; reference: Position; actual: Position}[]
  }
}
type Position = {part: number; char: number; length: number}
export type ReviewTurn = {
  events: ReviewEvent[]
  evidence: {kind: string; ref?: string}[]
  measurement?: {
    source?: string
    state?: string
    first_progress_ms?: number | null
    first_answer_ms?: number | null
    first_backend_answer_ms?: number | null
    final_answer_ms?: number | null
    confirmed_answers?: number | null
    unknown_receipts?: number | null
    gaps?: string[]
  }
}
export type Review = {
  ticket: string
  context: string
  turns: string[]
  expect: string
  avoid: string
  A: ReviewTurn[]
  B: ReviewTurn[]
}
export type Progress = {
  format: 'ajie-preferences/1'
  saved_at: string
  current: string
  votes: {ticket: string; choice: Vote}[]
}

const object = (value: unknown): value is Values =>
  !!value && typeof value === 'object' && !Array.isArray(value)
const text = (value: unknown) => typeof value === 'string' && !!value.trim()
const keysWithin = (item: Values, fields: string[]) => Object.keys(item).every(key => fields.includes(key))
const ticket = (value: unknown): value is string => typeof value === 'string' && /^[a-f0-9]{16}$/.test(value)
const optionalStrings = (item: Values, keys: string[]) =>
  keys.every(key => item[key] == null || typeof item[key] === 'string')
const optionalNumbers = (item: Values, keys: string[]) =>
  keys.every(key => item[key] == null || Number.isFinite(item[key]))
const measurementTimes = ['first_progress_ms', 'first_answer_ms', 'first_backend_answer_ms',
  'final_answer_ms', 'confirmed_answers', 'unknown_receipts']
const measurementKeys = ['source', 'cohort', 'state', 'ingress_ns', 'end_ns', 'first_submission_ns',
  'first_answer_ns', 'unverified_receipts', 'late_receipts', 'gaps', 'first_answer_coverage',
  'final_answer_coverage', 'preparation_coverage', 'usage', 'text_check', ...measurementTimes]

function validEvent(event: unknown) {
  if (!object(event) || !text(event.kind)
      || !keysWithin(event, ['kind', 'text', 'at_ms', 'duration_ms', 'purpose', 'medium', 'stage', 'status',
        'verified', 'comparison', 'ref'])
      || !optionalStrings(event, ['text', 'purpose', 'medium', 'stage', 'status'])
      || !optionalNumbers(event, ['at_ms', 'duration_ms'])
      || (event.verified != null && typeof event.verified !== 'boolean')) return false
  if (event.kind !== 'text_compare') return !event.comparison
  const check = event.comparison
  return object(check) && text(check.category) && text(check.tail)
    && (!check.review || (Array.isArray(check.review) && check.review.every(text)))
    && (!check.changes || (Array.isArray(check.changes) && check.changes.every(change =>
      object(change) && text(change.op) && [change.reference, change.actual].every(location =>
        object(location) && ['part', 'char', 'length'].every(k => Number.isInteger(location[k]))))))
}

function validTurn(turn: unknown) {
  if (!object(turn) || !keysWithin(turn, ['events', 'evidence', 'measurement'])
      || !Array.isArray(turn.events) || !turn.events.every(validEvent)
      || !Array.isArray(turn.evidence) || !turn.evidence.every(ref =>
        object(ref) && keysWithin(ref, ['kind', 'ref']) && text(ref.kind)
          && (ref.ref == null || text(ref.ref)))) return false
  const m = turn.measurement
  return m == null || (object(m) && keysWithin(m, measurementKeys)
    && optionalStrings(m, ['source', 'state']) && optionalNumbers(m, measurementTimes)
    && (m.gaps == null || (Array.isArray(m.gaps) && m.gaps.every(text))))
}

function parseJson(source: string, error: string): unknown {
  try {
    return JSON.parse(source)
  } catch {
    throw new Error(error)
  }
}

export function readPacket(source: string): Review[] {
  const tickets = new Set<string>()
  const items: Review[] = []
  for (const [index, row] of source.replace(/^\uFEFF/, '').split(/\r?\n/).entries()) {
    if (!row.trim()) continue
    const prefix = '评审包第 ' + (index + 1) + ' 行'
    const item = parseJson(row, prefix + '不是有效的 JSON。请选择 review 文件。')
    if (!object(item) || !ticket(item.ticket)
        || !keysWithin(item, ['ticket', 'context', 'turns', 'expect', 'avoid', 'A', 'B'])
        || ![item.context, item.expect, item.avoid].every(text)
        || !Array.isArray(item.turns) || !item.turns.length || !item.turns.every(text)) {
      throw new Error(prefix + '与匿名评审格式不符。请只选择 review 文件。')
    }
    if (tickets.has(item.ticket)) throw new Error(prefix + '的匿名编号重复。')
    for (const side of ['A', 'B']) {
      const responses = item[side]
      if (!Array.isArray(responses) || responses.length !== item.turns.length || !responses.every(validTurn)) {
        throw new Error(prefix + '的 ' + side + ' 侧轮次或事件格式不符。')
      }
    }
    tickets.add(item.ticket)
    items.push(item as Review)
  }
  if (!items.length) throw new Error('评审包没有题目。')
  return items
}

export function readProgress(source: string, items: Review[]) {
  const data = parseJson(source.replace(/^\uFEFF/, ''), '进度文件不是有效的 JSON。')
  if (!object(data) || !keysWithin(data, ['format', 'saved_at', 'current', 'votes'])
      || data.format !== 'ajie-preferences/1' || !Array.isArray(data.votes)) {
    throw new Error('进度文件格式不匹配，请选择管理台导出的投票进度。')
  }
  if (typeof data.saved_at !== 'string' || !/^(?!0000)\d{4}-/.test(data.saved_at) || !Number.isFinite(Date.parse(data.saved_at))
      || new Date(data.saved_at).toISOString() !== data.saved_at) {
    throw new Error('进度文件中的保存时间无效。')
  }
  const choices = new Map<string, Vote>()
  for (const row of data.votes) {
    if (!object(row) || !keysWithin(row, ['ticket', 'choice']) || !ticket(row.ticket)
        || !(row.choice === null || (typeof row.choice === 'string' && Object.hasOwn(options, row.choice)))) {
      throw new Error('进度文件包含无效的投票记录。')
    }
    if (choices.has(row.ticket)) throw new Error('进度文件的匿名编号重复。')
    choices.set(row.ticket, row.choice as Vote)
  }
  const current = items.findIndex(item => item.ticket === data.current)
  if (current < 0 || choices.size !== items.length || !items.every(item => choices.has(item.ticket))) {
    throw new Error('这份进度与当前评审包不匹配，请核对评审轮次。')
  }
  return {current, votes: items.map(item => choices.get(item.ticket)!), saved: data.saved_at}
}

export function exportProgress(items: Review[], votes: Vote[], current: number): Progress {
  return {
    format: 'ajie-preferences/1',
    saved_at: new Date().toISOString(),
    current: items[current]!.ticket,
    votes: items.map(({ticket}, i) => ({ticket, choice: votes[i] ?? null})),
  }
}
