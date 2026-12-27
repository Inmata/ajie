<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { LoaderCircle, Send, Trash2 } from '@lucide/vue'
import type { Persona } from '../api'
import { useConsole } from '../console'
import { duration } from '../format'
import Portrait from './Portrait.vue'

const props = defineProps<{persona: Persona; draft?: boolean}>()
const {state, trial, run, pending, offline, ask, notify} = useConsole()
const history = ref<HTMLElement>()
const identity = computed(() => JSON.stringify([state.value.chat_scope, props.persona]))
const newConversation = computed(() => !!trial.history.length && trial.identity !== identity.value)

async function send() {
  const draft = trial.input
  const content = draft.trim()
  if (!content || pending.has('chat') || offline.value) return
  trial.input = ''
  trial.sending = content
  const current = identity.value
  const history = newConversation.value ? [] : trial.history.slice(-30)
  const result = await run('chat', {text: content, scope: state.value.chat_scope, history, persona: props.draft ? props.persona : undefined})
  trial.sending = ''
  if (result?.reply?.trim()) {
    if (trial.identity !== current) trial.history = []
    trial.identity = current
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
  <section class="panel chat-panel">
    <header class="row between">
      <div>
        <h2>本机试聊</h2>
        <small>{{ draft ? '正在试用草稿，群里仍用原设定。' : '使用全局人格，不带群补充和关系。' }}内容仅发给所选模型。</small>
      </div>
      <button class="icon" aria-label="清空试聊" :disabled="pending.has('chat') || !trial.history.length"
        @click="clearHistory"><Trash2/></button>
    </header>
    <div ref="history" class="chat-history stack" role="log" aria-label="试聊记录">
      <div v-if="!trial.history.length && !trial.sending" class="empty">
        <Portrait/>
        <strong>{{ persona.name || 'A 姐' }}</strong>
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
        <small>{{ newConversation ? '试聊设置已变，下条消息将开始新对话' : 'Ctrl + Enter 发送' }}</small>
        <button type="submit" class="primary" :disabled="pending.has('chat') || !trial.input.trim() || !!offline">
          <Send/>发送
        </button>
      </div>
    </form>
  </section>
</template>
