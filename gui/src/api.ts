export type Values = Record<string, unknown>
export type Theme = 'system' | 'light' | 'dark'

export type Field = {
  key: string
  label: string
  type: 'bool' | 'text' | 'number' | 'select' | 'secret' | 'textarea' | 'list' | 'path' | 'json'
  group?: string
  help?: string
  apply: 'live' | 'reload' | 'restart'
  min?: number
  max?: number
  step?: number
  options?: string[]
  default?: unknown
}

export type Plugin = {
  name: string
  title: string
  description: string
  version: string
  source: 'builtin' | 'local'
  category: string
  enabled: boolean
  active: boolean
  state: 'active' | 'disabled' | 'failed' | 'missing' | 'busy' | 'ready'
  error: string
  missing: string[]
  requires: string[]
  dependencies?: string[]
  effective_rooms?: string[]
  scope_note?: string
  provides: string[]
  handled: number
  dropped: number
  errors: number
  fields: Field[]
  settings: Values
  include_rooms: string[]
  exclude_rooms: string[]
}

export type Room = {id: string; name: string; enabled: boolean}
export type Task = {
  id: string
  time: string
  stage: string
  status: 'running' | 'success' | 'partial' | 'failed' | 'cancelled' | 'skipped' | 'pending'
  duration_ms: number | null
  first_answer_ms: number | null
  room: string
  summary: string
  model?: string
  cancellable?: boolean
}

export type State = {
  version: string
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
  fields: Field[]
  groups: (Room & {members: number})[]
  plugins: Plugin[]
  tasks: Task[]
  logs: {time: string; level: string; message: string}[]
  metrics: {
    messages: number
    replies: number
    tokens: number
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

export type ChatLine = {role: 'user' | 'assistant'; content: string}
export type Memory = {id: number; name: string; content: string; kind: string; updated_at: string; status: string}
export type Person = {id: number; name: string; aliases: string[]; wxid: string; relation: string}
export type Relation = 'creator' | 'friend' | 'clear_creator' | 'clear_friend'
export type FileItem = {name: string; type: string; path: string; available: boolean; size: number}
export type TaskDetail = {task: Task; events: {time: string; stage: string; message: string; duration_ms?: number}[]; truncated: boolean}
export type ModelCall = {model: string; latency_ms: number}

type Inputs = {
  theme: {theme: Theme}
  save: {revision: string; changes: Values; groups?: Room[]}
  plugin: {
    name: string
    op: 'enable' | 'disable' | 'reload' | 'save' | 'remove'
    settings?: Values
    include_rooms?: string[]
    exclude_rooms?: string[]
    revision?: string
  }
  install: {path: string; trusted: true; name?: string}
  chat: {text: string; history: ChatLine[]}
  memories: {room: string; query?: string; limit?: number}
  edit_memory: {room: string; id: number; content: string}
  forget_memory: {room: string; id: number}
  people: {room: string; query?: string}
  person: {room: string} & (
    {op: 'bind'; wxid: string; name: string} |
    {op: 'rename'; id: number; name: string} |
    {op: 'alias'; id: number; alias: string} |
    {op: 'unbind' | Relation; id: number}
  )
  task: {id: string}
  cancel: {id: string}
  avatar: {data: string}
  restore: {id: string}
  migrate: {path: string; preview: boolean}
  persona_import: {persona: Values; revision: string}
}

type Outputs = {
  test_model: ModelCall
  chat: ModelCall & {reply: string}
  memories: {items: Memory[]}
  people: {items: Person[]}
  task: TaskDetail
  media: {items: FileItem[]}
  migrate: {details?: string[]}
  export_diagnostics: {path: string}
  persona_export: {persona: Values}
}

export type Action = keyof Inputs | 'start' | 'stop' | 'restart' | 'reconnect' | 'test_model' |
  'media' | 'learn' | 'backup' | 'export_diagnostics' | 'persona_export'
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
  async function request<T>(action?: unknown): Promise<T> {
    if (!token) throw new Error('请从桌面端重新打开管理台，获取本次连接凭据。')
    const headers = new Headers({'X-Ajie-Token': token})
    if (action) headers.set('Content-Type', 'application/json')
    let response: Response
    try {
      response = await fetch(action ? '/api/action' : '/api/state', {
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
    state: () => request<State>(),
    post: <A extends Action>(action: A, data: Input<A>) =>
      request<Output<A>>({action, ...data}),
  }
}
