<script setup lang="ts">
import { computed } from 'vue'
import { ChevronRight } from '@lucide/vue'
import type { TraceDetail } from '../api'
import { timestamp } from './display'

const props = defineProps<{detail: TraceDetail; disabled: boolean; showScene: boolean}>()
const emit = defineEmits<{locate: [node: string]; open: [id: string]; scene: [node: string]}>()
const speech = computed(() => props.detail.flow.speech)
const summaries = computed(() => [props.detail.flow.diagnosis, speech.value].filter(v => v != null))
</script>

<template>
  <section v-for="item in summaries" :key="item === speech ? 'voice' : 'search'" class="readout"
    :aria-label="item === speech ? '语音处理结果' : '本轮处理结果'">
    <header>
      <strong>{{ item.title }}</strong>
      <span>{{ item.end }}</span>
    </header>
    <div class="steps">
      <button v-for="step in item.steps" :key="step.label" type="button"
        :disabled="!step.node" :title="step.node ? '查看对应的流程记录' : undefined"
        @click="step.node && emit('locate', step.node)">
        <span>{{ step.label }}<ChevronRight v-if="step.node"/></span>
        <b>{{ step.text }}</b>
      </button>
    </div>
    <div v-if="speech && item === speech" class="segments">
      <details v-if="speech.segments.length" :open="speech.segments.length <= 4">
        <summary>合成片段 · {{ speech.segments.length }} 段</summary>
        <div class="segment-list">
          <div v-for="part in speech.segments" :key="part.node" class="segment">
            <button @click="emit('locate', part.node)" title="查看本段的合成记录">
              <span v-if="speech.segments.at(-1)?.part !== 1">语音 {{ part.part }} · </span>
              {{ part.label }} · {{ part.language }} · {{ part.elapsed }}
              <b v-if="part.retries">重试 {{ part.retries }} 次</b><ChevronRight/>
            </button>
            <button v-if="showScene && part.captured" class="link" @click="emit('scene', part.node)">查看读法</button>
          </div>
        </div>
      </details>
      <small v-if="!showScene || !speech.segments.some(s => s.captured)">未保存分段读法，无法还原当时的发音。</small>
      <small v-else>读法是合成器收到的文字。实际发音以收到的语音为准。</small>
    </div>
    <nav v-if="item !== speech && detail.related?.length" aria-label="关联消息">
      <span>关联消息</span>
      <button v-for="link in detail.related" :key="link.id"
        :aria-current="link.id === detail.task.id ? 'step' : undefined"
        :disabled="disabled || link.id === detail.task.id" :title="timestamp(link.time, 'second')"
        @click="emit('open', link.id)">
        <time :datetime="link.time">{{ timestamp(link.time, 'second').slice(11) }}</time>{{ link.title }}
      </button>
    </nav>
  </section>
</template>

<style scoped>
.readout { border: 1px solid var(--hair); border-radius: var(--radius); background: var(--paper); }
header, nav, header span, .steps span { display: flex; align-items: center; }
header { padding: 12px 16px 3px; justify-content: space-between; gap: 12px; }
header strong { font-size: 16px; line-height: 1.45; }
header span, nav > span, .steps span { font-size: 12px; color: var(--muted); white-space: nowrap; }
.steps { display: grid; grid-template-columns: 1.2fr 1fr 1fr; padding: 3px 6px 6px; }
button { background: transparent; border-color: transparent; box-shadow: none; color: inherit; }
.steps button { display: grid; justify-content: start; align-content: start; text-align: left; gap: 2px; padding: 6px 9px; white-space: normal; }
.steps span { gap: 2px; }
.steps svg { width: 13px; height: 13px; }
.steps b { font-size: 14px; font-weight: 500; line-height: 1.45; }
nav { flex-direction: row; justify-content: flex-start; border-top: 1px solid var(--hair); gap: 4px; flex-wrap: wrap; padding: 6px 10px; }
nav > span { margin: 0 8px 0 6px; }
nav button { font-size: 13px; padding: 4px 8px; min-height: 28px; gap: 6px; }
time { font-variant-numeric: tabular-nums; }
.segments { padding: 6px 16px 9px; border-top: 1px solid var(--hair); }
.segments small, summary { color: var(--muted); font-size: 12px; }
summary { cursor: pointer; padding-block: 4px; }
.segment-list, .segment { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; }
.segment-list { column-gap: 20px; }
.segment button { font-size: 13px; padding: 3px 5px; min-height: 28px; gap: 5px; white-space: normal; }
.segment b, .segment .link { color: var(--brand); }
.segment svg { width: 13px; height: 13px; }
button:not(:disabled):hover, nav [aria-current] { background: var(--wash); color: var(--brand); }
nav [aria-current], .steps button:disabled { opacity: 1; cursor: default; }
@container detail (max-width: 638px) {
  header { padding-inline: 12px; }
  .steps { grid-template-columns: 1fr; }
  .steps button { grid-template-columns: 68px 1fr; align-items: center; padding: 4px 5px; min-height: 30px; }
  nav { padding-inline: 6px; }
  nav > span { flex-basis: 100%; }
  nav button { flex-direction: column; align-items: start; gap: 0; font-size: 12px; }
  .segments { padding-inline: 12px; }
}
</style>
