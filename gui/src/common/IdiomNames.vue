<script setup lang="ts">
import { computed, ref, watch, watchEffect } from 'vue'
import type { Person } from '../api'
import { useConsole, useResult } from '../console'
import type { Display } from '../draft'
import { roomName } from '../format'

const props = defineProps<{selected: string[]}>()
const value = defineModel<Display>()
const error = defineModel<string>('error')
const {state, post} = useConsole()
const {result, busy, error: lookupError, load} = useResult<Person[]>()
const room = ref('')
const member = ref('')
const names = computed<Record<string, Record<string, string>>>(() => JSON.parse(String(value.value)))
const rooms = computed(() => {
  const list = state.value.groups.map(group => ({
    id: group.id, name: roomName(group),
    hint: !group.enabled ? '群已停用' : props.selected.includes(group.id) ? '' : '不在适用群聊内',
  }))
  for (const id of Object.keys(names.value)) {
    if (!list.some(group => group.id === id)) list.push({id, name: id, hint: '未绑定'})
  }
  return list
})
const current = computed(() => rooms.value.find(group => group.id === room.value))
const editable = computed(() => current.value && !current.value.hint ? current.value.id : '')
const entries = computed(() => names.value[room.value] ?? {})
const problem = computed(() => {
  if (!member.value) return ''
  if (Object.hasOwn(entries.value, member.value)) return '已添加这位成员，请在下方直接修改显示名。'
  if (!/^[\w.@-]{1,127}$/.test(member.value) || member.value.endsWith('@chatroom') ||
    member.value.startsWith('gh_') || ['weixin', 'fmessage', 'newsapp', 'floatbottle', 'filehelper'].includes(member.value))
    return '请填写个人微信 ID。'
  return ''
})
watch(editable, id => {
  member.value = ''
  void load(id ? async () => (await post('people', {room: id})).items.filter(person => person.wxid) : undefined)
})
watchEffect(() => {
  for (const group of rooms.value) {
    for (const [id, name] of Object.entries(names.value[group.id] ?? {})) {
      if (!name.trim() || Array.from(name).length > 64 || /[\n\r\0]/.test(name)) {
        error.value = group.name + ' · ' + id + ' 的显示名需要填写 1 到 64 个字，限单行。'
        return
      }
    }
  }
  error.value = ''
})
function change(id: string, name?: string) {
  const group = {...entries.value}
  if (name == null) delete group[id]
  else group[id] = name
  const updated = {...names.value}
  if (Object.keys(group).length) updated[room.value] = group
  else delete updated[room.value]
  value.value = JSON.stringify(updated, null, 2)
}
function add() {
  if (!editable.value || !member.value || problem.value) return
  change(member.value, '')
  member.value = ''
}
</script>

<template>
  <div class="stack compact">
    <div class="field">
      <label for="idiom-room">成员显示名</label>
      <small>只影响成语接龙艾特成员时使用的名字。移除后沿用群内称呼。</small>
      <select id="idiom-room" v-model="room">
        <option value="">选择群聊</option>
        <option v-for="group in rooms" :key="group.id" :value="group.id">
          {{ group.name }}{{ group.hint ? ' · ' + group.hint : '' }} · {{ Object.keys(names[group.id] ?? {}).length }} 人
        </option>
      </select>
    </div>
    <div v-if="editable" class="field">
      <label for="idiom-member">选择本群成员或填写微信 ID</label>
      <div class="row">
        <input id="idiom-member" v-model.trim="member" list="idiom-people" autocomplete="off"
          placeholder="搜索姓名或输入个人微信 ID" @keydown.enter.prevent="add">
        <datalist id="idiom-people">
          <option v-for="person in busy ? [] : result" :key="person.id" :value="person.wxid">{{ person.name }}</option>
        </datalist>
        <button type="button" :disabled="!member || !!problem" @click="add">添加成员</button>
      </div>
      <small v-if="problem" class="negative" role="alert">{{ problem }}</small>
      <small v-else-if="lookupError" class="negative">{{ lookupError }}，也可以直接填写微信 ID。</small>
      <small v-else-if="busy">正在读取本群档案</small>
    </div>
    <small v-else-if="current">{{ current.hint }}，仅可移除已有的显示名。</small>
    <div v-for="(name, id) in entries" :key="room + id" class="field">
      <label :for="'idiom-name-' + id">{{ id }}</label>
      <div class="row">
        <input :id="'idiom-name-' + id" :value="name" :disabled="!editable" placeholder="请输入显示名，最多 64 字"
          @input="change(id, ($event.target as HTMLInputElement).value)">
        <button class="link negative" type="button" :aria-label="'移除 ' + id + ' 的显示名'"
          @click="change(id)">移除</button>
      </div>
    </div>
  </div>
</template>
