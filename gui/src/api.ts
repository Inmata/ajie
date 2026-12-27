export type Values = Record<string, unknown>
export type Persona = {name: string; voice: string; prompt: string}
export type Theme = 'system' | 'light' | 'dark'

export type Field = {
  key: string
  label: string
  type: 'bool' | 'text' | 'number' | 'select' | 'secret' | 'textarea' | 'list' | 'path' | 'json'
  group?: string
  help?: string
  apply: 'live' | 'reload' | 'restart' | 'stop'
  min?: number
  max?: number
  step?: number
  options?: string[]
  default?: unknown
  per_room?: boolean
}

export type RoomOverrides = Record<string, Record<string, number | null>>

export type PluginCounts = {
  handled: number
  dropped: number
  errors: number
  messages_pending?: number
  borrowed?: number
  model_requests?: number
  last_callback_at?: string | null
  last_callback_ms?: number | null
}

export type Plugin = PluginCounts & {
  name: string
  title: string
  description: string
  version: string
  source: 'builtin' | 'local'
  category: string
  enabled: boolean
  active: boolean
  state: 'active' | 'disabled' | 'failed' | 'missing' | 'busy' | 'draining' | 'ready'
  error: string
  missing: string[]
  requires: string[]
  dependencies?: string[]
  effective_rooms?: string[]
  scope_note?: string
  provides: string[]
  fields: Field[]
  settings: Values
  room_overrides?: RoomOverrides
  include_rooms: string[]
  exclude_rooms: string[]
}

export type Room = {id: string; name: string; enabled: boolean; images: boolean}
export type Task = {
  id: string
  time: string
  stage: string
  status: 'running' | 'success' | 'partial' | 'failed' | 'cancelled' | 'skipped' | 'pending' | 'ended'
  duration_ms: number | null
  first_answer_ms: number | null
  room: string
  summary: string
  model?: string
  issue?: string | null
  cancellable?: boolean
  label?: TraceRecord['label']
  todo?: TraceRecord['todo']
  frozen_at?: string | null
  question?: string
  answer?: string
}

export type TraceRef = Pick<Task, 'room' | 'id'>
export type WechatObservation = {
  sent: string
  first: string | null
  complete: string | null
  progress: string | null
  precision: 'minute' | 'second' | 'millisecond'
  no_answer: boolean
}
export type TraceRecord = {
  frozen_at: string | null
  version: string | null
  label: 'good' | 'issue' | null
  todo: 'open' | 'done' | null
  note: string
  observation: WechatObservation | null
}
export type TraceNode = {
  id: string
  wechat?: string
  events: string[]
  parents: string[]
  lane: string
  title: string
  status: 'ok' | 'failed' | 'skipped' | 'cancelled' | 'pending' | 'unknown'
  detail: string
  at: string | null
  start_ms: number | null
  duration_ms: number | null
  facts: {label: string; value: string}[]
}
type TraceReadout = {title: string; end: string; steps: {label: string; text: string; node: string | null}[]}
export type TraceFlow = {
  nodes: TraceNode[]
  gaps: {start_ms: number; duration_ms: number}[]
  markers: {kind: 'start' | 'progress' | 'first' | 'complete' | 'last'; title: string; at: string; ms: number; node: string}[]
  elapsed_ms: number | null
  first_ms: number | null
  complete_ms: number | null
  outcome: string
  diagnosis?: TraceReadout | null
  speech?: TraceReadout & {
    segments: {part: number; label: string; language: string; elapsed: string; retries: number; node: string; captured: boolean}[]
  } | null
  warnings: string[]
}
export type TraceScene = {
  state: 'off' | 'missing' | 'hidden' | 'visible'
  partial: boolean
  items: {event: string; kind: string; title: string; sections: {label: string; value: string}[]}[]
}
export type TraceDetail = {
  related?: {id: string; title: string; time: string}[]
  task: Task; flow: TraceFlow; scene: TraceScene; record: TraceRecord; incomplete: boolean; pending_write: boolean
}
export type TraceCatalog = {tasks: Task[]; next_before: number | null; notice: string; incomplete: boolean}
export type TraceMark = 'freeze' | 'good' | 'issue' | 'todo' | 'done' | 'forget'
export type TraceReplay = {
  baseline: string; candidate: string; steps: {title: string; before: string | null; after: string | null}[]
  limits: string[]
}

export type Guide = 'welcome' | 'profile' | 'model' | 'chat' | 'wechat' | 'ready' | 'home'
export type Announcement = {id: string; room: string; text: string; status: string; updated_at: string | null;
  attempts: number; queued: boolean; source: 'configured' | 'archived' | 'history'}
