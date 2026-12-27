import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import App from '../src/App.vue'
import type { Input, Values } from '../src/api'
import { makeState, otherId, roomId } from './fixture'

let app: ReturnType<typeof createApp>
const writes: Input<'plugin'>[] = []
const lookups: string[] = []
const input = (selector: string) => document.querySelector<HTMLInputElement>('#plugin-draft ' + selector)!

async function settle() {
  await vi.advanceTimersByTimeAsync(0)
  await nextTick()
}

function button(label: string) {
  const found = Array.from(document.querySelectorAll('button')).find(
    b => b.textContent?.trim() === label || b.getAttribute('aria-label') === label,
  )
  if (!found) throw new Error('缺少按钮 ' + label)
  return found
}
async function click(label: string) {
  const action = button(label)
  expect(action.matches(':disabled')).toBe(false)
  action.click()
  await settle()
}
async function fill(selector: string, value: string) {
  const el = input(selector)
  el.value = value
  el.dispatchEvent(new Event(el.tagName === 'SELECT' ? 'change' : 'input', {bubbles: true}))
  await settle()
}
async function open(name: string, settings: Values) {
  const state = makeState()
  const key = name === 'mention_chat' ? 'tools' : 'member_names'
  state.plugins = [{...state.plugins[0]!, name, source: 'builtin', fields: [
    {key: 'count', label: '轮数', type: 'number', apply: 'reload', default: 5},
    {key, label: key, type: 'json', apply: 'reload', default: {}},
  ], settings}]
  vi.stubGlobal('fetch', async (_url: string, request: RequestInit) => {
    if (!request.body) return Response.json(state)
    const data = JSON.parse(String(request.body))
    if (data.action === 'plugin') writes.push(data)
    if (data.action === 'people') {
      lookups.push(data.room)
      return Response.json({items: [{id: 1, name: '小林', wxid: 'wxid_lin'}, {id: 2, name: '未绑定', wxid: ''}]})
    }
    return Response.json({})
  })
  app = createApp(App)
  app.mount('#root')
  await settle()
  await click('插件中心')
  document.querySelector<HTMLButtonElement>('.plugin-link')!.click()
  await settle()
  await click('插件参数')
  expect(input('textarea')).toBeNull()
}

beforeEach(() => {
  vi.useFakeTimers()
  document.body.innerHTML = '<div id="root"></div>'
  sessionStorage.clear()
  history.replaceState(null, '', '/#token=plugin-parameters')
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  HTMLElement.prototype.scrollTo = () => {}
  HTMLElement.prototype.scrollIntoView = () => {}
  writes.length = lookups.length = 0
})
afterEach(() => {
  app.unmount()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('阈值可以为零，越界阻止保存，恢复默认只移除指定项', async () => {
  await open('mention_chat', {tools: {vision_threshold: 0.75, custom: {keep: true}}})
  expect(input('[name=vision_threshold]').value).toBe('0.75')
  expect(input('[name=search_threshold]').placeholder).toContain('0.7')
  await fill('[name=search_threshold]', '1.1')
  expect(button('保存修改').disabled).toBe(true)
  await fill('[name=search_threshold]', '0')
  await click('识图阈值恢复默认值')
  await click('保存修改')
  expect(writes[0]?.settings).toEqual({tools: {search_threshold: 0, custom: {keep: true}}})
})

it('未填写的阈值沿用后台默认，修改其他参数时不会生成工具配置', async () => {
  await open('mention_chat', {})
  await fill('[name=vision_threshold]', '1')
  await fill('[name=vision_threshold]', '')
  await fill('[name=count]', '4')
  await click('保存修改')
  expect(writes[0]?.settings).toEqual({count: 4})
})

it('旧开关需明确移除，提交时保留其他自定义参数', async () => {
  await open('mention_chat', {tools: {enabled: false, search_threshold: 1, custom: '旧设置'}})
  expect(input('[name=vision_threshold]').matches(':disabled')).toBe(true)
  await click('移除旧开关，改用插件设置')
  await fill('[name=vision_threshold]', '0.45')
  await click('保存修改')
  expect(writes[0]?.settings).toEqual({tools: {vision_threshold: 0.45, search_threshold: 1, custom: '旧设置'}})
})

it('成语接龙按群改名，切群仍校验未完成的输入，保留停用群和已解绑群配置', async () => {
  const previous = {
    [roomId]: {wxid_old: '原名'}, [otherId]: {wxid_lin: '二群昵称'}, '10003@chatroom': {wxid_x: '旧群'},
  }
  await open('idiom_chain', {member_names: previous})
  await fill('#idiom-room', roomId)
  expect(input('#idiom-people').children).toHaveLength(1)
  expect(input('#idiom-people option').textContent).toBe('小林')
  await fill('#idiom-member', 'wxid_old')
  expect(button('添加成员').disabled).toBe(true)
  await fill('#idiom-member', 'wxid_lin')
  await click('添加成员')
  await fill('#idiom-room', otherId)
  expect(input('#idiom-name-wxid_lin').value).toBe('二群昵称')
  expect(input('#idiom-name-wxid_lin').disabled).toBe(true)
  expect(button('保存修改').disabled).toBe(true)
  await fill('#idiom-room', '10003@chatroom')
  expect(input('#idiom-name-wxid_x').value).toBe('旧群')
  expect(lookups).toEqual([roomId])
  await fill('#idiom-room', roomId)
  await fill('#idiom-name-wxid_lin', '长'.repeat(65))
  expect(button('保存修改').disabled).toBe(true)
  await fill('#idiom-name-wxid_lin', '一群小林')
  await click('移除 wxid_old 的显示名')
  await click('保存修改')
  expect(writes[0]?.settings).toEqual({member_names: {...previous, [roomId]: {wxid_lin: '一群小林'}}})
})

it('只选群和成员不会生成空昵称或替换现有群的设置', async () => {
  await open('idiom_chain', {member_names: {[otherId]: {wxid_x: '小雪'}}})
  await fill('#idiom-room', roomId)
  await fill('#idiom-member', 'wxid_manual')
  await fill('[name=count]', '6')
  await click('保存修改')
  expect(writes[0]?.settings).toEqual({count: 6})
})
