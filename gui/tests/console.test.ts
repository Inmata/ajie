import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import App from '../src/App.vue'
import type { Action, LiveState, State, Values, WechatObservation } from '../src/api'
import { replay, traceDetail, withScene } from './traceFixture'
import { fixtureTime, makeState, otherId, roomId, taskId } from './fixture'
import { exportProgress, readPacket, readProgress, type Progress, type Review } from '../src/review'

let app: ReturnType<typeof createApp>
let mounted = false
let state: State
let respond: (data: Values) => unknown
let live: (url: string) => LiveState | Promise<LiveState>
let offline: boolean
const requests: {url: string; headers: Headers; body?: Values}[] = []
const calls = (action: Action) => requests.flatMap(r => r.body?.action === action ? [r.body] : [])

beforeEach(() => {
  vi.useFakeTimers()
  sessionStorage.clear()
  localStorage.clear()
  document.body.innerHTML = '<div id="app"></div>'
  history.replaceState(null, '', '/#token=local-test')
  state = makeState()
  offline = false
  requests.length = 0
  respond = () => ({})
  live = () => state
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    const headers = new Headers(init.headers)
    const body = init.body ? JSON.parse(String(init.body)) : undefined
    requests.push({url, headers, body})
    if (offline) throw new TypeError('offline')
    const result = body ? await respond(body) : url.startsWith('/api/live?') ? await live(url) : state
    const reply = body?.action === 'room_voice' && result && !(result instanceof Response) &&
      typeof result === 'object' && !('choices' in result)
      ? {voice: '星瞳', override: null, default_voice: '星瞳', choices: []}
      : result
    return reply instanceof Response ? reply : Response.json(reply)
  })
  // jsdom 尚未实现浏览器原生对话框和滚动布局。
  HTMLElement.prototype.scrollTo = () => {}
  HTMLElement.prototype.scrollIntoView = () => {}
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  app = createApp(App)
})

