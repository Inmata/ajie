import {
  computed, inject, onMounted, onUnmounted, provide, reactive, ref,
  shallowRef, watch, type InjectionKey,
} from 'vue'
import {
  createApi, sessionToken, type Action, type ChatLine, type Input, type LiveView, type ModelCall, type State, type Theme,
  type TraceRef,
} from './api'

export const titles = {
  setup: '初次设置',
  home: '运行概览',
  announcements: '群公告',
  rooms: '群与成员',
  persona: '人格与试聊',
  models: '模型连接',
  plugins: '插件中心',
  memory: '群聊记忆',
  media: '媒体资源',
  tasks: '任务与诊断',
  trace: '回复追踪',
  review: '匿名评审',
  settings: '系统设置',
}

export type Route = keyof typeof titles
type Question = {title: string; body: string; ok: string; danger?: boolean}
type Notice = {text: string; error: boolean}

export const themes: Record<Theme, string> = { system: '跟随系统', light: '浅色', dark: '深色' }
const errorText = (e: unknown) => e instanceof Error ? e.message : '操作失败，请稍后重试。'
const consoleKey: InjectionKey<ReturnType<typeof createConsole>> = Symbol('console')

function createConsole() {
  const api = createApi(sessionToken())
  const snapshot = shallowRef<State>()
  const state = computed(() => snapshot.value!)
  const offline = ref('')
  const refreshing = ref(false)
  const pending = reactive(new Set<Action>())
  const notice = ref<Notice>()
  const question = ref<Question>()
  const route = ref<Route>('home')
  const section = ref('')
  const traceTarget = shallowRef<TraceRef>()
  const hidden = ref(document.hidden)
  const view = computed<LiveView>(() => {
    if (hidden.value) return 'status'
    switch (route.value) {
      case 'tasks': return section.value === '日志' ? 'logs' : 'tasks'
      case 'settings': return section.value === '备份与恢复' ? 'backups' : 'status'
      case 'home': case 'rooms': case 'memory': case 'plugins': case 'media': return route.value
      default: return 'status'
    }
  })
  const room = ref('')
  const trial = reactive({identity: '', history: [] as ChatLine[], input: '', sending: '', last: null as ModelCall | null})
  const theme = computed(() => snapshot.value?.theme || 'system')
  const modalCount = ref(0)
  let resolveQuestion: (result: boolean) => void
  let noticeTimer: number
  let interval: number
  let requestId = 0
  let polling = false
  let lastFull = 0
  const period = 5000
  const guards = new Set<() => boolean>()

  watch(theme, value => {
    document.documentElement.dataset.theme = value
  }, {immediate: true})

  function notify(text: string, error = false) {
    window.clearTimeout(noticeTimer)
    notice.value = {text, error}
    if (!error) noticeTimer = window.setTimeout(() => notice.value = undefined, 4500)
  }

  function ask(options: Question) {
    question.value = options
    return new Promise<boolean>(resolve => { resolveQuestion = resolve })
  }

  function answer(result: boolean) {
    question.value = undefined
    resolveQuestion(result)
  }

  async function update(live = false) {
    const id = ++requestId
    const previous = live && snapshot.value
    polling = !!previous
    refreshing.value = true
    try {
      let result: State
      if (previous) {
        const {plugin_counts, ...changes} = await api.live(view.value, previous)
        if (id !== requestId) return
        result = {...previous, ...changes}
        if (plugin_counts) {
          result.plugins = result.plugins.map(plugin => {
            const counts = plugin_counts[plugin.name]
            return counts ? {...plugin, ...counts} : plugin
          })
        }
        if (changes.config) lastFull = Date.now()
      } else {
        result = await api.state()
        if (id !== requestId) return
        lastFull = Date.now()
      }
      if (!snapshot.value && !result.running && (result.guide ? result.guide !== 'home' : !result.configured)) {
        route.value = 'setup'
      }
      if (!result.groups.some(group => group.id === room.value)) {
        room.value = result.groups.find(group => group.enabled)?.id || result.groups[0]?.id || ''
      }
      snapshot.value = result
      offline.value = ''
    } catch (e) {
      if (id === requestId) offline.value = errorText(e)
    } finally {
      if (id === requestId) refreshing.value = polling = false
    }
  }

  const refresh = () => update()
  watch(view, current => {
    // 换页时替换仍在路上的旧视图请求，完整快照可供所有页面共用。
    if (polling || (!refreshing.value && current !== 'status' && Date.now() - lastFull >= period)) void update(true)
  })

  async function run<A extends Action>(
    action: A, data: Input<A>, fallback = '', updateState = true,
  ) {
    if (pending.has(action)) return
    pending.add(action)
    notice.value = undefined
    try {
      const result = await api.post(action, data)
      if (updateState) await refresh()
      if (fallback) notify(result.message || fallback)
      return result
    } catch (e) {
      notify(errorText(e), true)
    } finally {
      pending.delete(action)
    }
  }

  const dirty = () => Array.from(guards).some(guard => guard())
  const discard = () => ask({
    title: '放弃未保存的修改？', body: '离开后将恢复为最后一次保存的内容。', ok: '放弃修改', danger: true,
  })

  async function go(page: Route, tab = '', force = false) {
    if (page === route.value && tab === section.value) return true
    if (!force && dirty() && !await discard()) return false
    if (page !== 'trace') traceTarget.value = undefined
    route.value = page
    section.value = tab
    notice.value = undefined
    return true
  }

  function openTrace({room, id}: TraceRef) {
    traceTarget.value = {room, id}
    return go('trace')
  }

  function beforeUnload(event: BeforeUnloadEvent) {
    if (dirty()) event.preventDefault()
  }

  function visibility() {
    hidden.value = document.hidden
  }

  onMounted(() => {
    void refresh()
    interval = window.setInterval(() => {
      if (!refreshing.value) void update(true)
    }, period)
    document.addEventListener('visibilitychange', visibility)
    window.addEventListener('beforeunload', beforeUnload)
  })

  onUnmounted(() => {
    window.clearInterval(interval)
    window.clearTimeout(noticeTimer)
    document.removeEventListener('visibilitychange', visibility)
    window.removeEventListener('beforeunload', beforeUnload)
  })

  return {
    state, offline, refreshing, pending, refresh, notice, notify,
    question, ask, answer, run, route, section, go, guards, discard,
    room, trial, theme, modalCount, hidden, traceTarget, openTrace, post: api.post,
  }
}

export function provideConsole() {
  const context = createConsole()
  provide(consoleKey, context)
  return context
}

export const useConsole = () => inject(consoleKey)!

export function guardChanges(guard: () => boolean) {
  const { guards } = useConsole()
  guards.add(guard)
  onUnmounted(() => guards.delete(guard))
}

export function useResult<T>() {
  const result = shallowRef<T>()
  const error = ref('')
  const busy = ref(false)
  let sequence = 0

  async function load(request?: () => Promise<T>) {
    const current = ++sequence
    error.value = ''
    if (!request) {
      busy.value = false
      result.value = undefined
      return
    }
    busy.value = true
    try {
      const data = await request()
      if (current === sequence) result.value = data
    } catch (e) {
      if (current === sequence) {
        error.value = errorText(e)
        result.value = undefined
      }
    } finally {
      if (current === sequence) busy.value = false
    }
  }

  return { result, error, busy, load }
}
