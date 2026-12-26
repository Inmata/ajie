import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import App from '../src/App.vue'
import type { Action, State, Values } from '../src/api'
import { fixtureTime, makeState, otherId, roomId, taskId } from './fixture'

let app: ReturnType<typeof createApp>
let state: State
let respond: (data: Values) => unknown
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
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    const headers = new Headers(init.headers)
    const body = init.body ? JSON.parse(String(init.body)) : undefined
    requests.push({url, headers, body})
    if (offline) throw new TypeError('offline')
    const reply = body ? await respond(body) : state
    return reply instanceof Response ? reply : Response.json(reply)
  })
  // jsdom 尚未实现浏览器原生对话框和滚动布局。
  HTMLElement.prototype.scrollTo = () => {}
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  app = createApp(App)
})

afterEach(() => {
  app.unmount()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

async function settle(ms = 0) {
  await vi.advanceTimersByTimeAsync(ms)
  await nextTick()
}
async function mount() {
  app.mount('#app')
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

it('无会话凭据时提示从桌面打开，保持本机服务未调用', async () => {
  history.replaceState(null, '', '/')
  await mount()
  expect(requests).toHaveLength(0)
  expect(page()).toContain('请从桌面端重新打开管理台')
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
  await enter('[name="llm.model"]', 'offline-trial')
  await click('保存并进入')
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

it('无法保存时保留草稿并支持取消离开页面', async () => {
  respond = () => Response.json({error: '输入值不合适'}, {status: 400})
  await mount()
  await click('系统设置')
  await click('测试扩展')
  await enter('[name="test.extra"]', '4')
  await click('保存修改')
  expect(calls('save')[0]?.changes).toEqual({'test.extra': 4})
  expect(page()).toContain('输入值不合适')
  await click('群与成员')
  await click('取消')
  expect(element<HTMLInputElement>('[name="test.extra"]').value).toBe('4')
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
    {action: 'chat', history: [], text: '甲'},
    {action: 'chat', history: [{role: 'user', content: '甲'}, {role: 'assistant', content: '<em>离线答复</em>'}], text: '乙'},
  ])
  expect(page()).toContain('<em>离线答复</em>')
  expect(document.querySelector('em')).toBeNull()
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

it('旧配置按目录预览，修改路径立即使旧预览失效，确认后才应用', async () => {
  respond = data => data.preview ? {details: ['导入离线夹具']} : {}
  await mount()
  await click('系统设置')
  await click('备份与迁移')
  await click('导入旧配置')
  await enter('#legacy-path', 'D:\\first')
  await click('预览')
  expect(page()).toContain('导入离线夹具')
  await enter('#legacy-path', 'D:\\second')
  expect(page()).not.toContain('应用导入')
  await click('预览')
  await click('应用导入')
  expect(calls('migrate')).toHaveLength(2)
  await click('确认导入')
  expect(calls('migrate').at(-1)).toEqual({action: 'migrate', path: 'D:\\second', preview: false})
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
      {id: roomId, name: '测试一群', enabled: true},
      {id: otherId, name: '测试二群', enabled: false},
      {id, name: '虚构群', enabled: true},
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

it('服务运行时禁用恢复，停机后核对备份再执行', async () => {
  state.running = true
  await mount()
  await click('系统设置')
  await click('备份与迁移')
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

it('导入人格只发送确认后的 JSON 与当前版本', async () => {
  await mount()
  await click('人格与试聊')
  const field = element<HTMLInputElement>('input[accept="application/json,.json"]')
  const persona = {name: '测试名', voice: '虚构音色', prompt: '测试设定'}
  Object.defineProperty(field, 'files', {value: [{name: 'fixture.json', text: async () => JSON.stringify(persona)}]})
  field.dispatchEvent(new Event('change'))
  await settle()
  expect(calls('persona_import')).toHaveLength(0)
  await click('确认导入')
  expect(calls('persona_import')).toEqual([{action: 'persona_import', persona, revision: 'r1'}])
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

it('任务筛选支持后台提供的群名称，截断明细保留说明', async () => {
  state.tasks[0]!.room = '测试一群'
  respond = () => ({task: state.tasks[0], events: [], truncated: true})
  await mount()
  await click('任务与诊断')
  await enter('[aria-label="任务所在群"]', '测试一群')
  element('.task-row').click()
  await settle()
  expect(page()).toContain('当前只显示部分处理步骤')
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
