import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import App from '../src/App.vue'
import type { Input, Person } from '../src/api'
import { makeState, otherId, roomId } from './fixture'

let app: ReturnType<typeof createApp> | undefined
const writes: Input<'change_member_voice'>[] = []
const member: Person = {id: 8, wxid: 'wxid_8', name: '小满', aliases: [], relation: '', fixed_voice: false}

async function settle() {
  await vi.advanceTimersByTimeAsync(0)
  await nextTick()
}

async function open({enabled = true, inRoom = true, historyOn = true, fail = false, person = member} = {}) {
  const state = makeState()
  state.config['members.history_enabled'] = historyOn
  state.plugins = [{...state.plugins[0]!, name: 'voice_reply', enabled,
    effective_rooms: inRoom ? [roomId] : [otherId]}]
  vi.stubGlobal('fetch', async (_url: string, request: RequestInit) => {
    if (!request.body) return Response.json(state)
    const { action, ...data } = JSON.parse(String(request.body))
    if (action === 'people') return Response.json({items: [person]})
    if (action === 'room_voice') return Response.json({voice: '星瞳', override: null, default_voice: '星瞳', choices: []})
    if (action === 'change_member_voice') {
      writes.push(data)
      if (fail) return Response.json({error: '成员绑定已变化'}, {status: 400})
      return Response.json({fixed_voice: data.enabled})
    }
    throw new Error('意外操作 ' + action)
  })
  app = createApp(App)
  app.mount('#root')
  await settle()
  Array.from(document.querySelectorAll('button')).find(item => item.textContent?.trim() === '群与成员')!.click()
  await settle()
  document.querySelector<HTMLButtonElement>('.member-row')!.click()
  await settle()
  return document.querySelector<HTMLInputElement>('dialog #fixed-voice')!
}

beforeEach(() => {
  vi.useFakeTimers()
  writes.length = 0
  sessionStorage.clear()
  localStorage.clear()
  document.body.innerHTML = '<div id="root"></div>'
  history.replaceState(null, '', '/#token=member-voice-test')
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  HTMLElement.prototype.scrollTo = () => {}
  HTMLElement.prototype.scrollIntoView = () => {}
})

afterEach(() => {
  app?.unmount()
  app = undefined
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('在成员资料中独立开关本群固定语音，携带最新绑定，成功后同步到列表', async () => {
  const toggle = await open()
  expect(toggle.checked).toBe(false)
  expect(document.querySelector('#voice-detail')?.textContent).toContain('原有回复偏好')
  toggle.click()
  await settle()
  expect(toggle.checked).toBe(true)
  expect(document.querySelector('.member-row')?.textContent).toContain('固定语音')
  toggle.click()
  await settle()
  expect(toggle.checked).toBe(false)
  expect(document.querySelector('.member-row')?.textContent).not.toContain('固定语音')
  expect(writes).toEqual([true, false].map(enabled => ({room: roomId, id: member.id, wxid: member.wxid, enabled})))
})

it('变更被拒时保留原来的固定语音状态并在成员资料里显示原因', async () => {
  const toggle = await open({person: {...member, fixed_voice: true}, fail: true})
  toggle.click()
  await settle()
  expect(toggle.checked).toBe(true)
  expect(document.querySelector('dialog')?.textContent).toContain('成员绑定已变化')
})

it.each([
  [{enabled: false}, '启用「语音回答」'],
  [{inRoom: false}, '适用群聊'],
  [{historyOn: false}, '开启聊天记录'],
  [{person: {...member, wxid: ''}}, '绑定微信 ID'],
  [{person: {...member, wxid: 'wxid_fixture_only'}}, '机器人自己'],
] as const)('不可用时禁用成员开关并提示原因 %s', async (options, hint) => {
  const toggle = await open(options)
  expect(toggle.disabled).toBe(true)
  expect(document.querySelector('#voice-detail')?.textContent).toContain(hint)
  toggle.click()
  expect(writes).toEqual([])
})
