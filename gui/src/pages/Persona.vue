<script setup lang="ts">
import { Download, History, LoaderCircle, Send, Trash2, Upload } from '@lucide/vue'
import { nextTick, ref, watch } from 'vue'
import type { Values } from '../api'
import { useConsole } from '../console'
import { duration } from '../format'
import AvatarEditor from '../common/AvatarEditor.vue'
import ConfigForm from '../common/ConfigForm.vue'
import Portrait from '../common/Portrait.vue'
import RoomPersonaSheet from '../common/RoomPersonaSheet.vue'

const { state, run, pending, ask, trial, notify, offline } = useConsole()
const config = ref<InstanceType<typeof ConfigForm>>()
const input = ref<HTMLInputElement>()
const history = ref<HTMLElement>()
const showRooms = ref(false)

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
  const revision = state.value.revision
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
  if (!await ask({title: '导入人格设置？', body: '将用文件中的设定更新当前人格。\n' + file.name, ok: '确认导入'})) return
  await run('persona_import', {persona, revision}, '已导入人格设置')
}

async function send() {
  const draft = trial.input
  const content = draft.trim()
  if (!content || pending.has('chat') || config.value?.dirty || offline.value) return
  trial.input = ''
  trial.sending = content
  const result = await run('chat', {text: content, history: trial.history.slice(-30)})
  trial.sending = ''
  if (result?.reply?.trim()) {
    trial.last = {model: result.model, latency_ms: result.latency_ms}
    trial.history.push({role: 'user', content}, {role: 'assistant', content: result.reply})
  } else {
    trial.input = draft
    if (result) notify('模型没有返回正文，请重新发送。', true)
  }
}

async function clearHistory() {
  if (await ask({title: '清空试聊？', body: '本次试聊的上下文将被清空。', ok: '清空试聊', danger: true})) {
    trial.history = []
    trial.last = null
  }
}
watch(() => [trial.history.length, trial.sending], async () => {
  await nextTick()
  if (history.value) history.value.scrollTop = history.value.scrollHeight
}, {immediate: true})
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
      <button :disabled="config?.dirty || pending.has('persona_import')" @click="showRooms = true">
        <History/>各群人格与历史版本
      </button>
      <AvatarEditor/>
      <ConfigForm ref="config" group="人格"/>
    </section>
    <section class="panel chat-panel pin">
      <header class="row between">
        <div>
          <h2>本机试聊</h2>
          <small>使用已保存的全局人格，不带群补充和关系。不会发到微信群。</small>
        </div>
        <button class="icon" aria-label="清空试聊" :disabled="pending.has('chat') || !trial.history.length"
          @click="clearHistory"><Trash2/></button>
      </header>
      <div ref="history" class="chat-history stack" role="log" aria-label="试聊记录">
        <div v-if="!trial.history.length && !trial.sending" class="empty">
          <Portrait/>
          <strong>{{ state.config['persona.name'] || 'A 姐' }}</strong>
          <p>发一句话，听听她会怎么回。</p>
        </div>
        <div v-for="(line, index) in trial.history" :key="index" :class="['chat-line', line.role]">
          <Portrait v-if="line.role === 'assistant'"/>
          <p class="preserve">{{ line.content }}</p>
        </div>
        <div v-if="trial.sending" class="chat-line user"><p class="preserve">{{ trial.sending }}</p></div>
        <div v-if="trial.sending" class="row muted"><LoaderCircle class="spin"/>等待回复…</div>
      </div>
      <form class="composer stack compact" @submit.prevent="send">
        <small v-if="trial.last">{{ trial.last.model }} · {{ duration(trial.last.latency_ms) }}</small>
        <textarea v-model="trial.input" aria-label="试聊内容" maxlength="12000" rows="3" :disabled="pending.has('chat')"
          placeholder="输入想和她说的话" @keydown.ctrl.enter.prevent="send" @keydown.meta.enter.prevent="send"/>
        <div class="row between">
          <small>{{ config?.dirty ? '先保存人格设置再试聊' : 'Ctrl + Enter 发送' }}</small>
          <button type="submit" class="primary" :disabled="pending.has('chat') || !trial.input.trim() || config?.dirty || !!offline">
            <Send/>发送
          </button>
        </div>
      </form>
    </section>
  </div>
  <RoomPersonaSheet v-if="showRooms" @close="showRooms = false"/>
</template>