afterEach(() => {
  if (mounted) app.unmount()
  mounted = false
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

async function settle(ms = 0) {
  await vi.advanceTimersByTimeAsync(ms)
  await nextTick()
}
async function mount() {
  app.mount('#app')
  mounted = true
  await settle()
}
function element<T extends HTMLElement = HTMLElement>(selector: string): T {
  const result = document.querySelector<T>(selector)
  if (!result) throw new Error('缺少元素 ' + selector)
  return result
}
const page = () => document.body.textContent || ''
function button(text: string, scope = 'body') {
  const buttons = Array.from(element(scope).querySelectorAll('button'))
  const result = buttons.find(item => item.textContent?.trim() === text || item.getAttribute('aria-label') === text)
  if (!result) throw new Error('缺少按钮 ' + text + '。可选 ' + buttons.map(b => b.textContent).join('、'))
  return result
}
async function click(text: string, scope?: string) {
  const item = button(text, scope)
  expect(item.disabled, text + '当前不可用').toBe(false)
  item.click()
  await settle()
}
async function enter(selector: string, value: string) {
  const field = element<HTMLInputElement>(selector)
  field.value = value
  field.dispatchEvent(new Event(field.tagName === 'SELECT' ? 'change' : 'input', {bubbles: true}))
  await settle()
}

it('只用同源请求头传递入口令牌，断线不覆盖已有页面，恢复后取新状态', async () => {
  await mount()
  expect(location.hash).toBe('')
  expect(requests[0]?.url).toBe('/api/state')
  expect(requests[0]?.headers.get('X-Ajie-Token')).toBe('local-test')
  expect(page()).toContain('3.4 秒')
  expect(document.querySelectorAll('.bars button')).toHaveLength(24)
  offline = true
  await settle(5000)
  expect(page()).toContain('显示上次的状态')
  expect(page()).toContain('离线任务记录')
  offline = false
  state.metrics.p50_ms = 900
  await settle(5000)
  expect(page()).toContain('900 毫秒')
  expect(page()).not.toContain('显示上次的状态')
  await click('启动微信服务')
  expect(calls('start')).toHaveLength(1)
  expect(requests.at(-2)?.headers.get('X-Ajie-Token')).toBe('local-test')
  expect(requests.at(-1)?.url).toBe('/api/state')
})

it('启动前列出待发群和内容，取消不启动，跳过已发记录与未确认公告', async () => {
  const info = {room: roomId, text: '第一条公告', id:'one'}
  state.config['maintenance.announcements'] = [info]
  state.config['maintenance.startup_greeting'] = {room: roomId, text:'各位早'}
  const record = (status: string, text: string) => ({...info, status, text, queued:true})
  respond = data => data.action === 'notices' ? {
    items:[record('pending','第一条公告'), record('sent','已发的正文'), record('unknown','没有确认的正文')],
  } : {}
  await mount()
  await click('启动微信服务')
  const content = element('dialog').textContent
  expect(content).toContain('测试一群')
  expect(content).toContain('第一条公告')
  expect(content).toContain('1 条公告结果待核实')
  expect(content).not.toContain('已发的正文')
  expect(content).not.toContain('各位早')
  await click('取消')
  expect(calls('start')).toHaveLength(0)
  respond = data => data.action === 'notices' ? {items:[record('sent','已发的正文')]} : {}
  await click('启动微信服务')
  expect(element('dialog').textContent).toContain('各位早')
  await click('确认启动')
  expect(calls('start')).toHaveLength(1)
})

it('启动前遇到缺项可直接进入相应页面', async () => {
  state.groups = []
  await mount()
  await click('选择要启用的群')
  expect(element('h1').textContent).toBe('群与成员')
  expect(calls('start')).toHaveLength(0)
})

it('无会话凭据时提示从桌面打开，保持本机服务未调用', async () => {
  history.replaceState(null, '', '/')
  await mount()
  expect(requests).toHaveLength(0)
  expect(page()).toContain('请从桌面端重新打开管理台')
})

it('五秒轮询只请求当前视图，轻量结果保留配置和草稿，主动刷新仍取完整快照', async () => {
  live = () => ({theme: 'dark', running: true, connected: true, log_version: 12})
  await mount()
  await click('模型连接')
  await enter('[name="llm.model"]', '仍在编辑')
  await settle(10000)
  expect(requests.map(r => r.url)).toEqual(['/api/state', '/api/live?view=status', '/api/live?view=status'])
  const headers = requests.at(-1)!.headers
  expect(headers.get('X-Ajie-Token')).toBe('local-test')
  expect(headers.get('X-Ajie-Profile')).toBe('1')
  expect(headers.get('X-Ajie-Plugins')).toBe('0')
  expect(headers.get('X-Ajie-Logs')).toBe('12')
  expect(document.documentElement.dataset.theme).toBe('dark')
  expect(page()).toContain('offline-fixture')
  expect(element<HTMLInputElement>('[name="llm.model"]').value).toBe('仍在编辑')
  await click('刷新状态')
  expect(requests.at(-1)?.url).toBe('/api/state')
  expect(element<HTMLInputElement>('[name="llm.model"]').value).toBe('仍在编辑')
})

it('任务与日志分开读取，迟到的旧页面响应不会覆盖新页面状态', async () => {
  let finish: (result: LiveState) => void = () => {}
  live = url => url.endsWith('logs')
    ? {theme: 'light', logs: [{time: fixtureTime, level: 'INFO', message: '新日志'}]}
    : new Promise(resolve => { finish = resolve })
  await mount()
  await click('任务与诊断')
  await settle(5000)
  expect(requests.at(-1)?.url).toBe('/api/live?view=tasks')
  await click('日志')
  expect(requests.at(-1)?.url).toBe('/api/live?view=logs')
  expect(page()).toContain('新日志')
  finish({theme: 'dark', logs: []})
  await settle()
  expect(document.documentElement.dataset.theme).toBe('light')
  expect(page()).toContain('新日志')
  live = () => ({})
  await click('运行概览')
  expect(requests.at(-1)?.url).toBe('/api/live?view=home')
  await click('系统设置')
  await click('备份与恢复')
  expect(requests.at(-1)?.url).toBe('/api/live?view=backups')
})

it('插件计数和忙碌状态轮询保留当前参数草稿', async () => {
  const plugin = state.plugins[0]!
  live = () => ({plugin_counts: {[plugin.name]: {
    handled: 81, errors: 2, dropped: 1, messages_pending: 3, borrowed: 1, model_requests: 7,
    last_callback_at: '2026-12-20T08:45:03', last_callback_ms: 0.451,
  }}})
  await mount()
  await click('插件中心')
  element('.plugin-link').click()
  await settle(5000)
  expect(requests.at(-1)?.url).toBe('/api/live?view=plugins')
  const facts = element('dialog .facts').textContent
  for (const part of ['已处理81', '未完成消息3', '服务借用中1', '模型请求7', '12/20 08:45:03', '不到 1 毫秒']) expect(facts).toContain(part)
  await click('插件参数')
  await enter('[name="count"]', '4')
  live = () => ({plugins: [{...plugin, state: 'busy', active: true}], plugin_version: 2})
  await settle(5000)
  expect(element('dialog .mark').classList.contains('busy')).toBe(true)
  expect(element<HTMLInputElement>('[name="count"]').value).toBe('4')
})

it('窗口隐藏时只维持连接，重新可见立即取当前页面动态数据', async () => {
  live = () => ({})
  await mount()
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
  try {
    document.dispatchEvent(new Event('visibilitychange'))
    await settle(5000)
    expect(requests.at(-1)?.url).toBe('/api/live?view=status')
    hidden.mockReturnValue(false)
    document.dispatchEvent(new Event('visibilitychange'))
    await settle()
    expect(requests.at(-1)?.url).toBe('/api/live?view=home')
  } finally {
    hidden.mockRestore()
  }
})

it('首次配置只提交改动的模型值，保存后不自动启动微信', async () => {
  state.configured = false
  respond = data => {
    state.configured = true
    Object.assign(state.config, data.changes)
    return {}
  }
  await mount()
  expect(page()).not.toContain('重启生效')
  expect(page()).not.toContain('保存后自动重载')
  await click('认识一下')
  await click('继续')
  await enter('[name="llm.model"]', 'offline-trial')
  await click('保存并继续')
  expect(page()).toContain('本机试聊')
  await click('继续')
  await click('继续')
  await click('完成并进入管理台')
  expect(calls('guide').map(body => body.step)).toEqual(['profile','model','chat','wechat','ready','home'])
  expect(calls('save')).toEqual([{action: 'save', revision: 'r1', changes: {'llm.model': 'offline-trial'}}])
  expect(calls('start')).toHaveLength(0)
  expect(page()).toContain('运行概览')
  expect(page()).toContain('offline-trial')
})

it('轮询保留模型草稿，外部改动阻止覆盖，清除密钥需确认', async () => {
  await mount()
  await click('模型连接')
  expect(page().match(/保存后自动重载/g)).toHaveLength(1)
  expect(element<HTMLInputElement>('[name="llm.api_key"]').value).toBe('')
  await enter('[name="llm.model"]', 'draft')
  await settle(5000)
  expect(element<HTMLInputElement>('[name="llm.model"]').value).toBe('draft')
  expect(button('测试连接').disabled).toBe(true)
  state.revision = 'r2'
  state.config['llm.model'] = 'changed'
  await settle(5000)
  expect(page()).toContain('配置已在别处修改')
  expect(button('保存修改').disabled).toBe(true)
  await click('重新加载')
  await click('放弃修改')
  expect(element<HTMLInputElement>('[name="llm.model"]').value).toBe('changed')
  await click('清除')
  await click('保存修改')
  expect(calls('save')).toHaveLength(0)
  await click('清除并保存')
  expect(calls('save')[0]).toEqual({action: 'save', revision: 'r2', changes: {'llm.api_key': null}})
})

it('测试连接期间保存了另一个地址，旧接口的回包不能给新配置报成功', async () => {
  let finish!: () => void
  respond = data => {
    if (data.action === 'save') {
      Object.assign(state.config, data.changes)
      state.revision = 'r2'
      return {}
    }
    const reply = {model: '同名模型', latency_ms: 321}
    if (calls('test_model').length === 1) return new Promise(resolve => { finish = () => resolve(reply) })
    return reply
  }
  await mount()
  await click('模型连接')
  await click('测试连接')
  await enter('[name="llm.base_url"]', 'https://new.invalid')
  await click('保存修改')
  finish()
  await settle()
  expect(page()).not.toContain('321 毫秒')
  expect(page()).not.toContain('模型已响应')
  expect(page()).toContain('请重新测试连接')
  await click('测试连接')
  expect(page()).toContain('321 毫秒')
  expect(page()).toContain('模型已响应')
})

it('单项恢复默认值先放到草稿，保存时只应用当前设置', async () => {
  state.fields.find(f => f.key === 'test.extra')!.default = 0
  await mount()
  await click('系统设置')
  await click('测试扩展')
  const select = '[aria-label="未知扩展字段恢复默认值"]'
  const input = () => element<HTMLInputElement>('[name="test.extra"]').value
  element(select).click()
  await settle()
  expect(input()).toBe('0')
  expect(calls('save')).toHaveLength(0)
  await click('撤销修改')
  await click('放弃修改', 'dialog')
  expect(input()).toBe('3')
  element(select).click()
  await settle()
  await click('保存修改')
  expect(calls('save')[0]?.changes).toEqual({'test.extra': 0})
})

it('修改记录关联配置名和插件字段，隐藏文本值，支持检索', async () => {
  respond = () => ({records: [{time: fixtureTime, items: [
    {key: 'test.extra', before: 2, after: 4},
    {key: 'persona.prompt'},
    {plugin: state.plugins[0]!.name, key: 'count'},
  ]}]})
  await mount()
  await click('系统设置')
  expect(calls('settings_history')).toHaveLength(0)
  await click('修改记录')
  expect(page()).toContain('2 → 4')
  expect(page()).toContain('人格设定')
  expect(page()).toContain('数量')
  await enter('[aria-label="查找设置项或插件"]', '未知扩展')
  expect(page()).toContain('未知扩展字段')
  expect(page()).not.toContain('人格设定')
  expect(page()).not.toContain('数量')
  expect(calls('settings_history')).toHaveLength(1)
})

it('无法保存时保留草稿并支持取消离开页面', async () => {
  respond = () => Response.json({error: '输入值不合适'}, {status: 400})
  await mount()
  await click('系统设置')
  await click('测试扩展')
  expect(page().match(/即时生效/g)).toHaveLength(1)
  await enter('[name="test.extra"]', '4')
  await click('保存修改')
  expect(calls('save')[0]?.changes).toEqual({'test.extra': 4})
  expect(page()).toContain('输入值不合适')
  await click('群与成员')
  await click('取消')
  expect(element<HTMLInputElement>('[name="test.extra"]').value).toBe('4')
})

it('停用中展示收尾状态，完成前不允许再启用或修改群聊', async () => {
  state.plugins = [{...state.plugins[0]!, state: 'draining', active: false, enabled: false}]
  await mount()
  await click('插件中心')
  expect(element<HTMLInputElement>('.plugin-item [role="switch"]').disabled).toBe(true)
  expect(element('.plugin-item .mark').textContent).toBe('正在停用')
  element('.plugin-link').click()
  await settle()
  expect(button('正在停用', 'dialog').disabled).toBe(true)
  expect(button('重载', 'dialog').disabled).toBe(true)
  expect(page()).toContain('正在完成已接任务')
  await click('适用群聊')
  expect(element<HTMLSelectElement>('dialog #scope').disabled).toBe(true)
})

it('指令插件按发言人限制，名单可从已启用群的本机档案勾选', async () => {
  state.plugins[0]!.fields.push(
    {key: 'sender_scope', type: 'select', label: '可用成员', options: ['全部成员', '仅维护者', '指定成员'], default: '全部成员', apply: 'reload'},
    {key: 'sender_ids', type: 'list', label: '成员微信 ID', default: [], apply: 'reload'},
  )
  respond = data => data.action === 'people' ? {items: [
    {name: '测试成员', id: 10, wxid: 'wxid_example_test'},
    {name: '未绑定', id: 11, wxid: ''},
  ]} : {}
  await mount()
  await click('插件中心')
  element('.plugin-link').click()
  await settle()
  await click('适用群聊')
  await enter('[name="sender_scope"]', '仅维护者')
  expect(page()).toContain('尚未设置维护者')
  await enter('[name="sender_scope"]', '指定成员')
  expect(button('保存修改').disabled).toBe(true)
  expect(calls('people')).toHaveLength(0)
  await enter('#picker-room', roomId)
  expect(calls('people')[0]?.room).toBe(roomId)
  expect(document.querySelectorAll('.bound-people input')).toHaveLength(1)
  element('.bound-people input').click()
  await settle()
  expect(element<HTMLTextAreaElement>('[name="sender_ids"]').value).toBe('wxid_example_test')
  await click('保存修改')
  expect(calls('plugin')[0]?.settings).toEqual({sender_scope: '指定成员', sender_ids: ['wxid_example_test']})
})

it('插件详情合并群选择与动态字段，只提交本次变更项', async () => {
  await mount()
  await click('插件中心')
  element('.plugin-link').click()
  await settle()
  await click('插件参数')
  await enter('[name="count"]', '4')
  await enter('[name="aliases"]', '甲\n乙')
  await enter('[name="rules"]', 'bad')
  expect(button('保存修改').disabled).toBe(true)
  await enter('[name="rules"]', '{"one":true}')
  await click('适用群聊')
  element('dialog input[type="checkbox"][value="' + otherId + '"]').click()
  await settle()
  await click('保存修改')
  expect(calls('plugin')[0]).toEqual({
    action: 'plugin', name: 'fixture-extension', op: 'save', revision: 'r1',
    settings: {count: 4, aliases: ['甲', '乙'], rules: {one: true}},
    include_rooms: [], exclude_rooms: [otherId],
  })
  expect(page()).toContain('插件设置已保存')
  await click('完成', 'dialog')
  element('.plugin-link').click()
  await settle()
  expect(element('dialog').textContent).not.toContain('插件设置已保存')
})

async function openRouting(enabled = false, rooms: string[] = []) {
  state.plugins = [{...state.plugins[0]!, name: 'mention_chat', source: 'builtin', fields: [
    {key: 'contextual_routing', type: 'bool', label: '按上下文判断回应对象', apply: 'reload'},
    {key: 'contextual_rooms', type: 'list', label: '判断回应对象的群', apply: 'reload', default: []},
    {key: 'contextual_model', type: 'text', label: '上下文判断模型', apply: 'reload', default: '判断模型'},
  ], settings: {contextual_routing: enabled, contextual_rooms: rooms}}]
  await mount()
  await click('插件中心')
  element('.plugin-link').click()
  await settle()
  await click('插件参数')
}

it('上下文判断只提交手动勾选的可用群，适用群聊变更后同步校验', async () => {
  await openRouting()
  element('[name="contextual_routing"]').click()
  await settle()
  expect(page()).toContain('勾选至少一个适用群聊')
  expect(button('保存修改').disabled).toBe(true)
  expect(element<HTMLInputElement>(`[name="contextual_rooms"][value="${otherId}"]`).disabled).toBe(true)
  const group = element<HTMLInputElement>(`[name="contextual_rooms"][value="${roomId}"]`)
  expect(group.checked).toBe(false)
  group.click()
  await settle()
  expect(button('保存修改').disabled).toBe(false)
  await click('适用群聊')
  const scope = element<HTMLInputElement>(`dialog input:not([name])[value="${roomId}"]`)
  scope.click()
  await settle()
  expect(button('保存修改').disabled).toBe(true)
  scope.click()
  await settle()
  await click('保存修改')
  expect(calls('plugin')[0]?.settings).toEqual({contextual_routing: true, contextual_rooms: [roomId]})
})

it('已开启判断但没有可用群时可直接关闭，无须手填群号', async () => {
  state.groups = []
  await openRouting(true)
  expect(page()).toContain('请先启用群')
  element('[name="contextual_routing"]').click()
  await settle()
  await click('保存修改')
  expect(calls('plugin')[0]?.settings).toEqual({contextual_routing: false})
})

it('整数限制和小数秒使用同一套设置表单', async () => {
  state.fields = [...state.fields,
    {group: '模型', key: 'llm.max_tokens', type: 'number', label: '回复上限', min: 128, max: 4096, step: 1, apply: 'reload'},
    {group: '模型', key: 'llm.timeout_seconds', type: 'number', label: '超时', min: 1, max: 60, apply: 'reload'},
  ]
  await mount()
  await click('模型连接')
  await click('超时与用量')
  expect(page()).toContain('128–4096 仅限整数')
  await enter('[name="llm.max_tokens"]', '128.5')
  expect(page()).toContain('请填写整数')
  expect(button('保存修改').disabled).toBe(true)
  await enter('[name="llm.max_tokens"]', '128')
  await enter('[name="llm.timeout_seconds"]', '1.125')
  await click('保存修改')
  expect(calls('save')[0]?.changes).toEqual({'llm.max_tokens': 128, 'llm.timeout_seconds': 1.125})
})

it('上下文群可以单独恢复为空，只更新草稿且仍要求选择启用群', async () => {
  await openRouting(true, [roomId])
  const reset = '[aria-label="判断回应对象的群恢复默认值"]'
  element(reset).click()
  await settle()
  expect(element<HTMLInputElement>(`[name="contextual_rooms"][value="${roomId}"]`).checked).toBe(false)
  expect(button('保存修改').disabled).toBe(true)
  expect(calls('plugin')).toHaveLength(0)
  element('[name="contextual_routing"]').click()
  await settle()
  await click('保存修改')
  expect(calls('plugin')[0]?.settings).toEqual({contextual_routing: false, contextual_rooms: []})
})

it('原来授权的群停用后仍可取消选择，不会自动授权新群', async () => {
  await openRouting(true, [otherId])
  const old = element<HTMLInputElement>(`[name="contextual_rooms"][value="${otherId}"]`)
  const active = element<HTMLInputElement>(`[name="contextual_rooms"][value="${roomId}"]`)
  expect(old.checked).toBe(true)
  expect(active.checked).toBe(false)
  old.click()
  await settle()
  expect(button('保存修改').disabled).toBe(true)
  active.click()
  await settle()
  await click('保存修改')
  expect(calls('plugin')[0]?.settings).toEqual({contextual_rooms: [roomId]})
})

it('同一表单仅限制需要停机的改动，取消或确认停止都保留草稿', async () => {
  state.running = true
  state.fields = [...state.fields,
    {group: '微信', key: 'wechat.reconnect_seconds', type: 'number', label: '重连间隔', apply: 'restart'},
  ]
  respond = data => {
    if (data.action === 'stop') state.running = false
    return {}
  }
  await mount()
  await click('系统设置')
  await click('微信')
  await enter('[name="wechat.reconnect_seconds"]', '1.5')
  expect(button('保存修改').disabled).toBe(false)
  await enter('[name="wechat.owner"]', 'wxid_first')
  expect(page()).toContain('保存前需停止服务')
  expect(button('保存修改').disabled).toBe(true)
  element('form.form-area').dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}))
  await settle()
  await click('停止')
  await click('取消', 'dialog')
  expect(calls('stop')).toHaveLength(0)
  expect(element<HTMLInputElement>('[name="wechat.owner"]').value).toBe('wxid_first')
  await click('停止')
  await click('停止运行', 'dialog')
  expect(calls('save')).toHaveLength(0)
  expect(element<HTMLInputElement>('[name="wechat.owner"]').value).toBe('wxid_first')
  await enter('[name="wechat.owner"]', 'wxid_second')
  await click('保存修改')
  expect(calls('save')[0]?.changes).toEqual({'wechat.owner': 'wxid_second', 'wechat.reconnect_seconds': 1.5})
  expect(calls('start')).toHaveLength(0)
})

it('群名可运行中编辑，群收发范围修改保留到停止后再保存', async () => {
  state.running = true
  respond = data => {
    if (data.action === 'stop') state.running = false
    return {items: []}
  }
  await mount()
  await click('群与成员')
  expect(element<HTMLInputElement>('[aria-label="启用测试一群"]').disabled).toBe(true)
  expect(button('移除群聊').disabled).toBe(true)
  await click('编辑群聊')
  await enter('#room-name', '测试群改名')
  expect(button('保存群聊').disabled).toBe(false)
  element('#room-edit .field input[role="switch"]').click()
  await settle()
  expect(button('保存群聊').disabled).toBe(true)
  element('#room-edit [role="switch"]').click()
  await settle()
  expect(button('保存群聊').disabled).toBe(true)
  await click('停止', '#room-edit')
  await click('停止运行', 'dialog:last-of-type')
  expect(calls('save')).toHaveLength(0)
  expect(element<HTMLInputElement>('#room-name').value).toBe('测试群改名')
  await click('保存群聊')
  expect(calls('save')[0]?.groups).toContainEqual({id: roomId, name: '测试群改名', enabled: false, images: false})
})

it('安装可信插件需要勾选、核对来源和明确确认', async () => {
  await mount()
  await click('插件中心')
  await click('安装插件')
  await enter('#plugin-path', 'D:\\fixture-directory')
  expect(button('安装插件', 'dialog').disabled).toBe(true)
  element('dialog input[type=checkbox]').click()
  await settle()
  await click('安装插件', 'dialog')
  expect(calls('install')).toHaveLength(0)
  await click('安装插件', 'dialog:last-of-type')
  expect(calls('install')).toEqual([{action: 'install', path: 'D:\\fixture-directory', trusted: true}])
})

