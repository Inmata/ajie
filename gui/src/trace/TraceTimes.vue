<script setup lang="ts">
import { computed } from 'vue'
import { PencilLine } from '@lucide/vue'
import type { TraceFlow, WechatObservation } from '../api'
import { elapsed, fromSent, precisionLabels, timestamp, zone } from './display'

const props = defineProps<{flow: TraceFlow; observation: WechatObservation | null; disabled: boolean; compact: boolean; day: string}>()
const emit = defineEmits<{edit: []; locate: [id: string]}>()
const points = [
  ['sent', '发出', 'start', '接收'],
  ['progress', '收到提醒', 'progress', '提醒确认'],
  ['first', '实收首答', 'first', '首答确认'],
  ['complete', '收齐正文', 'complete', '全部确认'],
] as const
const backend = computed(() => points.map(([, , kind, label]) => ({
  kind, label, marker: props.flow.markers.find(m => m.kind === kind),
})))
const start = computed(() => backend.value[0]?.marker?.at)
function clock(at: string, precision?: WechatObservation['precision']) {
  const value = timestamp(at, precision)
  return at.startsWith(props.day) ? value.slice(11) : value
}
</script>

<template>
  <section v-if="compact" class="row wrap compact-clock">
    <span>微信首答 <strong>{{ observation ? fromSent(observation, observation.first) : '未登记' }}</strong></span>
    <span>后台首答 <strong>{{ elapsed(flow.first_ms) }}</strong></span>
    <button class="link" :disabled="disabled" @click="emit('edit')">
      <PencilLine/>{{ observation ? '修改记录' : '登记微信时间' }}
    </button>
  </section>
  <section v-else class="clocks panel">
    <div class="clock-row">
      <div class="clock-caption">
        <h3>微信首答</h3>
        <strong v-if="observation">{{ fromSent(observation, observation.first) }}</strong>
        <small v-else>未登记</small>
        <small v-if="observation" class="accuracy">精确到{{ precisionLabels[observation.precision] }} · UTC{{ zone(observation.sent) }}</small>
      </div>
      <template v-if="observation">
        <div v-for="[key, title] in points" :key="key" class="point">
          <small>{{ title }}</small>
          <button v-if="observation[key]" class="moment" :aria-label="'定位微信' + title" @click="emit('locate', 'wx-' + key)">
            <time :datetime="observation[key]" :title="observation[key]">{{ clock(observation[key], observation.precision) }}</time>
          </button>
          <span v-else>{{ observation.no_answer && (key === 'first' || key === 'complete') ? '未收到' : '—' }}</span>
          <small v-if="key !== 'sent' && key !== 'first' && observation[key]" class="offset">
            发出后 {{ fromSent(observation, observation[key]) }}
          </small>
        </div>
      </template>
      <p v-else>按发起人微信发出至实收正文计时，提醒单列。</p>
      <button class="link" :disabled="disabled" @click="emit('edit')">
        <PencilLine/>{{ observation ? '修改记录' : '登记微信时间' }}
      </button>
    </div>
    <div class="clock-row backend">
      <div class="clock-caption">
        <h3>后台首答</h3>
        <strong>{{ elapsed(flow.first_ms) }}</strong>
      </div>
      <div v-for="{kind, label, marker} in backend" :key="kind" class="point">
        <small>{{ label }}</small>
        <button v-if="marker" class="moment" :aria-label="'定位后台' + label" @click="emit('locate', marker.node)">
          <time :datetime="marker.at" :title="marker.at">{{ clock(marker.at) }}</time>
        </button>
        <span v-else>—</span>
        <small v-if="kind === 'complete' && flow.complete_ms != null && flow.complete_ms !== flow.first_ms" class="offset">
          接收后 {{ elapsed(flow.complete_ms) }}
        </small>
        <small v-else-if="kind === 'progress' && marker" class="offset">接收后 {{ elapsed(marker.ms) }}</small>
      </div>
      <small class="boundary"><span v-if="start">UTC{{ zone(start) }}</span> 接收至发送确认</small>
    </div>
  </section>
</template>

<style scoped>
.clocks { container: clocks / inline-size; overflow: hidden; }
.compact-clock { font-size: 13px; color: var(--muted); border-block: 1px solid var(--hair); gap: 3px 16px; }
.compact-clock button { margin-left: auto; font-size: 13px; }
.compact-clock strong { margin-left: 5px; color: var(--ink); }
.clock-row {
  display: grid;
  grid-template-columns: 170px repeat(4, minmax(0, 1fr)) 110px;
  align-items: center;
  gap: 10px;
  padding: 6px 14px;
}
.clock-row + .clock-row { border-top: 1px solid var(--hair); }
.clock-caption, .point { display: flex; flex-wrap: wrap; align-items: baseline; gap: 1px 7px; min-width: 0; }
.clock-caption h3 { font-size: 14px; font-weight: 550; }
.clock-caption strong { font-size: 16px; color: var(--brand); font-weight: 610; }
.backend .clock-caption strong { color: var(--ink); }
.clock-caption small, .point small, .boundary { font-size: 12px; }
.point { font-size: 13px; }
.accuracy, .offset { flex-basis: 100%; }
.moment { padding: 0; min-height: 0; font: inherit; background: none; color: var(--ink); border: 0; text-align: left; box-shadow: none; }
.moment:hover, .moment:focus-visible { color: var(--brand); text-decoration: underline; text-underline-offset: 3px; }
.point time { overflow-wrap: anywhere; }
.clock-row p { grid-column: 2 / -2; font-size: 13px; }
.clock-row > button, .boundary { justify-self: end; text-align: right; }
.boundary span { display: block; }
@container clocks (max-width: 940px) {
  .clock-row { grid-template-columns: 125px repeat(4, minmax(0, 1fr)) 100px; padding: 6px 10px; gap: 6px; }
  .clock-row > button { font-size: 13px; }
  .point > small:first-child { flex-basis: 100%; }
}
@container clocks (max-width: 640px) {
  .clock-row { grid-template-columns: repeat(2, minmax(0, 1fr)); padding: 12px; }
  .clock-caption { grid-column: 1; }
  .clock-row > button, .boundary { grid-column: 2; }
  .clock-row > button, .boundary { grid-row: 1; }
  .clock-row p { grid-column: 1 / -1; }
}
</style>
