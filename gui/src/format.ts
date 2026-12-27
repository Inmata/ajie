import type { Plugin, Room, State, Task } from './api'

export const taskLabels: Record<Task['status'], string> = {
  running: '运行中', success: '已完成', failed: '失败', partial: '部分交付',
  cancelled: '已取消', skipped: '已跳过', pending: '等待中', ended: '已结束',
}

export const pluginLabels: Record<Plugin['state'], string> = {
  active: '运行中', disabled: '已停用', failed: '运行异常', missing: '缺少依赖',
  busy: '处理中', draining: '正在停用', ready: '待启动',
}

export const number = (value: number) => value.toLocaleString('zh-CN')
export const matches = (query: string, ...texts: string[]) =>
  texts.join(' ').toLocaleLowerCase().includes(query.trim().toLocaleLowerCase())

export function stamp(value?: string | null, full = false) {
  if (!value) return '—'
  // 任务和统计已按设置中的显示时区分桶，保留接口给出的当地时间。
  const clock = value.slice(11, 19)
  return full ? value.slice(5, 10).replace('-', '/') + ' ' + clock.slice(0, 5) : clock
}

export function duration(ms?: number | null) {
  if (ms == null) return '—'
  if (ms < 1000) return Math.round(ms) + ' 毫秒'
  if (ms < 60000) return +(ms / 1000).toFixed(2) + ' 秒'
  const seconds = Math.round(ms / 1000)
  return Math.floor(seconds / 60) + ' 分 ' + seconds % 60 + ' 秒'
}

export function size(bytes: number) {
  if (bytes < 1024) return bytes + ' B'
  if (bytes < 1048576) return +(bytes / 1024).toFixed(1) + ' KiB'
  return +(bytes / 1048576).toFixed(1) + ' MiB'
}

export function runtime(state: State) {
  if (state.error) return {label: '需要处理', kind: 'failed'}
  if (!state.running) return {label: '已停止', kind: 'muted'}
  if (state.mode === 'offline') return {label: '离线运行', kind: 'pending'}
  if (!state.connected) return {label: '微信未连接', kind: 'pending'}
  return {label: '微信已连接', kind: 'active'}
}

export const roomName = (room: Room) => room.name || room.id
export function taskRoomName(groups: Room[], id: string) {
  const room = groups.find(group => group.id === id)
  if (!room) return id
  const name = roomName(room)
  return groups.some(group => group.id !== id && roomName(group) === name)
    ? name + '（' + id.split('@')[0] + '）' : name
}
export const trimRoom = ({id, name, enabled, images}: Room): Room => ({id, name, enabled, images})
export const scheduled = (r: {queued: boolean; status: string}) => r.queued && ['pending', 'not_submitted'].includes(r.status)
export const idPattern = '[0-9]+@chatroom'
