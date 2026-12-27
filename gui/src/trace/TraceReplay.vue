<script setup lang="ts">
import { computed } from 'vue'
import { useConsole, useResult } from '../console'
import type { TraceRef, TraceReplay } from '../api'
import Sheet from '../common/Sheet.vue'

const props = defineProps<{target: TraceRef}>()
const emit = defineEmits<{close: []}>()
const {post} = useConsole()
const {result, error, busy, load} = useResult<TraceReplay>()
function difference(step: TraceReplay['steps'][number]) {
  if (step.before === null) return step.after === null ? '缺少两侧记录' : '仅回放结果'
  if (step.after === null) return '仅冻结记录'
  return step.before !== step.after ? '有差异' : ''
}
const changes = computed(() => result.value?.steps.filter(s => difference(s) === '有差异').length || 0)
function replay() {
  void load(() => post('trace_replay', props.target))
}
replay()
</script>

<template>
  <Sheet wide title="隔离回放对比" @close="emit('close')">
    <p>按冻结时的材料在本机回放，不连接微信、外部模型或工具，不加载用户插件。关闭后隐藏对照原文。</p>
    <p v-if="error" class="callout error" role="alert">{{ error }}</p>
    <p v-if="busy" role="status">正在隔离回放…</p>
    <template v-else-if="result">
      <div class="comparison headings">
        <strong>冻结时 {{ result.baseline }}</strong>
        <strong>当前 {{ result.candidate }}</strong>
      </div>
      <div v-if="result.limits.length" class="callout stack compact">
        <span v-for="(limit, i) in result.limits" :key="i">{{ limit }}</span>
      </div>
      <h3>{{ result.steps.length }} 项对照，{{ changes }} 项有差异</h3>
      <div class="divided">
        <article v-for="(step, i) in result.steps" :key="i" class="item stack compact">
          <div class="row wrap">
            <strong>{{ step.title }}</strong>
            <span v-if="difference(step)" class="badge" :class="{active: difference(step) === '有差异'}">{{ difference(step) }}</span>
          </div>
          <div class="comparison">
            <div><small>冻结时</small><div class="preserve">{{ step.before ?? '未记录' }}</div></div>
            <div><small>当前</small><div class="preserve">{{ step.after ?? '未记录' }}</div></div>
          </div>
        </article>
      </div>
    </template>
    <template #actions>
      <button v-if="error" @click="replay">重试回放</button>
      <button @click="emit('close')">关闭对比</button>
    </template>
  </Sheet>
</template>

<style scoped>
.comparison { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; font-size: 14px; }
.headings { background: var(--wash); padding: 12px; border-radius: 8px; }
.comparison .preserve { overflow-wrap: anywhere; }
@media (max-width: 440px) {
  .comparison { grid-template-columns: minmax(0, 1fr); }
}
</style>
