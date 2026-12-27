<script setup lang="ts">
import { BookMarked, Download, History, Upload } from '@lucide/vue'
import { computed, ref } from 'vue'
import type { Persona, Values } from '../api'
import { useConsole } from '../console'
import AvatarEditor from '../common/AvatarEditor.vue'
import ConfigForm from '../common/ConfigForm.vue'
import TrialChat from '../common/TrialChat.vue'
import PresetSheet from '../common/PresetSheet.vue'
import RoomPersonaSheet from '../common/RoomPersonaSheet.vue'

const { state, run, pending, ask, notify } = useConsole()
const config = ref<InstanceType<typeof ConfigForm>>()
const input = ref<HTMLInputElement>()
const showRooms = ref(false)
const showPresets = ref(false)
const persona = computed<Persona>(() => {
  const fields = config.value?.values ?? state.value.config
  return {name: String(fields['persona.name']), voice: String(fields['persona.voice']), prompt: String(fields['persona.prompt'])}
})
function loadDraft(draft: Persona) {
  if (!config.value) return
  for (const [key, value] of Object.entries(draft)) config.value.values['persona.' + key] = value
  showPresets.value = false
  notify(config.value.dirty ? '已放入草稿，试聊后可保存启用' : '当前已使用这份设定')
}

function updateRevision(revision: string) {
  if (config.value) config.value.revision = revision
}

async function exportPersona() {
  const result = await run('persona_export', {}, '', false)
  if (!result) return
  const blob = new Blob([JSON.stringify(result.persona, null, 2)], {type: 'application/json'})
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = 'A姐人格.json'
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

async function importPersona() {
  const field = input.value!
  const file = field.files?.[0]
  field.value = ''
  if (!file) return
  let persona: Values
  try {
    persona = JSON.parse(await file.text())
  } catch {
    notify('无法读取人格文件，请选择有效的 JSON 文件。', true)
    return
  }
  if (!persona || typeof persona !== 'object' || Array.isArray(persona)) {
    notify('人格文件需要是 JSON 对象。', true)
    return
  }
  if (!await ask({title: '导入人格设置？', body: '导入到草稿，保存后才会启用。\n' + file.name, ok: '确认导入'})) return
  const result = await run('persona_import', {persona, preview: true}, '', false)
  if (result) loadDraft(result.persona)
}

</script>

<template>
  <div class="split persona-grid">
    <section class="panel padded stack">
      <div class="row between wrap">
        <h2>全局人格设定</h2>
        <div class="row">
          <button :disabled="config?.dirty || pending.has('persona_import')" @click="input?.click()"><Upload/>导入</button>
          <button :disabled="config?.dirty || pending.has('persona_export')" @click="exportPersona"><Download/>导出</button>
          <input ref="input" type="file" hidden accept="application/json,.json" @change="importPersona">
        </div>
      </div>
      <div class="row wrap">
        <button class="grow" :disabled="config?.conflict || pending.has('save')" @click="showPresets = true">
          <BookMarked/>本机预设
        </button>
        <button class="grow" :disabled="config?.dirty || pending.has('persona_import')" @click="showRooms = true">
          <History/>各群人格与历史版本
        </button>
      </div>
      <AvatarEditor/>
      <ConfigForm ref="config" group="人格"/>
    </section>
    <TrialChat class="pin" :persona="persona" :draft="config?.dirty"/>
  </div>
  <PresetSheet v-if="showPresets && config" :persona="persona" :dirty="config.dirty" :revision="config.revision"
    @close="showPresets = false" @load="loadDraft" @updated="updateRevision"/>
  <RoomPersonaSheet v-if="showRooms" @close="showRooms = false"/>
</template>
