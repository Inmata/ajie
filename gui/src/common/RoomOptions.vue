<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { Field, RoomOverrides } from '../api'
import { useConsole } from '../console'
import { parseValue, type Display } from '../draft'
import { roomName } from '../format'
import Empty from './Empty.vue'
import FieldInput from './FieldInput.vue'

const props = defineProps<{
  fields: Field[]
  defaults: Record<string, Display>
  selected: string[]
  saved: RoomOverrides
  busy: boolean
}>()
const {state} = useConsole()
const room = ref('')
const edits = ref<RoomOverrides>({})
const dirty = computed(() => Object.keys(edits.value).length > 0)
const choices = computed(() => {
  const list = state.value.groups.map(group => ({
    id: group.id, name: roomName(group),
    hint: !group.enabled ? '群已停用' : props.selected.includes(group.id) ? '' : '不在适用群聊内',
  }))
  for (const id of Object.keys(props.saved)) {
    if (!list.some(g => g.id === id)) list.push({id, name: id, hint: '未绑定'})
  }
  return list
})
watch(choices, list => {
  if (!list.some(g => g.id === room.value)) room.value = (list.find(g => !g.hint) || list[0])?.id || ''
}, {immediate: true})
const selected = computed(() => choices.value.find(g => g.id === room.value))
const values = computed(() => ({...props.saved[room.value], ...edits.value[room.value]}))
const error = computed(() => {
  for (const [id, patch] of Object.entries(edits.value)) {
    const group = choices.value.find(g => g.id === id)
    for (const field of props.fields) {
      const value = patch[field.key]
      if (value == null) continue
      if (!group || group.hint) return `请将「${group?.name || id}」加入适用群聊，或清除本次单独设置。`
      try {
        parseValue(field, value)
      } catch (e) {
        return `${group.name} · ${field.label} · ${(e as Error).message}`
      }
    }
  }
  return ''
})

function change(key: string, input: Display | undefined) {
  const id = room.value
  const value = typeof input === 'number' ? input : null
  const patch = {...edits.value[id]}
  if (value === (props.saved[id]?.[key] ?? null)) delete patch[key]
  else patch[key] = value
  if (Object.keys(patch).length) edits.value[id] = patch
  else delete edits.value[id]
}

defineExpose({edits, dirty, error, reset: () => { edits.value = {} }})
</script>

<template>
  <div class="stack form-area room-options">
    <Empty v-if="!choices.length" title="还没有添加群聊" hint="添加并启用群聊后，可以在这里单独调整参数。"/>
    <template v-else>
      <div class="field">
        <div class="row between wrap">
          <label for="options-room">选择群聊</label>
          <small>{{ room }}</small>
        </div>
        <select id="options-room" v-model="room" :disabled="busy">
          <option v-for="g in choices" :key="g.id" :value="g.id">
            {{ g.name }}{{ g.hint ? ' · ' + g.hint : '' }}{{ edits[g.id] ? ' · 未保存' : '' }}
          </option>
        </select>
      </div>
      <p v-if="selected?.hint" class="callout">{{ selected.hint }}，仅可撤销已有的单独设置。</p>
      <small v-else>留空跟随全局值。填入数字只影响本群，保存后自动重载。</small>
      <div v-for="field in fields" :key="room + field.key" class="room-option">
        <fieldset :disabled="busy || !!selected?.hint">
          <FieldInput :model-value="values[field.key] ?? ''" :field="field" hide-policy
            :placeholder="String(defaults[field.key] ?? '')" @update:model-value="change(field.key, $event)"/>
        </fieldset>
        <div class="row between wrap option-state">
          <small v-if="values[field.key] == null">跟随全局 {{ defaults[field.key] }}</small>
          <small v-else><strong>本群单独设置</strong> · 全局 {{ defaults[field.key] }}</small>
          <button v-if="values[field.key] != null" class="link" type="button" :disabled="busy"
            :aria-label="field.label + '恢复继承'" @click="change(field.key, null)">恢复继承</button>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.room-options { gap: 10px; }
.room-option { padding-top: 13px; border-top: 1px solid var(--hair); }
.option-state { gap: 0 10px; margin-top: 5px; }
.option-state strong { color: var(--focus); font-weight: 550; }
.option-state .link { min-height: 25px; padding-block: 1px; }
@container fields (min-width: 290px) {
  .room-option :deep(.field.number) {
    grid-template-columns: minmax(0, 1fr) 106px;
    align-items: center;
    gap: 4px 16px;
  }
  .room-option :deep(.field.number input) {
    grid-column: 2;
    grid-row: 1 / span 2;
    text-align: right;
    font-variant-numeric: tabular-nums;
  }
  .room-option :deep(.field.number > small) { grid-column: 1; }
}
</style>
