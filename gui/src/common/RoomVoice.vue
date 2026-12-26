<script setup lang="ts">
import { computed, ref } from 'vue'
import { guardChanges, useConsole, useResult } from '../console'
import type { RoomVoice } from '../api'

const props = defineProps<{room: string}>()
const {post, run, pending, offline} = useConsole()
const {result, error, busy, load} = useResult<RoomVoice>()
const choice = ref('')
const saving = computed(() => pending.has('change_room_voice'))
const dirty = computed(() => !!result.value && choice.value !== (result.value.override || ''))
guardChanges(() => dirty.value)
defineExpose({dirty})

async function refresh() {
  await load(() => post('room_voice', {room: props.room}))
  if (result.value) choice.value = result.value.override || ''
}

async function save() {
  const updated = await run('change_room_voice', {room: props.room, voice: choice.value || null},
    choice.value ? '已更新本群音色' : '本群已恢复继承全局音色', false)
  if (updated) {
    result.value = updated
    choice.value = updated.override || ''
  }
}

void refresh()
</script>

<template>
  <form class="stack compact room-voice" @submit.prevent="save">
    <div class="row between wrap">
      <h3>群音色</h3>
      <p v-if="result">当前 {{ result.voice }}<small> · {{ result.override ? '本群覆盖' : '继承全局默认' }}</small></p>
    </div>
    <p v-if="error" role="alert" class="negative">{{ error }}</p>
    <button v-if="error" type="button" :disabled="busy || !!offline" @click="refresh">重新读取群音色</button>
    <p v-else-if="busy">正在读取群音色…</p>
    <template v-if="result">
      <div class="row wrap voice-choices">
        <select v-model="choice" aria-label="本群音色" :disabled="saving || !!offline">
          <option value="">继承全局默认（{{ result.default_voice }}）</option>
          <option v-if="result.override && !result.choices.includes(result.override)" :value="result.override" disabled>
            {{ result.override }}（未安装）
          </option>
          <option v-for="voice in result.choices" :key="voice" :value="voice">{{ voice }}</option>
        </select>
        <button type="submit" :disabled="saving || !!offline || !dirty">保存群音色</button>
      </div>
      <small v-if="!result.choices.length">未安装可选角色音色。</small>
    </template>
  </form>
</template>

<style scoped>
.room-voice { border-block: 1px solid var(--hair); padding-block: 16px; }
.room-voice .row p { font-size: 14px; color: var(--ink); }
.voice-choices select { flex: 1 1 178px; }
</style>
