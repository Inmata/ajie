<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { Person } from '../api'
import { useConsole, useResult } from '../console'
import type { Display } from '../draft'
import { roomName } from '../format'
import Search from './Search.vue'

const props = defineProps<{rooms: string[]}>()
const value = defineModel<Display>()
const {state, post} = useConsole()
const groups = computed(() => state.value.groups.filter(g => g.enabled && props.rooms.includes(g.id)))
const room = ref('')
const target = computed(() => groups.value.find(g => g.id === room.value)?.id || '')
const query = ref('')
const {result, busy, error, load} = useResult<Person[]>()
const bound = computed(() => result.value?.filter(p => p.wxid))
const ids = computed(() => String(value.value || '').split('\n').map(row => row.trim()).filter(Boolean))

function refresh() {
  const current = target.value
  return load(current ? async () => (await post('people', {room: current, query: query.value.trim()})).items : undefined)
}
watch(target, () => {
  query.value = ''
  void refresh()
})

function toggle(id: string) {
  value.value = (ids.value.includes(id) ? ids.value.filter(old => old !== id) : [...ids.value, id]).join('\n')
}
</script>

<template>
  <div v-if="groups.length" class="stack">
    <div class="field">
      <label for="picker-room">从本机群档案选人</label>
      <select id="picker-room" v-model="room">
        <option value="">选择已启用的群</option>
        <option v-for="group in groups" :key="group.id" :value="group.id">{{ roomName(group) }}</option>
      </select>
    </div>
    <template v-if="target">
      <div class="row wrap">
        <Search v-model="query" label="搜索姓名、别名或微信 ID" @keydown.enter.prevent="refresh"/>
        <button type="button" :disabled="busy" @click="refresh">查找成员</button>
      </div>
      <small v-if="error" role="alert" class="negative">{{ error }}</small>
      <small v-else-if="busy">正在读取本机档案</small>
      <small v-else-if="!bound?.length">没找到已绑定的成员，也可以直接填写微信 ID。</small>
      <div v-else class="divided bound-people">
        <label v-for="person in bound" :key="person.id" class="check item">
          <input type="checkbox" :checked="ids.includes(person.wxid)" @change="toggle(person.wxid)">
          <span>{{ person.name }}<small class="block">{{ person.wxid }}</small></span>
        </label>
      </div>
    </template>
  </div>
</template>

<style scoped>
.bound-people { max-height: 230px; overflow: auto; }
</style>