it('成员别名和关系限定在所选群，切换群后按新群重新查询', async () => {
  state.groups[1]!.enabled = true
  respond = data => data.action === 'people' ? {items: [
    {id: 9, wxid: 'wxid_test_only', name: '虚构甲', relation: '', aliases: ['别称甲']},
  ]} : {}
  await mount()
  await click('群与成员')
  element('.member-row').click()
  await settle()
  await enter('[aria-label="新别名"]', '别称乙')
  await click('添加')
  await enter('[aria-label="要更新的关系"]', 'friend')
  await click('应用')
  await click('设为挚友')
  expect(calls('person')).toEqual([
    {action: 'person', room: roomId, id: 9, op: 'alias', alias: '+别称乙'},
    {action: 'person', room: roomId, id: 9, op: 'friend'},
  ])
  await click('关闭')
  element('.room-item:nth-child(2) button').click()
  await settle()
  expect(calls('people').at(-1)?.room).toBe(otherId)
})

it('群详情区分继承和覆盖，清除设置只更新当前群', async () => {
  state.groups[1]!.enabled = true
  const overrides = new Map<string, string>()
  respond = data => {
    if (data.action === 'people') return {items: []}
    const room = String(data.room)
    if (data.action === 'change_room_voice') {
      if (data.voice === null) overrides.delete(room)
      else overrides.set(room, String(data.voice))
    }
    const override = overrides.get(room) || null
    return {voice: override || '星瞳', override, default_voice: '星瞳', choices: ['星瞳', '炫神']}
  }
  await mount()
  await click('群与成员')
  expect(page()).toContain('当前 星瞳 · 继承全局默认')
  await enter('[aria-label="本群音色"]', '炫神')
  await click('保存群音色')
  expect(page()).toContain('当前 炫神 · 本群覆盖')
  element('.room-item:nth-child(2) button').click()
  await settle()
  expect(page()).toContain('当前 星瞳 · 继承全局默认')
  element('.room-item:nth-child(1) button').click()
  await settle()
  await enter('[aria-label="本群音色"]', '')
  await click('保存群音色')
  expect(page()).toContain('当前 星瞳 · 继承全局默认')
  expect(calls('change_room_voice')).toEqual([
    {action: 'change_room_voice', room: roomId, voice: '炫神'},
    {action: 'change_room_voice', room: roomId, voice: null},
  ])
})

it('已留历史的群聊停用前说明会清掉的追踪资料，取消时保持启用', async () => {
  state.config['logs.trace'] = true
  state.config['members.history_enabled'] = true
  await mount()
  await click('群与成员')
  const selector = '[aria-label="启用测试一群"]'
  element(selector).click()
  await settle()
  expect(element('dialog').textContent).toContain('回复追踪现场、收藏、待办和微信收件记录')
  await click('取消', 'dialog')
  expect(calls('save')).toHaveLength(0)
  element(selector).click()
  await settle()
  await click('停用并清除', 'dialog')
  expect(calls('save')).toHaveLength(1)
  expect(calls('save')[0]?.groups).toContainEqual(expect.objectContaining({id: roomId, enabled: false}))
})

it('群音色未保存时，切页、切群和停用当前群都能取消并保留选择', async () => {
  state.groups[1]!.enabled = true
  respond = data => data.action === 'room_voice'
    ? {voice: '星瞳', override: null, default_voice: '星瞳', choices: ['星瞳', '清音']}
    : {items: []}
  await mount()
  await click('群与成员')
  const selector = '[aria-label="本群音色"]'
  const other = '.room-item:nth-child(2) button'
  await enter(selector, '清音')
  await click('模型连接')
  await click('取消')
  expect(element<HTMLSelectElement>(selector).value).toBe('清音')
  for (const trigger of [other, '[aria-label="启用测试一群"]']) {
    element(trigger).click()
    await settle()
    await click('取消')
    expect(element<HTMLSelectElement>(selector).value).toBe('清音')
  }
  expect(calls('save')).toHaveLength(0)
  element(other).click()
  await settle()
  await click('放弃修改')
  expect(calls('room_voice').at(-1)?.room).toBe(otherId)
  expect(element<HTMLSelectElement>(selector).value).toBe('')
  expect(calls('change_room_voice')).toHaveLength(0)
})

it('群学习进度保留每群游标与连续失败，修订和忘记各自绑定同一条记录', async () => {
  respond = data => data.action === 'memories' ? {items: [
    {id: 7, name: '虚构乙', content: '待修订', kind: '喜好', updated_at: fixtureTime, status: 'candidate'},
  ]} : {}
  await mount()
  await click('群聊记忆')
  element('summary').click()
  expect(page()).toContain('游标 72')
  expect(page()).toContain('连续失败 1 次')
  expect(page()).toContain('待确认')
  await click('修订记忆虚构乙')
  await enter('#memory-text', '已修订')
  await click('保存修订')
  await click('忘记记忆虚构乙')
  expect(calls('forget_memory')).toHaveLength(0)
  await click('确认忘记')
  expect(calls('edit_memory')).toEqual([{action: 'edit_memory', room: roomId, id: 7, content: '已修订'}])
  expect(calls('forget_memory')).toEqual([{action: 'forget_memory', room: roomId, id: 7}])
})

it('群人格展示生效文本，回退后仍能切回原版本，编辑只保存本群补充', async () => {
  let version = 2
  let revision = 8
  const versions = [
    {version: 2, text: '常聊天文', source: 'manual', created_at: fixtureTime},
    {version: 1, text: '常聊棋局', source: 'legacy', created_at: fixtureTime},
  ]
  respond = data => {
    if (data.action === 'change_room_persona') {
      version = data.op === 'rollback' ? version - 1 : data.op === 'activate' ? Number(data.version) : version + 1
      if (data.op === 'save') versions.unshift({version, text: String(data.text), source: 'manual', created_at: fixtureTime})
      revision++
      return {version}
    }
    const supplement = versions.find(v => v.version === version)?.text || ''
    return {version, revision, versions, supplement, prompt: '<em>本群设定</em>' + supplement,
      voice: '本群音色', name: '示例', spoken_name: '示例', creator: '小松', friend: '小枣', max_chars: 400}
  }
  await mount()
  await click('人格与试聊')
  expect(calls('room_persona')).toHaveLength(0)
  await click('各群人格与历史版本')
  expect(calls('room_persona')).toEqual([{action: 'room_persona', room: roomId}])
  expect(page()).toContain('小松')
  expect(page()).toContain('小枣')
  expect(page()).toContain('来源未知')
  expect(page()).toContain('<em>本群设定</em>常聊天文')
  expect(document.querySelector('dialog em')).toBeNull()
  await click('恢复上一版')
  expect(calls('change_room_persona')).toHaveLength(0)
  await click('确认切换')
  expect(element<HTMLTextAreaElement>('#room-persona').value).toBe('常聊棋局')
  await click('启用第 2 版')
  await click('确认切换')
  await enter('#room-persona', '爱看猎户座')
  expect(button('恢复上一版').disabled).toBe(true)
  await click('保存为新版本')
  expect(page()).toContain('当前生效 · 第 3 版')
  expect(calls('change_room_persona')).toEqual([
    {action: 'change_room_persona', room: roomId, revision: 8, op: 'rollback'},
    {action: 'change_room_persona', room: roomId, revision: 9, op: 'activate', version: 2},
    {action: 'change_room_persona', room: roomId, revision: 10, op: 'save', text: '爱看猎户座'},
  ])
  expect(calls('save')).toHaveLength(0)
})

it('试生成群人格要先确认发送范围，结果只写入草稿，取消后原版本不变', async () => {
  state.config['members.history_enabled'] = true
  state.config['memory.persona_days'] = 5
  respond = data => data.action === 'preview_room_persona'
    ? {text: '爱聊棋局', count: 26, kept: 2}
    : {version: 1, revision: 3, supplement: '常聊天文', versions: [], max_chars: 400}
  await mount()
  await click('人格与试聊')
  await click('各群人格与历史版本')
  await click('试生成补充')
  expect(page()).toContain('近 5 天')
  expect(page()).toContain('学习模型')
  await click('取消', 'dialog:last-of-type')
  expect(calls('preview_room_persona')).toHaveLength(0)
  await click('试生成补充')
  await click('确认试生成')
  expect(calls('preview_room_persona')).toEqual([{action: 'preview_room_persona', room: roomId, revision: 3}])
  expect(element<HTMLTextAreaElement>('#room-persona').value).toBe('爱聊棋局')
  expect(page()).toContain('参考 26 条发言')
  expect(button('试生成补充').disabled).toBe(true)
  await click('取消修改')
  expect(element<HTMLTextAreaElement>('#room-persona').value).toBe('常聊天文')
  expect(calls('change_room_persona')).toHaveLength(0)
})

it('跨群切换时迟到的旧群人格不会替换新群草稿', async () => {
  state.groups[1]!.enabled = true
  let reply!: (body: Values) => void
  const first = new Promise<Values>(resolve => { reply = resolve })
  const base = {version: 0, revision: 0, prompt: '', max_chars: 400, versions: []}
  respond = data => data.room === roomId ? first : {...base, supplement: '第二群'}
  await mount()
  await click('人格与试聊')
  await click('各群人格与历史版本')
  await enter('[aria-label="人格所属群"]', otherId)
  await enter('#room-persona', '第二群新草稿')
  reply({...base, supplement: '第一群'})
  await settle()
  expect(element<HTMLTextAreaElement>('#room-persona').value).toBe('第二群新草稿')
  expect(element<HTMLSelectElement>('[aria-label="人格所属群"]').disabled).toBe(true)
  await click('取消修改')
  expect(element<HTMLTextAreaElement>('#room-persona').value).toBe('第二群')
})

it('按记忆版本查看来源、撤回修订和恢复已停用内容，不把原话带入保存请求', async () => {
  const row = {id: 4, name: '小枣', status: 'active', revision: 3, kind: '人工确认', content: '喜欢草莓',
    updated_at: fixtureTime}
  respond = data => {
    if (data.action === 'memories') return {items: [data.forgotten ? {...row, status: 'forgotten', revision: 5} : row]}
    if (data.action === 'memory_detail') return data.page === 1 ? {
      sources: [{kind: '群聊消息', message_id: 7, speaker: '群友甲', time: fixtureTime, text: '<b>群聊原话</b>'}],
      edits: [{action: 'correct', previous: '喜欢苹果', replacement: '喜欢草莓', edited_at: fixtureTime}],
      more: true,
    } : {sources: [{kind: '群聊消息', message_id: 2, time: fixtureTime, text: ''}], edits: [], more: false}
    return {}
  }
  await mount()
  await click('群聊记忆')
  await click('查看记忆依据小枣')
  expect(page()).toContain('<b>群聊原话</b>')
  expect(document.querySelector('dialog b')).toBeNull()
  await click('下一页')
  expect(page()).toContain('当前无法查看这条原话')
  await click('上一页')
  await click('恢复这次修订前的内容')
  expect(calls('edit_memory')).toHaveLength(0)
  await click('确认恢复')
  expect(calls('edit_memory')).toEqual([{action: 'edit_memory', room: roomId, id: 4, revision: 3, content: '喜欢苹果'}])
  await enter('[aria-label="记忆状态"]', 'true')
  await click('恢复记忆小枣')
  expect(calls('restore_memory')).toHaveLength(0)
  await click('确认恢复')
  expect(calls('restore_memory')).toEqual([{action: 'restore_memory', room: roomId, id: 4, revision: 5}])
})

it('试聊只向 chat 提交试聊历史，按纯文本展示答复', async () => {
  respond = () => ({reply: '<em>离线答复</em>', latency_ms: 20, model: 'offline-fixture'})
  await mount()
  await click('人格与试聊')
  await enter('[aria-label="试聊内容"]', '甲')
  await click('发送')
  await enter('[aria-label="试聊内容"]', '乙')
  await click('发送')
  expect(requests.filter(item => item.body)).toHaveLength(2)
  expect(calls('chat')).toEqual([
    {action: 'chat', scope: 'scope1', history: [], text: '甲'},
    {action: 'chat', scope: 'scope1', history: [{role: 'user', content: '甲'}, {role: 'assistant', content: '<em>离线答复</em>'}], text: '乙'},
  ])
  expect(page()).toContain('<em>离线答复</em>')
  expect(document.querySelector('em')).toBeNull()
})

it('运行线程已退出仍可重试清理，完成前不能启动', async () => {
  state.running = false
  state.cleanup_pending = true
  respond = () => {
    state.cleanup_pending = false
    return {message: '服务已停止'}
  }
  await mount()
  expect(page()).not.toContain('启动离线服务')
  await click('重试停止')
  expect(calls('stop')).toHaveLength(1)
  expect(page()).not.toContain('重试停止')
  expect(page()).toMatch(/启动(微信|离线)服务/)
})

