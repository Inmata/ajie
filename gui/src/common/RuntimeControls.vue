<script setup lang="ts">
import { computed } from 'vue'
import { Play, Power, RefreshCcw, RotateCw } from '@lucide/vue'
import { useConsole } from '../console'
import { scheduled } from '../format'

defineProps<{compact?: boolean; stopOnly?: boolean}>()
const { state, ask, run, pending, offline, go } = useConsole()
const controls = ['start', 'stop', 'restart', 'reconnect'] as const
const busy = computed(() => controls.some(action => pending.has(action)) || pending.has('notices'))
const needsModel = computed(() => state.value.plugins.some(p => p.name === 'mention_chat' && p.enabled) &&
  ['llm.base_url', 'llm.api_key', 'llm.model'].some(k => !state.value.config[k]))

async function startupMessages() {
  const bot = state.value
  if (bot.mode !== 'wechat') return ''
  const configured = bot.config['maintenance.announcements'] as unknown[] | undefined
  const greeting = bot.config['maintenance.startup_greeting'] as {room: string; text: string} | null
  const name = (id: string) => bot.groups.find(g => g.id === id)?.name || id
  if (configured?.length) {
    const records = await run('notices', {}, '', false)
    if (!records) return
    const due = records.items.filter(scheduled)
    const uncertain = records.items.filter(n => n.queued && ['sending', 'unknown'].includes(n.status))
    if (due.length || uncertain.length) {
      const lines = due.map(n => '「' + name(n.room) + '」\n' + n.text.trim())
      if (due.length) lines.unshift('连接微信后将尝试发送 ' + due.length + ' 条群公告。')
      if (uncertain.length) lines.push(uncertain.length + ' 条公告结果待核实，将跳过这些公告。')
      if (greeting?.room) lines.push('本次暂停启动问候。')
      return lines.join('\n\n')
    }
  }
  return greeting?.room ? '连接微信后将向「' + name(greeting.room) + '」发送启动问候。\n\n' + greeting.text : ''
}

async function start() {
  const body = await startupMessages()
  if (body === undefined || (body && !await ask({title:'启动并连接微信？', body, ok:'确认启动'}))) return
  await run('start', {}, '已请求启动')
}

async function change(action: 'stop' | 'restart') {
  const title = action === 'stop' ? '停止运行' : '重启服务'
  const messages = action === 'restart' ? await startupMessages() : ''
  if (messages === undefined) return
  const body = ['这会中断正在处理的任务，期间将暂停回复。', messages].filter(Boolean).join('\n\n')
  if (await ask({title: title + '？', body, ok: title})) {
    await run(action, {}, action === 'stop' ? '服务已停止' : '服务已重启')
  }
}
</script>

<template>
  <div v-if="state.running || state.cleanup_pending || !stopOnly" class="row wrap">
    <button v-if="state.cleanup_pending" type="button" class="primary" :disabled="busy || !!offline"
      @click="run('stop', {}, '服务已停止')"><Power/>重试停止</button>
    <template v-else-if="state.running">
      <button v-if="!compact && !stopOnly && state.mode === 'wechat'" :disabled="busy || !!offline" @click="run('reconnect', {}, '已请求重新连接')">
        <RefreshCcw :class="{spin: pending.has('reconnect')}"/>重连微信
      </button>
      <button v-if="!stopOnly" :class="{primary: compact}" :disabled="busy || !!offline" @click="change('restart')">
        <RotateCw :class="{spin: pending.has('restart')}"/>重启
      </button>
      <button v-if="!compact" type="button" :disabled="busy || !!offline" @click="change('stop')"><Power/>停止</button>
    </template>
    <button v-else-if="!state.configured" class="primary" @click="go('setup')">开始设置</button>
    <button v-else-if="!state.account" class="primary" @click="go('settings', '微信')">设置微信账号</button>
    <button v-else-if="!state.groups.some(g => g.enabled)" class="primary" @click="go('rooms')">选择要启用的群</button>
    <button v-else-if="needsModel" class="primary" @click="go('models')">配置对话模型</button>
    <button v-else class="primary" :disabled="busy || !!offline" @click="start">
      <Play/>{{ pending.has('start') ? '正在启动' : state.mode === 'wechat' ? '启动微信服务' : '启动离线服务' }}
    </button>
  </div>
</template>
