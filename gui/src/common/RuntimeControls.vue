<script setup lang="ts">
import { computed } from 'vue'
import { Play, Power, RefreshCcw, RotateCw } from '@lucide/vue'
import { useConsole } from '../console'

defineProps<{compact?: boolean; stopOnly?: boolean}>()
const { state, ask, run, pending, offline, go } = useConsole()
const controls = ['start', 'stop', 'restart', 'reconnect'] as const
const busy = computed(() => controls.some(action => pending.has(action)))

async function change(action: 'stop' | 'restart') {
  const title = action === 'stop' ? '停止运行' : '重启服务'
  if (await ask({title: title + '？', body: '这会中断正在处理的任务，期间将暂停回复。', ok: title})) {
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
    <button v-else class="primary" :disabled="busy || !!offline" @click="run('start', {}, '已请求启动')">
      <Play/>{{ pending.has('start') ? '正在启动' : state.mode === 'wechat' ? '启动微信服务' : '启动离线服务' }}
    </button>
  </div>
</template>