it('切换账号或模型后，下一次试聊不发送原接口的历史', async () => {
  respond = () => ({reply: '本轮答复', model: '相同的模型名称', latency_ms: 10})
  await mount()
  await click('人格与试聊')
  await enter('[aria-label="试聊内容"]', '之前的对话')
  await click('发送')
  state.chat_scope = 'scope2'
  live = () => ({chat_scope: state.chat_scope, revision: 'r2'})
  await settle(5000)
  expect(page()).toContain('下条消息将开始新对话')
  await enter('[aria-label="试聊内容"]', '新的问题')
  await click('发送')
  expect(calls('chat').at(-1)).toEqual({action: 'chat', scope: 'scope2', text: '新的问题', history: []})
  expect(page()).not.toContain('之前的对话')
})

it('从任务详情取消运行任务并导出本机诊断路径', async () => {
  respond = data => data.action === 'task'
    ? {task: state.tasks[0], events: [{time: fixtureTime, stage: '取材', message: '完成', duration_ms: 32}]}
    : {path: 'D:\\fixture-diagnostics'}
  await mount()
  await click('任务与诊断')
  element('.task-row').click()
  await settle()
  expect(page()).toContain('本步用时 32 毫秒')
  await click('取消任务')
  await click('取消任务', 'dialog:last-of-type')
  expect(calls('cancel')).toEqual([{action: 'cancel', id: taskId}])
  await click('关闭窗口', 'dialog')
  await click('导出诊断')
  expect(page()).toContain('fixture-diagnostics')
})

it('群开关保存期间不能另开编辑，完成后按最新版本修改长群名', async () => {
  let finish!: () => void
  respond = data => {
    if (data.action === 'room_voice') return {voice: '星瞳', override: null, default_voice: '星瞳', choices: ['清音']}
    if (data.action !== 'save') return {items: []}
    state.groups = data.groups as State['groups']
    state.revision = 'r' + (calls('save').length + 1)
    if (calls('save').length === 1) return new Promise(resolve => { finish = () => resolve({}) })
    return {}
  }
  await mount()
  await click('群与成员')
  element('[aria-label="启用测试二群"]').click()
  await settle()
  expect(button('编辑群聊').disabled).toBe(true)
  expect(button('添加群聊').disabled).toBe(true)
  await enter('[aria-label="查找群名或群 ID"]', '测试一')
  await enter('[aria-label="本群音色"]', '清音')
  finish()
  await settle()
  expect(element('main section h2').textContent).toBe('测试一群')
  expect(element<HTMLInputElement>('[aria-label="查找群名或群 ID"]').value).toBe('测试一')
  expect(element<HTMLSelectElement>('[aria-label="本群音色"]').value).toBe('清音')
  await click('编辑群聊')
  const name = '长群名' + 'x'.repeat(125)
  await enter('#room-name', name)
  await click('保存群聊')
  expect(calls('save')[1]?.revision).toBe('r2')
  expect(element('main section h2').textContent).toBe(name)
})

it('群名保存中不接受会被回包丢弃的输入，保存失败保留原草稿', async () => {
  let finish!: () => void
  respond = data => data.action === 'save' ? new Promise(resolve => {
    finish = () => resolve(Response.json({error: '暂时无法保存群聊'}, {status: 400}))
  }) : {items: []}
  await mount()
  await click('群与成员')
  await click('编辑群聊')
  await enter('#room-name', '等会再聊')
  await click('保存群聊')
  expect(element('#room-name').matches(':disabled')).toBe(true)
  element('dialog').dispatchEvent(new Event('cancel', {cancelable: true}))
  await settle()
  expect(document.querySelector('#room-edit')).not.toBeNull()
  finish()
  await settle()
  expect(element('dialog').textContent).toContain('暂时无法保存群聊')
  expect(element<HTMLInputElement>('#room-name').value).toBe('等会再聊')
  expect(element('#room-name').matches(':disabled')).toBe(false)
})

it('添加群默认停用，停用时不加载资料，启用后只提交群配置', async () => {
  const id = '12345@chatroom'
  respond = data => {
    if (data.action === 'save') {
      state.groups = (data.groups as State['groups']).map(group => ({...group, members: 0}))
      state.revision = 'r' + (calls('save').length + 1)
    }
    return {items: []}
  }
  await mount()
  await click('群与成员')
  await click('添加群聊')
  await enter('#room-id', id)
  await enter('#room-name', '虚构群')
  await click('保存群聊')
  expect(page()).toContain('此群已停用')
  expect(calls('people')).toHaveLength(1)
  element('[aria-label="启用虚构群"]').click()
  await settle()
  expect(calls('people').at(-1)?.room).toBe(id)
  expect(calls('save')[1]).toEqual({
    action: 'save', revision: 'r2', changes: {}, groups: [
      {id: roomId, name: '测试一群', enabled: true, images: true},
      {id: otherId, name: '测试二群', enabled: false, images: false},
      {id, name: '虚构群', enabled: true, images: true},
    ],
  })
  await click('移除群聊')
  await click('取消')
  expect(calls('save')).toHaveLength(2)
})

it('媒体从本机接口读取，清除头像需要确认，路径变更不附带密钥', async () => {
  state.avatar = 'data:image/png;base64,AA=='
  respond = data => data.action === 'media' ? {items: [
    {name: '测试曲库', type: '曲库', available: true, path: 'D:\\fixture-music', size: 2600},
    {name: '测试音色', type: '音色', available: false, path: 'D:\\fixture-voice', size: 0},
  ]} : {}
  await mount()
  await click('媒体资源')
  expect(page()).toContain('测试曲库')
  element('.filters input[type=checkbox]').click()
  await settle()
  expect(page()).not.toContain('测试曲库')
  expect(page()).toContain('测试音色')
  await click('移除头像')
  expect(calls('avatar')).toHaveLength(0)
  await click('移除头像', 'dialog')
  expect(calls('avatar')).toEqual([{action: 'avatar', data: ''}])
  await enter('[name="media.songs"]', 'D:\\fixture-next')
  await click('保存修改')
  expect(calls('save')[0]?.changes).toEqual({'media.songs': 'D:\\fixture-next'})
})

it('转写资源齐全但模型启动失败时显示原因，微信重连后按实际监听群更新', async () => {
  state.running = true
  state.connected = true
  const failed: State['transcription'] = {state: 'failed', rooms: 0, failure: 'model'}
  live = url => url.endsWith('media') ? {transcription: failed} : {}
  respond = data => {
    if (data.action === 'reconnect') state.transcription = {state: 'ready', rooms: 2, failure: ''}
    return {items: [{kind: 'asr', name: '识别模型', type: '语音识别', available: true, path: 'asr', size: 1}]}
  }
  await mount()
  await click('媒体资源')
  expect(page()).toContain('齐全')
  await settle(5000)
  expect(requests.at(-1)?.url).toBe('/api/live?view=media')
  expect(page()).toContain('转写模型加载失败')
  expect(page()).toContain('文字连接正常')
  await click('重连后重试')
  expect(calls('reconnect')).toHaveLength(1)
  expect(page()).toContain('正在转写 2 个群的语音')
  expect(page()).not.toContain('转写模型加载失败')
})

it('服务运行时禁用恢复，停机后核对备份再执行', async () => {
  state.running = true
  await mount()
  await click('系统设置')
  await click('备份与恢复')
  await click('创建备份')
  expect(calls('backup')).toHaveLength(1)
  expect(button('恢复').disabled).toBe(true)
  state.running = false
  await settle(5000)
  await click('恢复')
  expect(calls('restore')).toHaveLength(0)
  await click('恢复备份')
  expect(calls('restore')).toEqual([{action: 'restore', id: 'fixture-backup'}])
})

it('插件中心标明缺少入口的群，调整后展示两项插件同时生效的群', async () => {
  const plugin = {...state.plugins[0]!, enabled: true}
  state.plugins = [plugin]
  plugin.dependencies = ['艾特对话']
  plugin.effective_rooms = []
  plugin.scope_note = '有 1 个群无法使用，请在同一群开启艾特对话。'
  plugin.active = true
  plugin.state = 'active'
  await mount()
  await click('插件中心')
  expect(element('.plugin-item .mark').textContent).toContain('暂无可用群')
  element('.plugin-link').click()
  await settle()
  expect(element('dialog .facts').textContent).toContain('依赖插件艾特对话')
  expect(element('dialog .facts').textContent).toContain('生效群聊无')
  expect(element('dialog').textContent).toContain(plugin.scope_note)
  plugin.effective_rooms = [roomId]
  plugin.scope_note = ''
  await settle(5000)
  expect(element('dialog .facts').textContent).toContain('生效群聊测试一群')
  expect(element('.plugin-item .mark').textContent).toContain('运行中')
})

it('插件停用可恢复，升级须保留原本机插件名', async () => {
  respond = data => {
    if (data.action === 'plugin') state.plugins[0]!.enabled = data.op !== 'disable'
    return {}
  }
  await mount()
  await click('插件中心')
  element('.plugin-item .toggle').click()
  await settle()
  expect(calls('plugin')[0]?.op).toBe('disable')
  element('.plugin-link').click()
  await settle()
  await click('启用插件')
  await click('重载')
  expect(calls('plugin').map(call => call.op)).toEqual(['disable', 'enable', 'reload'])
  await click('升级插件')
  await enter('#plugin-path', 'D:\\updated')
  element('#plugin-install input[type=checkbox]').click()
  await settle()
  await click('升级插件', 'dialog:last-of-type')
  await click('升级插件', 'dialog:last-of-type')
  expect(calls('install')).toEqual([{action: 'install', path: 'D:\\updated', trusted: true, name: 'fixture-extension'}])
})

it('运行中的微信可重连，停止和重启都需确认', async () => {
  state.running = true
  state.connected = true
  await mount()
  await click('重连微信')
  expect(calls('reconnect')).toHaveLength(1)
  await click('重启')
  await click('重启服务')
  expect(calls('restart')).toHaveLength(1)
  await click('停止')
  await click('停止运行')
  expect(calls('stop')).toHaveLength(1)
})

it('预设可以先试聊，保存预设不覆盖已启用的人格，保存草稿沿用更新后的版本', async () => {
  const persona = {name: '小卷', voice: '清音', prompt: '先简明地说结论。'}
  state.presets = {读书: persona}
  respond = data => {
    if (data.action === 'change_preset') {
      state.revision = 'r2'
      return {revision: 'r2'}
    }
    return {reply: '好。', model: 'offline-fixture', latency_ms: 30}
  }
  await mount()
  await click('人格与试聊')
  await enter('[aria-label="试聊内容"]', '之前的对话')
  await click('发送')
  await click('本机预设')
  await click('放入草稿')
  expect(element<HTMLInputElement>('[name="persona.name"]').value).toBe('小卷')
  expect(page()).toContain('正在试用草稿')
  expect(page()).toContain('下条消息将开始新对话')
  await enter('[aria-label="试聊内容"]', '新问题')
  await click('发送')
  expect(calls('chat').at(-1)).toEqual({action: 'chat', scope: 'scope1', text: '新问题', history: [], persona})
  expect(page()).not.toContain('之前的对话')
  await click('本机预设')
  await enter('#preset-name', '朗读')
  await click('存为预设')
  expect(calls('change_preset')).toEqual([{action: 'change_preset', op: 'save', label: '朗读', persona, revision: 'r1'}])
  await click('关闭窗口', 'dialog')
  expect(calls('save')).toHaveLength(0)
  await click('保存修改')
  expect(calls('save')).toEqual([{action: 'save', revision: 'r2', changes: {
    'persona.name': '小卷', 'persona.prompt': persona.prompt, 'persona.voice': '清音',
  }}])
})

it('导入人格确认后进入草稿，允许直接撤销', async () => {
  respond = data => ({persona: data.persona})
  await mount()
  await click('人格与试聊')
  const field = element<HTMLInputElement>('input[accept="application/json,.json"]')
  const persona = {name: '测试名', voice: '虚构音色', prompt: '测试设定'}
  Object.defineProperty(field, 'files', {value: [{name: 'fixture.json', text: async () => JSON.stringify(persona)}]})
  field.dispatchEvent(new Event('change'))
  await settle()
  expect(calls('persona_import')).toHaveLength(0)
  await click('确认导入')
  expect(calls('persona_import')).toEqual([{action: 'persona_import', persona, preview: true}])
  expect(element<HTMLInputElement>('[name="persona.name"]').value).toBe('测试名')
  await click('撤销修改')
  await click('放弃修改')
  expect(element<HTMLInputElement>('[name="persona.name"]').value).toBe('A 姐')
  expect(calls('save')).toHaveLength(0)
})

