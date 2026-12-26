<script setup lang="ts">
import { computed, ref } from 'vue'
import { Trash2 } from '@lucide/vue'
import type { Persona } from '../api'
import { useConsole } from '../console'
import Sheet from './Sheet.vue'

const props = defineProps<{persona: Persona; dirty: boolean; revision: string}>()
const emit = defineEmits<{close: []; load: [Persona]; updated: [string]}>()
const {state, run, ask, pending, offline} = useConsole()
const label = ref('')
const blocked = computed(() => !!offline.value || pending.has('change_preset') || props.revision !== state.value.revision)
const presets = computed(() => Object.entries(state.value.presets))

async function save() {
  const name = label.value.trim()
  if (!name || blocked.value) return
  const data = {revision: props.revision, label: name, persona: props.persona}
  if (presets.value.some(([key]) => key === name) && !await ask({
    title: '覆盖同名预设？', body: '将用编辑器里的设定替换「' + name + '」。', ok: '覆盖预设',
  })) return
  const result = await run('change_preset', {...data, op: 'save'}, '预设已保存')
  if (result) {
    emit('updated', result.revision)
    label.value = ''
  }
}

async function remove(name: string) {
  const revision = props.revision
  if (await ask({title: '删除预设？', body: '将删除「' + name + '」，已启用的人格不受影响。', ok: '删除预设', danger: true})) {
    const result = await run('change_preset', {revision, label: name, op: 'delete'}, '预设已删除')
    if (result) emit('updated', result.revision)
  }
}

async function load(draft: Persona) {
  if (!props.dirty || await ask({title: '替换草稿？', body: '编辑器里未保存的设定将被替换。', ok: '替换草稿'})) {
    emit('load', draft)
  }
}
</script>

<template>
  <Sheet title="本机预设" @close="emit('close')">
    <form class="stack compact" @submit.prevent="save">
      <label for="preset-name">把{{ dirty ? '当前草稿' : '当前人格' }}存为预设</label>
      <div class="row">
        <input id="preset-name" v-model="label" maxlength="64" placeholder="预设名称">
        <button type="submit" class="primary" :disabled="blocked || !label.trim()">存为预设</button>
      </div>
      <small>只保存名字、设定和默认音色。载入后可以先试聊，在编辑器保存后才会启用。</small>
    </form>
    <p v-if="!presets.length" class="muted">还没有本机预设。</p>
    <div v-for="[key, draft] in presets" :key="key" class="row">
      <div class="stack compact grow">
        <strong>{{ key }}</strong>
        <small>{{ draft.name }} · {{ draft.voice }}</small>
      </div>
      <button :disabled="blocked" @click="load(draft)">放入草稿</button>
      <button class="icon" :aria-label="'删除预设 ' + key" :disabled="blocked" @click="remove(key)"><Trash2/></button>
    </div>
  </Sheet>
</template>