export type State = {
  guide?: Guide
  version: string
  profile: number
  chat_scope: string
  cleanup_pending: boolean
  plugin_version: number
  log_version: number
  configured: boolean
  theme: Theme
  revision: string
  running: boolean
  connected: boolean
  mode: 'wechat' | 'offline'
  account: string
  started_at: string | null
  error: string
  avatar: string
  data_dir: string
  config: Values
  presets: Record<string, Persona>
  fields: Field[]
  transcription: {
    state: 'stopped' | 'disabled' | 'waiting' | 'ready' | 'failed'
    rooms: number
    failure: '' | 'resources' | 'dependency' | 'io' | 'model'
  }
  groups: (Room & {members: number})[]
  plugins: Plugin[]
  tasks: Task[]
  logs: {time: string; level: string; message: string}[]
  metrics: {
    messages: number
    replies: number
    tokens: number | null
    usage: Usage
    model_attempts: number
    p50_ms: number | null
    p95_ms: number | null
    paired: number
    unpaired: number
    untimed: number
    coarse: number
    partial: number
    status: number
    unknown: number
    repeat: number
    usage_missing: number
    progress: number
    source: string
    notice: string
    incomplete: boolean
    trend: {time: string; messages: number; replies: number}[]
  }
  learning: {
    enabled: boolean
    running: boolean
    eligible_rooms: number
    pending: number | null
    last_success: string
    error: string
    version: string
    failures: number
    rooms: {
      id: string
      cursor: number
      last_success: string
      error: string
      pending: number
      failures: number
      failed_at: string
    }[]
  }
  backups: {id: string; time: string; size: number}[]
  restart_required: boolean
}

export type LiveView = 'status' | 'home' | 'tasks' | 'logs' | 'rooms' | 'memory' | 'plugins' | 'backups' | 'media'
export type LiveState = Partial<State> & {
  plugin_counts?: Record<string, PluginCounts>
}

export type ChatLine = {role: 'user' | 'assistant'; content: string}
export type Memory = {
  id: number; name: string; content: string; kind: string; updated_at: string; status: string; revision: number
}
export type MemoryDetail = {
  sources: {kind: string; time: string; message_id: number | null; speaker: string; text: string}[]
  edits: {action: string; edited_at: string; previous: string; replacement: string}[]
  more: boolean
}
type MemoryRef = {room: string; id: number; revision: number}
export type RoomPersona = {
  version: number; revision: number; name: string; spoken_name: string; voice: string
  creator: string; friend: string; prompt: string; supplement: string; max_chars: number
  versions: {version: number; text: string; created_at: string; source: string}[]
}
export type PersonaChange = {op: 'save'; text: string} | {op: 'activate'; version: number} | {op: 'rollback'}
export type RoomVoice = {voice: string; override: string | null; default_voice: string; choices: string[]}
export type Person = {id: number; name: string; aliases: string[]; wxid: string; relation: string; fixed_voice?: boolean}
export type Relation = 'creator' | 'friend' | 'clear_creator' | 'clear_friend'
export type FileItem = {kind: string; name: string; type: string; path: string; available: boolean; size: number}
export type TokenKind = 'input_tokens' | 'output_tokens' | 'cache_read_tokens' | 'cache_write_tokens'
export type Usage = Partial<Record<TokenKind, {tokens: number; reports: number}>>
export type TaskDetail = {
  task: Task
  events: {time: string; stage: string; kind?: string; key_step?: boolean; message: string;
    duration_ms?: number; lock_wait_ms?: number}[]
  truncated: boolean
  incomplete: boolean
  pending_write: boolean
  first_at: string | null
  timing: {name: string; duration_ms: number}[]
  usage: Usage
  models: (Record<TokenKind, number | null> & {time: string; requested: string | null; actual: string | null;
    purpose: string; status: string; duration_ms: number | null})[]
  tools: {time: string; name: string; result: string; cached: boolean; duration_ms: number | null}[]
}
export type ModelCall = {model: string; latency_ms: number}

type Inputs = {
  theme: {theme: Theme}
  save: {revision: string; changes: Values; groups?: Room[]}
  plugin: {
    name: string
    op: 'enable' | 'disable' | 'reload' | 'save' | 'remove'
    settings?: Values
    room_overrides?: RoomOverrides
    include_rooms?: string[]
    exclude_rooms?: string[]
    revision?: string
  }
  install: {path: string; trusted: true; name?: string}
  chat: {text: string; scope: string; history: ChatLine[]; persona?: Persona}
  room_persona: {room: string}
  preview_room_persona: {room: string; revision: number}
  change_room_persona: {room: string; revision: number} & PersonaChange
  change_member_voice: {room: string; id: number; wxid: string; enabled: boolean}
  room_voice: {room: string}
  change_room_voice: {room: string; voice: string | null}
  memories: {room: string; query?: string; limit?: number; forgotten?: boolean}
  memory_detail: MemoryRef & {page: number}
  edit_memory: MemoryRef & {content: string}
  forget_memory: MemoryRef
  restore_memory: MemoryRef
  people: {room: string; query?: string}
  person: {room: string} & (
    {op: 'bind'; wxid: string; name: string} |
    {op: 'rename'; id: number; name: string} |
    {op: 'alias'; id: number; alias: string} |
    {op: 'unbind' | Relation; id: number}
  )
  task: {id: string}
  trace_catalog: {room?: string; before?: number; saved?: boolean; day?: string; reveal?: true}
  trace_detail: TraceRef & {reveal?: true; show_note?: true}
  trace_mark: TraceRef & {op: TraceMark; note?: string}
  trace_observe: TraceRef & {observation: WechatObservation | null}
  trace_replay: TraceRef
  trace_evaluate: TraceRef
  trace_export: TraceRef
  cancel: {id: string}
  avatar: {data: string}
  restore: {id: string}
  guide: {step: Guide}
  persona_import: {persona: Values; preview: true}
  change_preset: {revision: string; label: string} & ({op: 'save'; persona: Persona} | {op: 'delete'})
}