it('任务采样不可用时保留后台说明，空样本不会计成零延迟', async () => {
  state.metrics.p50_ms = null
  state.metrics.notice = '当前没有启用持久任务记录'
  await mount()
  expect(page()).toContain(state.metrics.notice)
  expect(page()).not.toContain('首答中位数')
  state.metrics.notice = ''
  await settle(5000)
  expect(page()).toContain('暂无样本')
  expect(page()).not.toContain('0 毫秒')
  expect(page()).toContain('未配对 2 条')
})

it('统计有缺口时仍保留已记录的首答与任务', async () => {
  state.metrics.incomplete = true
  await mount()
  expect(page()).toContain('运行记录可能不全')
  expect(page()).toContain('已配对 10 条')
  await click('任务与诊断')
  expect(page()).toContain('运行记录可能不全')
  expect(page()).toContain('今日模型用量')
  expect(element('.task-row')).toBeDefined()
})

it('任务筛选支持后台提供的群名称，截断明细保留说明', async () => {
  state.tasks[0]!.room = '测试一群'
  respond = () => ({task: state.tasks[0], events: [], truncated: true})
  await mount()
  await click('任务与诊断')
  await enter('[aria-label="任务所在群"]', '测试一群')
  element('.task-row').click()
  await settle()
  expect(page()).toContain('当前记录不完整，下方只统计已读取的步骤')
})

it('群名和末四位都相同时，任务列表、筛选、详情仍能区分两个群', async () => {
  const second = '20001@chatroom'
  state.groups[1] = {...state.groups[0]!, id: second}
  state.tasks.push({...state.tasks[0]!, id: 'second', room: second, summary: '另一群的任务'})
  respond = data => ({task: state.tasks.find(item => item.id === data.id), events: []})
  await mount()
  expect(element('.tasks').textContent).toContain('测试一群（10001）')
  expect(element('.tasks').textContent).toContain('测试一群（20001）')
  await click('任务与诊断')
  const filter = '[aria-label="任务所在群"]'
  expect(Array.from(element<HTMLSelectElement>(filter).options, o => o.text))
    .toEqual(['全部群聊', '测试一群（10001）', '测试一群（20001）'])
  await enter('[aria-label="搜索模型、原因或编号"]', '测试一群')
  expect(document.querySelectorAll('.task-row')).toHaveLength(2)
  await enter(filter, second)
  expect(document.querySelectorAll('.task-row')).toHaveLength(1)
  expect(element('.task-row').textContent).toContain('另一群的任务')
  element('.task-row').click()
  await settle()
  expect(element('dialog .facts').textContent).toContain('测试一群（20001）')
})

it('主题随桌面偏好保存并同步更新，不替换正在编辑的配置', async () => {
  state.theme = 'dark'
  respond = data => {
    state.theme = data.theme as State['theme']
    return {}
  }
  await mount()
  expect(document.documentElement.dataset.theme).toBe('dark')
  await click('模型连接')
  await enter('[name="llm.model"]', '未保存模型')
  await click('切换到跟随系统')
  expect(calls('theme')).toEqual([{action: 'theme', theme: 'system'}])
  expect(document.documentElement.dataset.theme).toBe('system')
  state.theme = 'light'
  await settle(5000)
  expect(document.documentElement.dataset.theme).toBe('light')
  expect(element<HTMLInputElement>('[name="llm.model"]').value).toBe('未保存模型')
  expect(button('保存修改').disabled).toBe(false)
  expect(calls('save')).toHaveLength(0)
})

it('试聊失败与空答都保留输入，切页和重试不会把未成功的消息带入上下文', async () => {
  await mount()
  await click('人格与试聊')
  const field = '[aria-label="试聊内容"]'
  await enter(field, '只发一次')
  let finish: (result: unknown) => void = () => {}
  respond = () => new Promise(resolve => { finish = resolve })
  await click('发送')
  expect(button('发送').disabled).toBe(true)
  await click('运行概览')
  finish(Response.json({error: '离线超时'}, {status: 400}))
  await settle()
  await click('人格与试聊')
  expect(element<HTMLTextAreaElement>(field).value).toBe('只发一次')
  respond = () => ({reply: '  '})
  await click('发送')
  expect(page()).toContain('模型没有返回正文')
  expect(element<HTMLTextAreaElement>(field).value).toBe('只发一次')
  respond = () => ({reply: '确定收到', model: 'offline-fixture', latency_ms: 16})
  await click('发送')
  expect(calls('chat').map(data => data.history)).toEqual([[], [], []])
  expect(document.querySelectorAll('.chat-line')).toHaveLength(2)
  expect(element<HTMLTextAreaElement>(field).value).toBe('')
})

it('长试聊仅发送最后三十条有效历史，清空后独立开始', async () => {
  respond = data => ({reply: '答' + data.text, model: 'offline-fixture', latency_ms: 1})
  await mount()
  await click('人格与试聊')
  const field = '[aria-label="试聊内容"]'
  for (let n = 1; n <= 17; n++) {
    await enter(field, String(n))
    await click('发送')
  }
  const history = calls('chat').at(-1)!.history as Values[]
  expect(history).toHaveLength(30)
  expect(history[0]).toEqual({role: 'user', content: '2'})
  expect(history.at(-1)).toEqual({role: 'assistant', content: '答16'})
  await click('清空试聊')
  await click('清空试聊', 'dialog')
  await enter(field, '独立一轮')
  await click('发送')
  expect(calls('chat').at(-1)?.history).toEqual([])
})

it('收发图保留后台分桶时区，用左右键查看各小时且仅占一个 Tab 停留点', async () => {
  state.metrics.trend[0]!.time = '2026-01-01T23:00:00-05:00'
  await mount()
  const first = element('.bars button')
  expect(first.getAttribute('aria-label')).toContain('01/01 23:00')
  expect(document.querySelectorAll('.bars button[tabindex="0"]')).toHaveLength(1)
  first.focus()
  first.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowRight', bubbles: true}))
  await settle()
  expect(document.activeElement).toBe(first.nextElementSibling)
})

function anonymousPacket() {
  const answer = {events: [{kind: 'progress', text: '我先看看。', at_ms: 55},
    {kind: 'answer', text: '这里是第一轮答复。', at_ms: 1500}], evidence: [{kind: 'receipt'}]}
  const followUp = {events: [{kind: 'answer', text: '<img src="https://fixture.invalid">' }], evidence: [],
    measurement: {source: 'offline', first_answer_ms: 1320, confirmed_answers: 1}}
  const first: Review = {
    context: '离线双轮背景', ticket: '0000ffff0000aaaa',
    turns: ['第一问', '第二问'], expect: '回答紧跟前文', avoid: '不要串人',
    A: [answer, followUp], B: [followUp, answer],
  }
  return [first, {...first, ticket: '1111ffff0000aaaa', turns: ['第三问'], A: [answer], B: [followUp]}]
}

async function pickFile(label: string, body: string) {
  const field = element<HTMLInputElement>('input[aria-label="' + label + '"]')
  Object.defineProperty(field, 'files', {configurable: true, value: [{text: async () => body}]})
  field.dispatchEvent(new Event('change'))
  await settle()
}

it('匿名评审逐轮展示事件，改票、跳过和导出只处理本页文件', async () => {
  await mount()
  await click('匿名评审')
  const items = anonymousPacket()
  const packet = items.map(item => JSON.stringify(item)).join('\n')
  await pickFile('读取评审包', packet)
  expect(page()).toContain('离线双轮背景')
  expect(page()).toContain('第二问')
  expect(page()).toContain('进度提示')
  expect(page()).toContain('1.32 秒')
  expect(document.querySelector('.review-answer img')).toBeNull()
  expect(document.querySelectorAll('.review-answer')).toHaveLength(4)
  await click('A 更好')
  await click('下一题')
  await click('跳过')
  await click('上一题')
  expect(button('A 更好').getAttribute('aria-pressed')).toBe('true')
  await click('B 更好')
  expect(page()).toContain('已投 1 / 2')
  expect(page()).toContain('跳过 1')
  let blob: Blob | undefined
  const create = vi.fn((file: Blob) => { blob = file; return 'blob:fixture' })
  const link = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  Object.defineProperty(URL, 'createObjectURL', {configurable: true, value: create})
  Object.defineProperty(URL, 'revokeObjectURL', {configurable: true, value: () => {}})
  await click('导出进度')
  expect(link).toHaveBeenCalledTimes(1)
  link.mockRestore()
  vi.useRealTimers()
  const reader = new FileReader()
  const contents = new Promise<string>(resolve => {
    reader.onload = () => resolve(String(reader.result))
    reader.readAsText(blob!)
  })
  const exported = await contents
  vi.useFakeTimers()
  expect(exported).not.toContain('第一问')
  expect(exported).not.toContain('离线双轮背景')
  expect(exported).not.toContain('local-test')
  expect(readProgress(exported, items).votes).toEqual(['B', 'skip'])
  await click('运行概览')
  await click('匿名评审')
  await pickFile('读取评审包', packet)
  await pickFile('读取投票进度', exported)
  expect(button('B 更好').getAttribute('aria-pressed')).toBe('true')
  await click('撤销选择')
  await click('下一道待评')
  expect(page()).toContain('待评 1')
  expect(requests.map(request => request.url)).toEqual(['/api/state'])
})

it('未导出的投票可取消离开或替换，加载错误时保留当前选择', async () => {
  await mount()
  await click('匿名评审')
  const packet = JSON.stringify(anonymousPacket()[0])
  await pickFile('读取评审包', packet)
  await click('都好')
  await click('运行概览')
  await click('取消')
  await pickFile('读取评审包', packet)
  expect(page()).toContain('替换当前投票进度')
  await click('取消')
  await pickFile('读取投票进度', '{"format":"x"}')
  expect(page()).toContain('进度文件格式不匹配')
  expect(button('都好').getAttribute('aria-pressed')).toBe('true')
  await click('都差')
  expect(button('都差').getAttribute('aria-pressed')).toBe('true')
})

it('评审包拒绝非匿名字段、答案缺轮、非法事件、重复编号和空文件', () => {
  const [first, second] = anonymousPacket()
  const packet = JSON.stringify(first)
  expect(readPacket('\uFEFF' + packet + '\r\n' + JSON.stringify(second))).toHaveLength(2)
  for (const broken of [
    {id: 'TEST1', outputs: ['内容']}, {...first, route: 'fixture'}, {...first, version: 'ver'},
    {...first, A: []}, {...first, A: [{events: [{kind: 'answer', token: 'masked'}], evidence: []}, first!.A[1]]},
    {...first, B: [{events: [null], evidence: []}, first!.B[1]]}, {...first, context: []},
  ]) expect(() => readPacket(JSON.stringify(broken))).toThrow()
  for (const source of ['', '{}', '{broken', packet + '\n' + packet]) expect(() => readPacket(source)).toThrow()
})

it('评审进度核对包内全部编号、选项和真实日期，允许题目重排', () => {
  const items = anonymousPacket()
  const report = exportProgress(items, ['both_bad', null], 1)
  const row = report.votes[0]!
  const restored = readProgress(JSON.stringify(report), items.slice().reverse())
  expect(restored.current).toBe(0)
  expect(restored.votes).toEqual([null, 'both_bad'])
  const bad: Partial<Progress>[] = [
    {saved_at: '2026-02-29T01:02:03.000Z'}, {saved_at: '2026-01-01T00:00:00'},
    {saved_at: 'bad'}, {current: '0000000000000000'}, {votes: [row]}, {votes: [row, row]},
    {votes: [row, {ticket: 'abcdeffedcba9876', choice: 'A'}]},
  ]
  for (const changes of [...bad, {votes: [{...row, choice: 'unknown'}]}, {key: 'test'}]) {
    expect(() => readProgress(JSON.stringify({...report, ...changes}), items)).toThrow()
  }
})

