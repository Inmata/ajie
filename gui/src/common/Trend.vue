<script setup lang="ts">
import { computed, ref } from 'vue'
import { useConsole } from '../console'
import { number, stamp } from '../format'

const { state } = useConsole()
const trend = computed(() => state.value.metrics.trend)
const max = computed(() => Math.max(1, ...trend.value.flatMap(point => [point.messages, point.replies])))
const selected = ref(-1)
const current = computed(() => trend.value[selected.value])
const hasMessages = computed(() => trend.value.some(point => point.messages || point.replies))
const chart = ref<HTMLElement>()
function move(index: number) {
  chart.value?.querySelectorAll('button')[index]?.focus()
}
const label = (index: number) => stamp(trend.value[index]?.time, true)
  + ' 收到 ' + number(trend.value[index]!.messages) + '，回复 ' + number(trend.value[index]!.replies)
</script>

<template>
  <div class="trend">
    <div class="row between wrap">
      <h3>最近 24 小时</h3>
      <div class="row legends"><small>收到</small><small>回复</small></div>
    </div>
    <template v-if="trend.length">
      <small class="readout" role="status">
        {{ current ? label(selected) : hasMessages ? '按小时统计，指向柱形或按左右键查看数量' : '这段时间没有消息' }}
      </small>
      <div ref="chart" class="bars" role="group" aria-label="每小时收发量，用左右方向键切换"
        @mouseleave="selected = -1" @focusout="selected = -1">
        <button v-for="(point, index) in trend" :key="point.time" type="button"
          :tabindex="index === 0 ? 0 : -1" @keydown.left.prevent="move(index - 1)" @keydown.right.prevent="move(index + 1)"
          :aria-label="label(index)" :class="{selected: selected === index}" @focus="selected = index"
          @click="selected = index" @mouseenter="selected = index">
          <span :style="{height: point.messages / max * 100 + '%'}"/>
          <span :style="{height: point.replies / max * 100 + '%'}"/>
        </button>
      </div>
      <div class="row between axis">
        <small v-for="point in trend.filter((_, i) => i === 0 || i === trend.length - 1 || i % 6 === 0)" :key="point.time">
          {{ stamp(point.time).slice(0, 5) }}
        </small>
      </div>
    </template>
    <p v-else class="muted">还没有小时统计。</p>
  </div>
</template>