export type SettingChange = {plugin?: string; key: string; before?: string | number | boolean | null; after?: string | number | boolean | null}
export type SettingRecord = {time: string; items: SettingChange[]}

type Outputs = {
  settings_history: {records: SettingRecord[]}
  test_model: ModelCall
  chat: ModelCall & {reply: string}
  memories: {items: Memory[]}
  memory_detail: MemoryDetail
  room_persona: RoomPersona
  preview_room_persona: {text: string; count: number; kept: number}
  change_room_persona: {version: number}
  room_voice: RoomVoice
  change_room_voice: RoomVoice
  change_member_voice: {fixed_voice: boolean}
  people: {items: Person[]}
  task: TaskDetail
  trace_catalog: TraceCatalog
  trace_detail: TraceDetail
  trace_mark: {message: string}
  trace_observe: {message: string}
  trace_replay: TraceReplay
  trace_evaluate: {compared: number; changed: number; missing: number; incomplete: boolean}
  trace_export: {path: string; message: string}
  voice_choices: {choices: string[]}
  media: {items: FileItem[]}
  guide: {guide: Guide}
  notice_credits: {credits: Record<string, string>}
  notices: {items: Announcement[]; archived: number}
  discover_models: {models: string[]}
  inspect_accounts: {accounts: string[]; message: string}
  export_diagnostics: {path: string}
  persona_export: {persona: Persona}
  persona_import: {persona: Persona}
  change_preset: {revision: string}
}

export type Action = keyof Inputs | 'start' | 'stop' | 'restart' | 'reconnect' | 'test_model' |
  'notices' | 'notice_credits' | 'discover_models' | 'inspect_accounts' |
  'voice_choices' | 'media' | 'learn' | 'backup' | 'export_diagnostics' | 'persona_export' | 'settings_history'
export type Input<A extends Action> = A extends keyof Inputs ? Inputs[A] : Record<string, never>
export type Output<A extends Action> = {message?: string} & (A extends keyof Outputs ? Outputs[A] : unknown)

export function sessionToken() {
  const fragment = new URLSearchParams(location.hash.slice(1))
  if (fragment.has('token')) {
    history.replaceState(null, '', location.pathname + location.search)
    sessionStorage.setItem('ajie.token', fragment.get('token')!)
  }
  return sessionStorage.getItem('ajie.token')
}

export function createApi(token: string | null) {
  async function request<T>(url: string, action?: unknown, previous?: State): Promise<T> {
    if (!token) throw new Error('请从桌面端重新打开管理台，获取本次连接凭据。')
    const headers = new Headers({'X-Ajie-Token': token})
    if (previous) {
      headers.set('X-Ajie-Profile', String(previous.profile))
      headers.set('X-Ajie-Plugins', String(previous.plugin_version))
      headers.set('X-Ajie-Logs', String(previous.log_version))
    }
    if (action) headers.set('Content-Type', 'application/json')
    let response: Response
    try {
      response = await fetch(url, {
        method: action ? 'POST' : 'GET',
        headers,
        body: action ? JSON.stringify(action) : undefined,
        cache: 'no-store',
        mode: 'same-origin',
        redirect: 'error',
      })
    } catch {
      throw new Error('无法连接本机服务。请检查桌面端是否在运行。')
    }
    if (response.status === 401 || response.status === 403) {
      throw new Error('当前会话已失效，请从桌面端重新打开管理台。')
    }
    const result = await response.json()
    if (!response.ok) throw new Error(result.error || '本机服务暂时无法完成操作。')
    return result
  }

  return {
    state: () => request<State>('/api/state'),
    live: (view: LiveView, previous: State) => request<LiveState>('/api/live?view=' + view, undefined, previous),
    post: <A extends Action>(action: A, data: Input<A>) =>
      request<Output<A>>('/api/action', {action, ...data}),
  }
}