it('任务按实际回执分段，缺失用量和缓存命中为零分开显示', async () => {
  state.metrics.tokens = null
  state.metrics.usage = {}
  const time = '2026-01-01T12:00:00.001+08:00'
  const task = {...state.tasks[0]!, time, status: 'success', first_answer_ms: 1210}
  respond = () => ({
    task, first_at: '2026-01-01T12:00:01.211+08:00',
    timing: [{name: '模型调用', duration_ms: 980}, {name: '未定位', duration_ms: 230}],
    models: [
      {time, requested: 'model-one', actual: null, purpose: '理解问题', status: '请求超时', duration_ms: 600,
        input_tokens: null, output_tokens: null, cache_read_tokens: null, cache_write_tokens: null},
      {time, requested: 'model-two', actual: 'model-two', purpose: '生成答复', status: '已返回', duration_ms: 380,
        input_tokens: 101, output_tokens: 22, cache_read_tokens: 0, cache_write_tokens: null},
    ],
    usage: {input_tokens: {reports: 1, tokens: 101}, cache_read_tokens: {reports: 1, tokens: 0}},
    tools: [
      {time, name: '联网搜索', result: '已取得结果', cached: false, duration_ms: 40},
      {time, name: '联网搜索', result: '已复用缓存', cached: true, duration_ms: null},
    ],
    events: [
      {time, stage: '消息交付', message: '进度提醒', key_step: true},
      {time, stage: '插件处理', message: '次要步骤', key_step: false},
    ],
  })
  await mount()
  expect(element('.numbers').textContent).toContain('模型用量未知')
  await click('任务与诊断')
  element('.task-row').click()
  await settle()
  const sheet = () => element('dialog').textContent
  for (const text of ['首答提交确认', '12:00:01.211', '未定位', '230 毫秒', '模型调用 · 2 次尝试',
    '工具调用 · 1 次尝试', '已复用缓存', '已取得结果', '实际模型未知', '请求超时',
    '读取缓存 0', '写入缓存 未知', '1/2 次上报']) expect(sheet()).toContain(text)
  expect(sheet()).not.toContain('次要步骤')
  await click('查看全部 2 步')
  expect(sheet()).toContain('次要步骤')
})

it('从首页和任务列表直达同一条追踪，流程、耗时和原文现场互查', async () => {
  const detail = traceDetail()
  detail.pending_write = detail.incomplete = true
  detail.flow.warnings = ['合成证据缺口']
  respond = body => body.reveal ? withScene(detail) : detail
  await mount()
  await click('追踪回复 ' + taskId)
  expect(calls('trace_catalog')).toHaveLength(0)
  expect(calls('trace_detail')).toEqual([{action: 'trace_detail', id: taskId, room: roomId}])
  expect(page()).toContain('合成证据缺口')
  expect(page()).toContain('正在写入')
  expect(page()).toContain('未登记')
  expect(page()).toContain('1.8 秒')
  expect(document.querySelectorAll('.routes path.route')).toHaveLength(4)
  const selected = () => element('.diagram .node[aria-pressed=true]')
  selected().dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowDown', bubbles: true}))
  await settle()
  expect(selected().textContent).toContain('生成正文')
  expect(document.activeElement).toBe(selected())
  expect(element('.inspector').textContent).toContain('输入词元120')
  await click('耗时瀑布')
  expect(selected().textContent).toContain('生成正文')
  expect(page()).toContain('未定位 200 毫秒')
  expect(page()).toContain('起点未知')
  const bars = Array.from(document.querySelectorAll<HTMLElement>('.track .interval'))
  expect(bars.map(bar => [bar.style.left, bar.style.width])).toEqual([
    ['0%', '0%'], ['10%', '50%'], ['30%', '60%'], ['90%', '10%'],
  ])
  expect(element('.track .gap').style.width).toBe('10%')
  await click('对话现场')
  expect(calls('trace_detail')).toHaveLength(1)
  expect(page()).not.toContain('合成模型原文')
  await click('查看本机原文')
  expect(calls('trace_detail').at(-1)).toEqual({action: 'trace_detail', id: taskId, room: roomId, reveal: true})
  expect(page()).toContain('合成模型原文')
  expect(page()).not.toContain('合成提问原文')
  expect(page()).toContain('只保留了部分现场')
  await click('全部现场 2')
  await click('定位流程')
  expect(selected().textContent).toContain('收到艾特')
  expect(page()).not.toContain('合成提问原文')
  await click('对话现场')
  expect(page()).not.toContain('合成模型原文')
  await click('任务与诊断')
  await click('追踪回复 ' + taskId)
  expect(calls('trace_detail').at(-1)).toEqual({action: 'trace_detail', id: taskId, room: roomId})
  expect(calls('task')).toHaveLength(0)
})

it('按群翻看跨日目录，切换已保存和分类时舍弃在途的旧目录', async () => {
  const detail = traceDetail()
  const today = {...detail.task, summary: '不进追踪目录的原文'}
  const yesterday = {...today, id: 'earlier', time: '2025-12-31T23:59:59+08:00'}
  const catalog = {notice: '', incomplete: false, tasks: [today], next_before: 42}
  let finish!: (result: unknown) => void
  respond = data => {
    if (data.action === 'trace_detail') return {...detail, task: yesterday}
    if (data.saved) return {...catalog, tasks: [{...today, label: 'good'}, {...yesterday, todo: 'open'}], next_before: null}
    if (data.room === otherId) return new Promise(resolve => { finish = resolve })
    if (data.before) return {...catalog, tasks: [yesterday], next_before: null, incomplete: true}
    return catalog
  }
  await mount()
  await click('回复追踪')
  expect(page()).not.toContain(today.summary)
  await enter('[aria-label="追踪所在群"]', roomId)
  await click('加载更早的回复')
  expect(calls('trace_catalog').at(-1)).toEqual({action: 'trace_catalog', room: roomId, saved: false, before: 42})
  expect(page()).toContain('2025-12-31')
  expect(page()).toContain('2026-01-01')
  expect(page()).toContain('暂时无法读取')
  await enter('[aria-label="追踪所在群"]', otherId)
  await click('已保存')
  finish({...catalog, tasks: [{...today, id: '旧目录不能覆盖'}]})
  await settle()
  expect(page()).not.toContain('旧目录不能覆盖')
  expect(calls('trace_catalog').at(-1)).toEqual({action: 'trace_catalog', room: otherId, saved: true})
  await enter('[aria-label="保存分类"]', 'open')
  expect(document.querySelectorAll('.trace-day .entry')).toHaveLength(1)
  element('.trace-day .entry').click()
  await settle()
  expect(calls('trace_detail')).toEqual([{action: 'trace_detail', id: 'earlier', room: roomId}])
})

it('微信登记保留时区、精度、跨日和同刻，未收到正文时首答和收齐留空', async () => {
  const detail = traceDetail()
  respond = data => {
    if (data.action === 'trace_observe') {
      detail.record.observation = data.observation as WechatObservation | null
      return {message: '已更新微信记录'}
    }
    return detail
  }
  await mount()
  await click('追踪回复 ' + taskId)
  await click('登记微信时间')
  await enter('[aria-label="记录精度"]', 'millisecond')
  await enter('[aria-label="统一时区"]', '-05:00')
  await enter('[name=sent]', '2026-01-01T23:59:59.750')
  await enter('[name=progress]', '2026-01-02T00:00:00.002')
  await enter('[name=first]', '2026-01-01T00:00:00.600')
  await click('保存微信记录')
  expect(calls('trace_observe')).toHaveLength(0)
  expect(page()).toContain('先后顺序')
  await enter('[name=first]', '2026-01-02T00:00:00.600')
  await enter('[name=complete]', '2026-01-02T00:00:00.600')
  await click('保存微信记录')
  expect(calls('trace_observe')).toEqual([{action: 'trace_observe', id: taskId, room: roomId, observation: {
    sent: '2026-01-01T23:59:59.750-05:00', progress: '2026-01-02T00:00:00.002-05:00',
    first: '2026-01-02T00:00:00.600-05:00', complete: '2026-01-02T00:00:00.600-05:00',
    precision: 'millisecond', no_answer: false,
  }}])
  expect(page()).toContain('850 毫秒')
  expect(page()).toContain('1.8 秒')
  await click('定位微信实收首答')
  expect(element('.node[aria-pressed=true]').textContent).toContain('微信收到首答')
  expect(element('.inspector').textContent).toContain('UTC-05:00')
  expect(element('.inspector').textContent).toContain('850 毫秒')
  await click('耗时瀑布')
  expect(element('.node[aria-pressed=true] .wechat-time').textContent).toContain('00:00:00.600')
  expect(document.querySelector('.node[aria-pressed=true] .interval')).toBeNull()
  await click('定位后台首答确认')
  expect(element('.node[aria-pressed=true]').textContent).not.toContain('发起人微信')
  await click('修改记录')
  element('[name=no_answer]').click()
  await settle()
  expect(document.querySelector('[name=first]')).toBeNull()
  await click('保存微信记录')
  expect(calls('trace_observe').at(-1)?.observation).toMatchObject({first: null, complete: null, no_answer: true})
  expect(page()).toContain('未收到正文')
  expect(page()).toContain('微信未收到正文')
  expect(page()).not.toContain('微信收齐正文')
  await click('修改记录')
  await click('清除微信记录')
  await click('清除记录')
  expect(calls('trace_observe').at(-1)?.observation).toBeNull()
  expect(page()).toContain('未登记')
})

it('不让待返回的原文跨任务或权限失效后重新出现，也不写入浏览器存储', async () => {
  const detail = traceDetail()
  let finish!: (result: unknown) => void
  respond = body => {
    if (body.action === 'trace_catalog') return {tasks: [{...detail.task, id: 'newer'}], next_before: null, notice: '', incomplete: false}
    if (body.reveal) return new Promise(resolve => { finish = resolve })
    return {...detail, task: {...detail.task, id: body.id}}
  }
  await mount()
  await click('追踪回复 ' + taskId)
  await click('对话现场')
  await click('查看本机原文')
  await click('返回回复目录')
  element('.trace-day .entry').click()
  await settle()
  await click('对话现场')
  finish(withScene(detail))
  await settle()
  expect(page()).not.toContain('合成提问原文')
  await click('查看本机原文')
  finish(withScene(detail))
  await settle()
  expect(page()).toContain('合成提问原文')
  expect(localStorage.length).toBe(0)
  expect(sessionStorage.length).toBe(1)
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
  try {
    document.dispatchEvent(new Event('visibilitychange'))
    await settle()
    expect(page()).not.toContain('合成提问原文')
    hidden.mockReturnValue(false)
    document.dispatchEvent(new Event('visibilitychange'))
    await settle()
    expect(page()).toContain('查看本机原文')
  } finally {
    hidden.mockRestore()
  }
  await click('查看本机原文')
  finish(withScene(detail))
  await settle()
  expect(page()).toContain('合成提问原文')
  state.config['members.daily_clear'] = true
  state.profile++
  await settle(5000)
  expect(page()).not.toContain('合成提问原文')
  expect(page()).toContain('全部回复')
  expect(calls('trace_detail')).toHaveLength(5)
})

it('一键标注，回放区分同版号，待办只按需解密，导出单条脱敏诊断', async () => {
  const detail = traceDetail()
  let note = ''
  respond = data => {
    if (data.action === 'trace_mark') {
      if (data.op === 'good' || data.op === 'issue' || data.op === 'freeze') {
        detail.record.frozen_at = fixtureTime
        detail.record.version = '0.1'
        if (data.op !== 'freeze') detail.record.label = data.op
      }
      if (data.op === 'todo') {
        if (typeof data.note === 'string') note = data.note
        detail.record.todo = 'open'
      }
      if (data.op === 'done') detail.record.todo = 'done'
      if (data.op === 'forget') detail.record = traceDetail().record
      return {message: '保存成功'}
    }
    if (data.action === 'trace_replay') return replay
    if (data.action === 'trace_export') return {message: '已导出', path: 'D:\\合成脱敏诊断.zip'}
    if (data.show_note) return {...detail, record: {...detail.record, note}}
    return detail
  }
  await mount()
  await click('追踪回复 ' + taskId)
  expect(button('隔离回放').disabled).toBe(true)
  await click('冻结')
  expect(calls('trace_mark')).toEqual([{action: 'trace_mark', id: taskId, room: roomId, op: 'freeze'}])
  expect(button('隔离回放').disabled).toBe(false)
  await click('优秀')
  expect(calls('trace_mark').at(-1)).toEqual({action: 'trace_mark', id: taskId, room: roomId, op: 'good'})
  expect(page()).toContain('已冻结于')
  await click('问题')
  expect(page()).toContain('已标问题')
  await click('隔离回放')
  expect(calls('trace_replay')).toEqual([{action: 'trace_replay', id: taskId, room: roomId}])
  for (const text of ['冻结时 0.1', '当前 0.1', '仅核对已记录的步骤', '合成冻结原文', '合成回放原文',
    '5 项对照，1 项有差异', '仅冻结记录', '仅回放结果', '缺少两侧记录'])
    expect(page()).toContain(text)
  await click('关闭对比')
  expect(page()).not.toContain('合成回放原文')
  await click('添加待办')
  await enter('#trace-note', '合成私密备注')
  await click('保存待办')
  expect(calls('trace_mark').at(-1)).toMatchObject({op: 'todo', note: '合成私密备注'})
  expect(calls('trace_detail').some(d => d.reveal)).toBe(false)
  await click('完成待办')
  await click('重开待办')
  expect(calls('trace_mark').at(-1)).toEqual({action: 'trace_mark', id: taskId, room: roomId, op: 'todo'})
  await click('查看 / 编辑备注')
  expect(calls('trace_detail').at(-1)).toEqual({action: 'trace_detail', id: taskId, room: roomId, show_note: true})
  expect(element<HTMLTextAreaElement>('#trace-note').value).toBe('合成私密备注')
  expect(page()).not.toContain('合成提问原文')
  await click('取消')
  await click('脱敏导出')
  expect(calls('trace_export')).toEqual([{action: 'trace_export', id: taskId, room: roomId}])
  const exported = element<HTMLDetailsElement>('details.exported')
  expect(exported.open).toBe(false)
  element('details.exported summary').click()
  expect(exported.open).toBe(true)
  expect(exported.textContent).toContain('合成脱敏诊断.zip')
  await click('清除保存记录')
  expect(page()).toContain('微信收件记录和待办')
  await click('清除保存记录', 'dialog')
  expect(calls('trace_mark').at(-1)?.op).toBe('forget')
  expect(page()).not.toContain('已标问题')
  expect(button('隔离回放').disabled).toBe(true)
})

