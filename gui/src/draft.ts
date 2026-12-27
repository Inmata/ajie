import { computed, ref, watch } from 'vue'
import type { Field, Values } from './api'
import { guardChanges, useConsole } from './console'

export type Display = string | number | boolean | null
export const applyLabels = {live: '即时生效', reload: '保存后自动重载', restart: '重启生效', stop: '保存前需停止服务'}

export function fieldGroups(fields: Field[], bucket: (field: Field) => string) {
  const groups = new Map<string, Field[]>()
  for (const field of fields) {
    const title = bucket(field)
    if (!groups.has(title)) groups.set(title, [])
    groups.get(title)!.push(field)
  }
  return Array.from(groups, ([title, items]) => {
    const policy = items[0]!.apply
    const common = items.every(field => field.apply === policy)
    return {title, items, common, hint: common ? applyLabels[policy] : ''}
  })
}

export function display(field: Field, saved: unknown): Display {
  const value = saved ?? field.default
  switch (field.type) {
    case 'secret': return ''
    case 'bool': return !!value
    case 'list': return (value as string[] | undefined)?.join('\n') ?? ''
    case 'json': return JSON.stringify(value ?? {}, null, 2)
    case 'number': return value == null ? '' : Number(value)
    default: return String(value ?? '')
  }
}

export function parseValue(field: Field, value: Display) {
  if (field.type === 'list') return String(value).split(/\r?\n/).map(line => line.trim()).filter(Boolean)
  if (field.type === 'number') {
    if (value === '' || !Number.isFinite(Number(value))) throw new Error('请填写数字。')
    const number = Number(value)
    if (field.step === 1 && !Number.isInteger(number)) throw new Error('请填写整数。')
    if (field.min != null && number < field.min) throw new Error('最小值为 ' + field.min)
    if (field.max != null && number > field.max) throw new Error('最大值为 ' + field.max)
    return number
  }
  if (field.type === 'json') {
    let data: unknown
    try {
      data = JSON.parse(String(value))
    } catch {
      throw new Error('请检查 JSON 中的引号、逗号和括号。')
    }
    if (!data || typeof data !== 'object') throw new Error('请填写 JSON 对象或数组。')
    return data
  }
  return value
}

export function useDraft(
  fieldSource: () => Field[],
  valueSource: () => Values,
  extraDirty = () => false,
) {
  const { state, ask, run } = useConsole()
  const revision = ref('')
  const fields = ref<Field[]>([])
  const values = ref<Record<string, Display>>({})
  const saved = ref<Values>({})
  let initial: Record<string, Display>

  function reset() {
    fields.value = fieldSource()
    revision.value = state.value.revision
    saved.value = valueSource()
    initial = Object.fromEntries(fields.value.map(f => [f.key, display(f, saved.value[f.key])]))
    values.value = {...initial}
  }
  reset()

  const changed = computed(() => fields.value.filter(f => initial[f.key] !== values.value[f.key]))
  const dirty = computed(() => !!changed.value.length || extraDirty())
  const requiresStop = computed(() => state.value.running && changed.value.some(field => field.apply === 'stop'))
  const conflict = computed(() => revision.value !== state.value.revision)
  const validation = computed(() => {
    const errors: Record<string, string> = {}
    const changes: Values = {}
    for (const field of changed.value) {
      try {
        changes[field.key] = parseValue(field, values.value[field.key]!)
      } catch (e) {
        errors[field.key] = (e as Error).message
      }
    }
    return {errors, changes, valid: !Object.keys(errors).length}
  })

  watch(() => state.value.revision, () => {
    if (!dirty.value) reset()
  })
  guardChanges(() => dirty.value)

  async function prepare() {
    if (conflict.value || requiresStop.value || !validation.value.valid) return
    const changes = validation.value.changes
    const revoke = changes['logs.trace'] === false || changes['members.history_enabled'] === false || changes['members.daily_clear'] === true
    if ((revoke || changes['logs.capture_scene'] === false) && !await ask({
      title: revoke ? '清除本机追踪资料？' : '关闭保存对话现场？',
      body: revoke ? '保存后会清除本机已记录的对话现场、收藏、待办和微信收件记录，无法恢复。'
        : '保存后会清除对话现场和冻结样本中的聊天原文、提示词和答复，保留标注、待办和微信收件时间。',
      ok: '关闭并清除', danger: true,
    })) return
    const cleared = changed.value.filter(f => f.type === 'secret' && values.value[f.key] === null)
    if (cleared.length && !await ask({
      title: '清除已保存的密钥？',
      body: '以下密钥将被移除，依赖它们的功能可能暂停。\n' + cleared.map(f => f.label).join('、'),
      ok: '清除并保存', danger: true,
    })) return
    return {revision: revision.value, changes: validation.value.changes}
  }

  async function save() {
    const changes = await prepare()
    if (!changes || !await run('save', changes, '配置已保存')) return
    reset()
    return true
  }

  return {fields, values, saved, revision, changed, dirty, conflict, requiresStop, validation, prepare, reset, save}
}
