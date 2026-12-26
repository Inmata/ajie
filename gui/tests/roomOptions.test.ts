import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import App from '../src/App.vue'
import type { Input, State } from '../src/api'
import { makeState, otherId, roomId } from './fixture'

let state: State
let app: ReturnType<typeof createApp>
const writes: Input<'plugin'>[] = []

async function settle(ms = 0) {
  await vi.advanceTimersByTimeAsync(ms)
  await nextTick()
}

function button(text: string) {
  const found = Array.from(document.querySelectorAll('button')).find(
    b => b.textContent?.trim() === text || b.getAttribute('aria-label') === text,
  )
  if (!found) throw new Error('缺少按钮 ' + text)
  return found
}

async function click(text: string) {
  const action = button(text)
  expect(action.disabled).toBe(false)
  action.click()
  await settle()
}

const choice = () => document.querySelector<HTMLSelectElement>('#options-room')!
const local = (key = 'limit') => document.querySelector<HTMLInputElement>(`dialog input[name="${key}"][placeholder]`)!
const global = () => document.querySelector<HTMLInputElement>('#plugin-draft input[name="limit"]')!
const body = () => document.querySelector('dialog')!.textContent || ''

async function enter(input: HTMLInputElement | HTMLSelectElement, value: string) {
  input.value = value
  input.dispatchEvent(new Event(input.tagName === 'SELECT' ? 'change' : 'input', {bubbles: true}))
  await settle()
}

beforeEach(async () => {
  vi.useFakeTimers()
  document.body.innerHTML = '<div id="root"></div>'
  sessionStorage.clear()
  history.replaceState(null, '', '/#token=room-test')
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  HTMLElement.prototype.scrollTo = () => {}
  HTMLElement.prototype.scrollIntoView = () => {}
  state = makeState()
  state.groups = state.groups.map(group => ({...group, enabled: true}))
  state.plugins = [{...state.plugins[0]!, source: 'builtin', name: 'proactive_chat', fields: [
    {key: 'limit', label: '窗口内发言上限', type: 'number', per_room: true, min: 1, max: 30, step: 1, apply: 'reload'},
    {key: 'gap_seconds', label: '两次间隔秒数', type: 'number', per_room: true, min: 0, max: 3600, step: 1, apply: 'reload'},
    {key: 'mention_aliases', label: '艾特别名', type: 'list', apply: 'reload'},
  ], settings: {limit: 5, gap_seconds: 60, mention_aliases: []}, room_overrides: {[otherId]: {limit: 3}}}]
  writes.length = 0
  vi.stubGlobal('fetch', async (_url: string, request: RequestInit) => {
    if (!request.body) return Response.json(state)
    const data = JSON.parse(String(request.body))
    if (data.action === 'plugin') writes.push(data)
    return Response.json({})
  })
  app = createApp(App)
  app.mount('#root')
  await settle()
  await click('插件中心')
  document.querySelector<HTMLButtonElement>('.plugin-link')!.click()
  await settle()
  await click('分群参数')
})

afterEach(() => {
  app.unmount()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('不同群分别显示实际值，改全局只影响继承项，保存只提交真正改过的字段', async () => {
  expect(choice().value).toBe(roomId)
  expect(local().value).toBe('')
  expect(local().placeholder).toBe('5')
  expect(body()).toContain('跟随全局 5')
  expect(document.querySelector('dialog [name="mention_aliases"]:not(#plugin-draft *)')).toBeNull()
  await enter(local(), '5')
  await enter(local('gap_seconds'), '0')
  await enter(choice(), otherId)
  expect(local().value).toBe('3')
  await click('插件参数')
  await enter(global(), '8')
  await click('分群参数')
  expect(local().value).toBe('3')
  expect(local().placeholder).toBe('8')
  await click('窗口内发言上限恢复继承')
  expect(local().value).toBe('')
  expect(body()).toContain('跟随全局 8')
  await enter(choice(), roomId)
  expect(local().value).toBe('5')
  await click('保存修改')
  expect(writes).toEqual([{
    action: 'plugin', op: 'save', name: 'proactive_chat', revision: 'r1', settings: {limit: 8},
    room_overrides: {[roomId]: {limit: 5, gap_seconds: 0}, [otherId]: {limit: null}},
  }])
})

it('跨群切换仍会阻止非法输入，清空单项恢复继承', async () => {
  await enter(local(), '31')
  expect(body()).toContain('最大值为 30')
  await enter(choice(), otherId)
  expect(button('保存修改').disabled).toBe(true)
  await enter(choice(), roomId)
  await enter(local(), '2.5')
  expect(body()).toContain('请填写整数')
  await enter(local(), '')
  await enter(choice(), otherId)
  await enter(local(), '')
  await click('保存修改')
  expect(writes[0]?.room_overrides).toEqual({[otherId]: {limit: null}})
})

it('排除群不能新设参数，已保存的覆盖可以撤销，未保存的修改不越过版本冲突', async () => {
  await click('适用群聊')
  document.querySelector<HTMLInputElement>(`dialog input[value="${otherId}"]`)!.click()
  await settle()
  await click('分群参数')
  await enter(choice(), otherId)
  expect(local().matches(':disabled')).toBe(true)
  await click('窗口内发言上限恢复继承')
  await enter(choice(), roomId)
  await enter(local(), '4')
  state.revision = 'r2'
  await settle(5000)
  expect(local().value).toBe('4')
  expect(button('保存修改').disabled).toBe(true)
  expect(writes).toHaveLength(0)
})

it('删除群后仍能清除旧覆盖，名称与其他群的全局值保持分开', async () => {
  state.groups = state.groups.filter(group => group.id !== otherId)
  state.revision = 'r2'
  await settle(5000)
  await enter(choice(), otherId)
  expect(body()).toContain('未绑定')
  expect(local().value).toBe('3')
  expect(local().matches(':disabled')).toBe(true)
  await click('窗口内发言上限恢复继承')
  await click('保存修改')
  expect(writes[0]).toMatchObject({revision: 'r2', room_overrides: {[otherId]: {limit: null}}})
  state.plugins[0]!.room_overrides = {}
  state.revision = 'r3'
  await settle(5000)
  expect(choice().value).toBe(roomId)
  expect(choice().options).toHaveLength(1)
  expect(local().placeholder).toBe('5')
  expect(body()).toContain('跟随全局 5')
})