it('日志设置展示现场开关说明，关闭前说明清理范围并允许取消', async () => {
  state.fields.push({key: 'logs.capture_scene', group: '日志', type: 'bool', label: '保存对话现场', apply: 'stop',
    help: '原文由当前 Windows 账号加密，随日志过期。'})
  state.config['logs.capture_scene'] = true
  respond = () => ({tasks: [], next_before: null, notice: '', incomplete: false})
  await mount()
  await click('回复追踪')
  await click('记录设置')
  expect(page()).toContain('随日志过期')
  element('[name="logs.capture_scene"]').click()
  await settle()
  element<HTMLFormElement>('.form-area').requestSubmit()
  await settle()
  expect(page()).toContain('保留标注、待办和微信收件时间')
  await click('取消')
  expect(calls('save')).toHaveLength(0)
  element<HTMLFormElement>('.form-area').requestSubmit()
  await settle()
  await click('关闭并清除')
  expect(calls('save')).toEqual([{action: 'save', revision: 'r1', changes: {'logs.capture_scene': false}}])
})

it('未定位耗时用小字展示，零耗时保留，缺记录的步骤和场景给出可用路径', async () => {
  const detail = traceDetail()
  detail.flow.nodes = []
  detail.flow.warnings = ['有 200 毫秒未定位']
  detail.flow.first_ms = 0
  detail.flow.complete_ms = null
  detail.flow.markers = []
  detail.scene.state = 'off'
  respond = () => detail
  await mount()
  await click('追踪回复 ' + taskId)
  expect(page()).toContain('这条回复没有记录处理步骤')
  expect(element('.backend').textContent).toContain('0 毫秒')
  expect(document.querySelector('.warning')).toBeNull()
  expect(element('.view-strip').textContent).toContain('未定位 200 毫秒')
  await click('收起概览')
  expect(element('.compact-clock').textContent).toContain('0 毫秒')
  await click('耗时瀑布')
  expect(page()).toContain('未定位的 1 段时间')
  await click('对话现场')
  expect(page()).toContain('没有开启现场记录')
  expect(calls('trace_detail')).toHaveLength(1)
  await click('展开概览')
  await click('刷新详情')
  expect(calls('trace_detail').at(-1)).not.toHaveProperty('reveal')
})

it('分钟精度的同刻记录不显示虚假的零毫秒，更换精度时移除低位时间', async () => {
  const detail = traceDetail()
  detail.record.observation = {
    sent: '2026-01-01T12:00+08:00', first: '2026-01-01T12:00+08:00', progress: null,
    complete: null, precision: 'minute', no_answer: false,
  }
  respond = data => data.action === 'trace_observe' ? {message: '已更新'} : detail
  await mount()
  await click('追踪回复 ' + taskId)
  expect(element('.clock-row').textContent).toContain('同一分钟')
  expect(element('.clock-row').textContent).not.toContain('0 毫秒')
  await click('修改记录')
  await enter('[aria-label="统一时区"]', '+16:00')
  await click('保存微信记录')
  expect(calls('trace_observe')).toHaveLength(0)
  expect(page()).toContain('时区的偏移量')
  await enter('[aria-label="统一时区"]', '+08:00')
  await enter('[aria-label="记录精度"]', 'millisecond')
  await enter('[name=first]', '2026-01-01T12:00:36.250')
  await enter('[aria-label="记录精度"]', 'second')
  await click('保存微信记录')
  expect(calls('trace_observe').at(-1)?.observation).toMatchObject({
    sent: '2026-01-01T12:00:00+08:00', first: '2026-01-01T12:00:36+08:00', precision: 'second',
  })
})

it('重试失败的标注不会重复提交，旧任务的回执不触发新任务重载', async () => {
  const detail = traceDetail()
  let resolve!: (result: unknown) => void
  respond = data => {
    if (data.action === 'trace_catalog') return {tasks: [{...detail.task, id: 'second'}], next_before: null, notice: '', incomplete: false}
    if (data.action === 'trace_mark') return calls('trace_mark').length === 1
      ? Response.json({error: '标注暂时不可用'}, {status: 400})
      : new Promise(done => { resolve = done })
    return {...detail, task: {...detail.task, id: data.id}}
  }
  await mount()
  await click('追踪回复 ' + taskId)
  await click('优秀')
  expect(page()).toContain('标注暂时不可用')
  await click('优秀')
  expect(button('优秀').disabled).toBe(true)
  expect(button('问题').disabled).toBe(true)
  await click('返回回复目录')
  element('.trace-day .entry').click()
  await settle()
  resolve({message: '旧任务回执'})
  await settle()
  expect(calls('trace_detail').map(v => v.id)).toEqual([taskId, 'second'])
  expect(page()).not.toContain('旧任务回执')
})

it('从任务详情进入追踪，缩窄后在检查器侧栏沿依赖切换节点并返回对应耗时', async () => {
  const detail = traceDetail()
  respond = data => data.action === 'task' ? {task: detail.task, events: []} : detail
  await mount()
  element('.task-row').click()
  await settle()
  await click('回复追踪', 'dialog')
  expect(calls('trace_detail')).toEqual([{action: 'trace_detail', id: taskId, room: roomId}])
  expect(document.querySelector('dialog')).toBeNull()
  vi.stubGlobal('innerWidth', 390)
  window.dispatchEvent(new Event('resize'))
  await settle()
  expect(page()).toContain('展开概览')
  await click('检查所选节点')
  expect(element('dialog h2').textContent).toBe('节点检查器')
  const linked = element('dialog .related')
  expect(linked.textContent).toContain('生成正文')
  expect(linked.textContent).toContain('已返回')
  linked.click()
  await settle()
  expect(element('dialog .evidence').textContent).toContain('输入词元120')
  await click('耗时瀑布', 'dialog')
  expect(document.querySelector('dialog')).toBeNull()
  expect(element('.waterline[aria-pressed=true]').textContent).toContain('生成正文')
})

it('问答只在明确开启时出现在当前页，日期按原值传递，翻页和搜索保留范围', async () => {
  state.config['logs.capture_scene'] = true
  const detail = traceDetail()
  const task = {...detail.task, time: '2025-12-17T23:55:21.042+08:00'}
  respond = data => {
    if (data.action === 'trace_detail') return detail
    const tasks = data.before
      ? [{...task, id: 'later', time: '2025-12-17T20:34:07.523+08:00', answer: '合成首答单侧'}]
      : [
          {...task, question: '合成提问片段', answer: '合成答复片段'},
          {...task, id: 'ask', question: '只有提问'},
          {...task, id: 'unknown'},
        ]
    return {tasks, incomplete: false, notice: '', next_before: data.before ? null : 77}
  }
  await mount()
  await click('回复追踪')
  expect(calls('trace_catalog')).toEqual([{action: 'trace_catalog', saved: false}])
  expect(page()).not.toContain('合成提问片段')
  expect(page()).not.toContain('合成答复片段')
  await enter('[aria-label="回复日期"]', '2025-12-17')
  await enter('[aria-label="追踪所在群"]', roomId)
  await click('已保存')
  expect(calls('trace_catalog').every(body => !('reveal' in body))).toBe(true)
  const scope = {action: 'trace_catalog', day: '2025-12-17', saved: true, room: roomId}
  expect(calls('trace_catalog').at(-1)).toEqual(scope)
  await click('临时显示问答')
  expect(calls('trace_catalog').at(-1)).toEqual({...scope, reveal: true})
  expect(page()).toContain('合成提问片段')
  expect(page()).toContain('合成答复片段')
  expect(page()).toContain('只有提问')
  expect(page()).toContain('暂无可显示的问答片段')
  const search = '.filters input[type=search]'
  await enter(search, '合成答复')
  expect(document.querySelectorAll('.entry')).toHaveLength(1)
  await enter(search, '提问片段')
  expect(document.querySelectorAll('.entry')).toHaveLength(1)
  await click('加载更早的回复')
  expect(calls('trace_catalog').at(-1)).toEqual({...scope, before: 77, reveal: true})
  expect(element<HTMLInputElement>(search).value).toBe('提问片段')
  await enter(search, '20:34:07')
  expect(page()).toContain('合成首答单侧')
  expect(page()).not.toContain('合成提问片段')
  await enter(search, '合成提问')
  element('.entry').click()
  await settle()
  expect(calls('trace_detail')).toEqual([{action: 'trace_detail', room: roomId, id: taskId}])
  expect(page()).not.toContain('合成提问片段')
  const count = calls('trace_catalog').length
  await click('返回回复目录')
  expect(calls('trace_catalog')).toHaveLength(count)
  expect(element<HTMLInputElement>(search).value).toBe('')
  expect(page()).not.toContain('合成答复片段')
  expect(page()).toContain('临时显示问答')
  expect(page()).toContain('later')
  expect(localStorage.length).toBe(0)
  expect(sessionStorage.length).toBe(1)
})

it('切换群、日期、目录、分类和隐藏窗口都会清掉临时片段与检索词', async () => {
  state.config['logs.capture_scene'] = true
  const detail = traceDetail()
  respond = data => ({
    tasks: [{...detail.task, label: 'good', question: data.reveal ? '合成私密关键词' : undefined}],
    incomplete: false, notice: '', next_before: null,
  })
  await mount()
  await click('回复追踪')
  const search = '.filters input[type=search]'
  const reveal = async () => {
    await click('临时显示问答')
    await enter(search, '私密关键词')
    expect(page()).toContain('合成私密关键词')
  }
  const cleared = () => {
    expect(page()).not.toContain('合成私密关键词')
    expect(element<HTMLInputElement>(search).value).toBe('')
    expect(page()).toContain('临时显示问答')
  }
  await reveal()
  await click('隐藏问答')
  cleared()
  await reveal()
  await enter('[aria-label="追踪所在群"]', otherId)
  cleared()
  await reveal()
  await enter('[aria-label="回复日期"]', '2026-01-01')
  cleared()
  await reveal()
  await click('清除日期')
  cleared()
  expect(calls('trace_catalog').at(-1)).not.toHaveProperty('day')
  await reveal()
  await click('已保存')
  cleared()
  await reveal()
  await enter('[aria-label="保存分类"]', 'good')
  cleared()
  await reveal()
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
  try {
    document.dispatchEvent(new Event('visibilitychange'))
    await settle()
    cleared()
    hidden.mockReturnValue(false)
    document.dispatchEvent(new Event('visibilitychange'))
    await settle()
    cleared()
  } finally {
    hidden.mockRestore()
  }
  await reveal()
  await click('运行概览')
  await click('回复追踪')
  cleared()
  await reveal()
  offline = true
  await settle(5000)
  expect(page()).not.toContain('合成私密关键词')
  offline = false
  await settle(5000)
  cleared()
  expect(calls('trace_catalog').at(-1)).not.toHaveProperty('reveal')
  await reveal()
  state.config['logs.capture_scene'] = false
  await settle(5000)
  expect(page()).not.toContain('合成私密关键词')
  expect(page()).not.toContain('临时显示问答')
  expect(element<HTMLInputElement>(search).value).toBe('')
})

it('小屏下取消读取和权限变化都能丢弃已经在途的片段，关闭时不提供入口', async () => {
  vi.stubGlobal('innerWidth', 390)
  state.config['logs.capture_scene'] = false
  let deliver!: (data: unknown) => void
  const current = {tasks: state.tasks, incomplete: false, notice: '', next_before: null}
  const old = {...current, tasks: [{...state.tasks[0]!, question: '迟到的旧问答'}]}
  respond = data => data.reveal ? new Promise(resolve => { deliver = resolve }) : current
  await mount()
  await click('回复追踪')
  expect(page()).not.toContain('临时显示问答')
  expect(calls('trace_catalog')[0]).not.toHaveProperty('reveal')
  state.config['logs.capture_scene'] = true
  await settle(5000)
  await click('临时显示问答')
  await click('隐藏问答')
  deliver(old)
  await settle()
  expect(page()).not.toContain('迟到的旧问答')
  await click('临时显示问答')
  await enter('[aria-label="回复日期"]', '2025-12-15')
  deliver(old)
  await settle()
  expect(page()).not.toContain('迟到的旧问答')
  expect(calls('trace_catalog').at(-1)).toEqual({action: 'trace_catalog', day: '2025-12-15', saved: false})
  await click('已保存')
  await click('临时显示问答')
  await enter('[aria-label="保存分类"]', 'issue')
  deliver(old)
  await settle()
  expect(page()).toContain('已加载的回复中没有匹配项')
  expect(page()).not.toContain('迟到的旧问答')
  await enter('[aria-label="保存分类"]', '')
  expect(page()).toContain(taskId)
  await click('临时显示问答')
  state.profile++
  state.chat_scope = 'new-generation'
  await settle(5000)
  deliver(old)
  await settle()
  expect(page()).not.toContain('迟到的旧问答')
  expect(page()).toContain('临时显示问答')
})

it('已保存评测只复算筛选后的标注，缺材料单列，可从有变化的样本回看原任务', async () => {
  const detail = traceDetail()
  const tasks = [{...detail.task, label: 'good'}, {...detail.task, id: 'pending', todo: 'open'},
    {...detail.task, id: 'issue', label: 'issue'}]
  respond = body => {
    if (body.action === 'trace_evaluate')
      return body.id === 'issue' ? {compared: 0, missing: 2, changed: 0, incomplete: true}
        : {compared: 4, missing: 0, changed: 1, incomplete: false}
    if (body.action === 'trace_detail') return detail
    return {tasks, next_before: null, notice: '', incomplete: false}
  }
  await mount()
  await click('回复追踪')
  expect(page()).not.toContain('回放评测集')
  await click('已保存')
  await click('回放评测集（2）')
  expect(calls('trace_evaluate').map(c => c.id)).toEqual([taskId, 'issue'])
  expect(element('dialog').textContent).toContain('1 条有变化')
  expect(element('dialog').textContent).toContain('1 条无法比较')
  expect(element('dialog').textContent).toContain('2 项缺少一侧或两侧记录')
  await click('关闭评测')
  await enter('[aria-label=保存分类]', 'good')
  await click('回放评测集（1）')
  element('dialog .entry').click()
  await settle()
  expect(calls('trace_detail').at(-1)).toEqual({action: 'trace_detail', room: roomId, id: taskId})
  expect(calls('trace_replay')).toHaveLength(0)
  expect(document.querySelector('dialog')).toBeNull()
})

it('在首条回放期间关闭弹窗，后续样本不再读取', async () => {
  const {task} = traceDetail()
  const tasks = [{...task, label: 'good'}, {...task, id: 'later', label: 'issue'}]
  let finish!: (value: unknown) => void
  respond = body => body.action === 'trace_evaluate'
    ? new Promise(resolve => { finish = resolve }) : {tasks, next_before: null, notice: '', incomplete: false}
  await mount()
  await click('回复追踪')
  await click('已保存')
  await click('回放评测集（2）')
  await click('停止并关闭')
  finish({compared: 2, missing: 0, changed: 1, incomplete: false})
  await settle()
  expect(calls('trace_evaluate')).toHaveLength(1)
  expect(document.querySelector('dialog')).toBeNull()
})

type NoticeRecord = import('../src/api').Announcement

async function openAnnouncements(history: NoticeRecord[] = []) {
  respond = data => {
    if (data.action === 'notices') {
      const queue = (state.config['maintenance.announcements'] || []) as Pick<NoticeRecord, 'id' | 'room' | 'text'>[]
      const items = queue.map(n => ({...n, source: 'configured', queued: true, status: 'pending', attempts: 0, updated_at: null}))
      return {items: [...items, ...history], archived: history.filter(n => n.source === 'archived').length}
    }
    if (data.action === 'save') {
      Object.assign(state.config, data.changes)
      state.revision = 'r' + (calls('save').length + 1)
    }
    return {}
  }
  await mount()
  await click('群公告')
}

it('群公告保存草稿只写本机，取消排队后仍保留原文', async () => {
  await openAnnouncements()
  const text = '周五晚上见。\n记得带伞。'
  expect(element('.notice-layout select').textContent).not.toContain('测试二群')
  await enter('.notice-layout textarea', text)
  expect(element('.preview-text').textContent).toBe(text)
  await click('保存草稿')
  expect(calls('save')).toEqual([{action: 'save', revision: 'r1', changes: {notice_draft: text, notice_draft_room: roomId, notice_draft_plugins: []}}])
  expect(button('草稿已保存').disabled).toBe(true)
  await click('列入下次启动')
  expect(element('dialog').textContent).toContain('测试一群')
  expect(element('dialog').textContent).toContain(text)
  await click('取消', 'dialog')
  expect(calls('save')).toHaveLength(1)
  expect(calls('start')).toHaveLength(0)
  expect(element<HTMLTextAreaElement>('.notice-layout textarea').value).toBe(text)
  await click('待发与记录')
  expect(page()).toContain('还没有公告记录')
})

it('草稿原目标群停用时保留原文，重新选群前禁止列入启动', async () => {
  state.config.notice_draft = '这是另一个群的通知'
  state.config.notice_draft_room = otherId
  await openAnnouncements()
  expect(element('.notice-layout [role="alert"]').textContent).toContain('原来的群已停用')
  expect(button('列入下次启动').disabled).toBe(true)
  await enter('.notice-layout select', roomId)
  await click('保存草稿')
  expect(calls('save')[0]?.changes).toEqual({notice_draft_room:roomId, notice_draft:'这是另一个群的通知', notice_draft_plugins:[]})
  expect(calls('start')).toHaveLength(0)
})

it('群公告按确认的群加入待发，移出时保留其他群的公告和插件设置', async () => {
  state.groups[1]!.enabled = true
  const previous = {id: 'old', room: roomId, text: '一群原有安排', plugins: ['fixture']}
  state.config['maintenance.announcements'] = [previous]
  state.config.notice_draft = '  二群新安排  '
  await openAnnouncements()
  expect(button('列入下次启动').disabled).toBe(true)
  await enter('.notice-layout select', otherId)
  await click('列入下次启动')
  expect(element('dialog').textContent).toContain('测试二群')
  expect(calls('save')).toHaveLength(0)
  await click('确认加入待发', 'dialog')
  expect(calls('save')).toEqual([{action: 'save', revision: 'r1', changes: {
    'maintenance.announcements': [previous, {id: expect.stringMatching(/^notice-.+/), room: otherId, text: '二群新安排'}],
    notice_draft: '', notice_draft_room: '', notice_draft_plugins: [],
  }}])
  expect(element<HTMLSelectElement>('[aria-label="筛选状态"]').value).toBe('待发送')
  expect(document.querySelectorAll('.notice-item')).toHaveLength(2)
  await enter('[aria-label="查找公告"]', '测试二群')
  expect(document.querySelectorAll('.notice-item')).toHaveLength(1)
  element('.notice-item summary').click()
  await settle()
  await click('移出待发', '.notice-item[open]')
  expect(element('dialog').textContent).toContain('二群新安排')
  await click('移出待发', 'dialog')
  expect(calls('save')[1]).toEqual({action: 'save', revision: 'r2', changes: {'maintenance.announcements': [previous]}})
  expect(page()).toContain('没有匹配的公告')
  await enter('[aria-label="查找公告"]', '')
  expect(element('.notice-item summary').textContent).toContain('一群原有安排')
  expect(calls('start')).toHaveLength(0)
})

it('群公告的启动问候单独启停，不覆盖待发队列或未保存的正文', async () => {
  state.groups[1]!.enabled = true
  const queue = [{id: 'existing', room: roomId, text: '已安排的公告'}]
  state.config['maintenance.announcements'] = queue
  await openAnnouncements()
  await enter('.notice-layout textarea', '还在写的公告')
  await click('启动问候')
  element('.notice-layout [role=switch]').click()
  await settle()
  await enter('.notice-layout select', otherId)
  await enter('.notice-layout textarea', '  早上好  ')
  await click('保存问候设置')
  expect(element('dialog').textContent).toContain('测试二群')
  expect(calls('save')).toHaveLength(0)
  await click('保存并启用', 'dialog')
  expect(calls('save')[0]?.changes).toEqual({'maintenance.startup_greeting': {room: otherId, text: '早上好'}})
  element('.notice-layout [role=switch]').click()
  await settle()
  await click('保存问候设置')
  expect(calls('save')[1]?.changes).toEqual({'maintenance.startup_greeting': {}})
  expect(state.config['maintenance.announcements']).toEqual(queue)
  await click('写公告')
  expect(element<HTMLTextAreaElement>('.notice-layout textarea').value).toBe('还在写的公告')
  expect(element<HTMLSelectElement>('.notice-layout select').value).toBe(roomId)
})

it('群公告按 UTF-8 计入末尾换行，启动问候正文可用足 900 字节', async () => {
  await openAnnouncements()
  await enter('.notice-layout textarea', '好'.repeat(299) + 'ab')
  expect(page()).toContain('900 / 900 字节')
  expect(button('列入下次启动').disabled).toBe(false)
  await enter('.notice-layout textarea', '好'.repeat(300))
  expect(page()).toContain('901 / 900 字节')
  expect(button('列入下次启动').disabled).toBe(true)
  await click('启动问候')
  element('.notice-layout [role=switch]').click()
  await settle()
  await enter('.notice-layout textarea', '好'.repeat(300))
  expect(page()).toContain('900 / 900 字节')
  expect(button('保存问候设置').disabled).toBe(false)
  await enter('.notice-layout textarea', '好'.repeat(300) + 'a')
  expect(button('保存问候设置').disabled).toBe(true)
  expect(calls('save')).toHaveLength(0)
})

it('群公告记录按确认结果、归档来源和编号筛选，复制旧文前保护当前文稿', async () => {
  state.groups[1]!.enabled = true
  const sent = {id: 'seen', room: roomId, text: '', status: 'sent', updated_at: fixtureTime, attempts: 1, queued: false}
  await openAnnouncements([
    {...sent, source: 'history'},
    {...sent, id: 'check-01', source: 'history', status: 'unknown'},
    {...sent, id: 'archive-02', room: otherId, source: 'archived', text: '周末活动', status: 'archived', attempts: 0, updated_at: null},
  ])
  await enter('.notice-layout textarea', '今天的安排')
  await click('待发与记录')
  expect(document.querySelectorAll('.notice-item')).toHaveLength(3)
  await enter('[aria-label="筛选状态"]', '已确认')
  expect(document.querySelectorAll('.notice-item')).toHaveLength(1)
  expect(element('.notice-item summary').textContent).toContain('后台已确认')
  expect(element('.notice-item summary').textContent).toContain('未保留正文')
  expect(document.querySelector('.notice-item button')).toBeNull()
  await enter('[aria-label="筛选状态"]', '需核实')
  expect(element('.notice-item summary').textContent).toContain('结果待核实')
  await enter('[aria-label="查找公告"]', 'ARCHIVE-02')
  expect(page()).toContain('没有匹配的公告')
  await enter('[aria-label="筛选状态"]', '归档')
  expect(element('.notice-item summary').textContent).toContain('周末活动')
  element('.notice-item summary').click()
  await settle()
  await click('复制到编辑区', '.notice-item[open]')
  await click('取消', 'dialog')
  await click('写公告')
  expect(element<HTMLTextAreaElement>('.notice-layout textarea').value).toBe('今天的安排')
  await click('待发与记录')
  element('.notice-item summary').click()
  await settle()
  await click('复制到编辑区', '.notice-item[open]')
  await click('替换', 'dialog')
  expect(element<HTMLTextAreaElement>('.notice-layout textarea').value).toBe('周末活动')
  expect(element<HTMLSelectElement>('.notice-layout select').value).toBe(otherId)
  expect(calls('save')).toHaveLength(0)
})

it('群公告运行中允许存稿，停止后同群已有相同正文时拦住重复排队', async () => {
  state.running = state.connected = true
  state.config['maintenance.announcements'] = [{id: 'exists', room: roomId, text: '今晚八点见'}]
  await openAnnouncements()
  await enter('.notice-layout textarea', '  今晚八点见  ')
  expect(button('列入下次启动').disabled).toBe(true)
  await click('保存草稿')
  expect(calls('save')[0]?.changes).toEqual({notice_draft: '  今晚八点见  ', notice_draft_room:roomId, notice_draft_plugins:[]})
  state.running = state.connected = false
  await click('刷新状态')
  await click('列入下次启动')
  expect(page()).toContain('同一群已有这条公告')
  expect(document.querySelector('dialog')).toBeNull()
  expect(calls('save')).toHaveLength(1)
})
