<script setup lang="ts">
import { computed, nextTick, onMounted, ref, useId, watch } from 'vue'
import { ArrowRight } from '@lucide/vue'
import type { TraceFlow, TraceNode } from '../api'
import { elapsed, labels, links, rowHeight, timeline, timestamp } from './display'

const props = defineProps<{flow: TraceFlow; timing: boolean}>()
const selected = defineModel<string>({required: true})
const graph = computed(() => links(props.flow.nodes))
const time = computed(() => timeline(props.flow))
const guide = useId()
const list = ref<HTMLElement>()
const gapTime = computed(() => props.flow.gaps.reduce((total, g) => total + g.duration_ms, 0))
const connected = computed(() => {
  const related = new Set<string>()
  for (const edge of graph.value.paths) {
    if (edge.parent === selected.value) related.add(edge.child)
    if (edge.child === selected.value) related.add(edge.parent)
  }
  return related
})

function measurement(node: TraceNode) {
  if (node.wechat) return node.wechat
  if (node.duration_ms == null && node.start_ms != null) return '+' + elapsed(node.start_ms)
  return elapsed(node.duration_ms)
}

function scroll(focus = false) {
  const active = list.value?.querySelector<HTMLButtonElement>('.node[aria-pressed=true]')
  if (!active || !list.value) return
  if (focus) active.focus({preventScroll: true})
  const container = list.value.getBoundingClientRect()
  const row = active.getBoundingClientRect()
  if (row.top < container.top || row.bottom > container.bottom)
    list.value.scrollTop += row.top - container.top - (container.height - row.height) / 2
}
function keydown(event: KeyboardEvent, index: number) {
  const nodes = props.flow.nodes
  const next = {ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: nodes.length - 1}
  const to = next[event.key as keyof typeof next]
  if (to == null) return
  event.preventDefault()
  if (nodes[to]) {
    selected.value = nodes[to].id
    void nextTick(() => scroll(true))
  }
}
onMounted(() => scroll())
watch([selected, () => props.timing], () => scroll(), {flush: 'post'})
</script>

<template>
  <section class="diagram" :style="{'--step': rowHeight + 'px', '--rail-width': graph.width + 'px'}">
    <template v-if="!timing">
      <div class="caption row wrap between">
        <strong>{{ flow.nodes.length }} 个节点</strong>
        <small v-if="graph.paths.length">箭头表示已记录的依赖，+ 表示发生时点</small>
        <small v-else>没有记录节点间的依赖</small>
      </div>
      <div ref="list" class="scroll-area" role="group" aria-label="回复流程图">
        <svg class="routes" aria-hidden="true" :width="graph.width" :height="flow.nodes.length * rowHeight">
          <defs>
            <marker :id="guide" markerWidth="5" markerHeight="6" refX="4" refY="3" orient="auto">
              <path d="M0 0 L5 3 L0 6 Z" fill="context-stroke"/>
            </marker>
          </defs>
          <path v-for="link in graph.paths" :key="link.parent + '/' + link.child" class="route"
            :d="link.path" :class="{highlight: link.parent === selected || link.child === selected}"
            :marker-end="'url(#' + guide + ')'"/>
        </svg>
        <button v-for="(node, i) in flow.nodes" :key="node.id" class="node flow-node"
          :class="{related: connected.has(node.id)}" :aria-pressed="node.id === selected"
          :tabindex="node.id === selected ? 0 : -1" @keydown="keydown($event, i)" @click="selected = node.id">
          <span class="pinpoint" :class="node.status"/>
          <span class="node-text">
            <strong class="ellipsis">{{ node.title }}</strong>
            <small class="ellipsis">{{ node.lane }}{{ node.detail ? ' · ' + node.detail : '' }}</small>
          </span>
          <span class="node-value">
            <span :class="['outcome', node.status]">{{ labels[node.status] }}</span>
            <small>{{ measurement(node) }}</small>
          </span>
        </button>
      </div>
    </template>
    <template v-else>
      <div class="caption row wrap between">
        <strong>后台接收起算</strong>
        <span v-if="gapTime" class="gap-note"><i class="gap"/>未定位 {{ elapsed(gapTime) }}</span>
        <small>记录跨度 {{ elapsed(flow.elapsed_ms) }}</small>
      </div>
      <div class="waterline scale" aria-hidden="true">
        <small>步骤</small>
        <div class="scale-marks">
          <span>0</span><span v-if="time.span">{{ elapsed(time.span) }}</span>
        </div>
        <small>用时 / 时点</small>
      </div>
      <div ref="list" class="scroll-area" role="group" aria-label="后台耗时瀑布">
        <button v-for="({node, style}, i) in time.bars" :key="node.id" class="node waterline"
          :aria-pressed="node.id === selected" :tabindex="node.id === selected ? 0 : -1"
          @keydown="keydown($event, i)" @click="selected = node.id">
          <span class="node-text" :title="node.title">
            <strong class="ellipsis">{{ node.title }}</strong>
            <small class="ellipsis">{{ node.lane }} · {{ labels[node.status] }}</small>
          </span>
          <span v-if="node.wechat" class="wechat-time ellipsis" :title="timestamp(node.at)">{{ timestamp(node.at).slice(11) || '未收到' }}</span>
          <span v-else class="track">
            <i v-for="(gap, g) in time.gaps" :key="g" class="gap" :style="gap"/>
            <i v-for="(mark, m) in time.markers" :key="m" class="milestone" :class="mark.kind" :style="{left: mark.left}"/>
            <i v-if="style" :style="style"
              :class="['interval', node.status, {instant: node.duration_ms === 0, point: node.duration_ms == null}]"/>
            <small v-else>起点未知</small>
          </span>
          <span class="node-value">{{ measurement(node) }}</span>
        </button>
      </div>
      <div class="foot stack compact">
        <small>后台按实际时间排列，重叠时段只计一次。空心点和 + 表示发生时点。<span v-if="flow.nodes[0]?.wechat">微信时间相对发出计时，单独列出。</span></small>
        <div v-if="flow.markers.length" class="row wrap markers">
          <button v-for="(mark, m) in flow.markers" :key="m" class="link" :title="timestamp(mark.at)"
            :disabled="!flow.nodes.some(node => node.id === mark.node)" @click="selected = mark.node">
            {{ mark.title }} {{ elapsed(mark.ms) }}<ArrowRight/>
          </button>
        </div>
        <details v-if="flow.gaps.length">
          <summary>未定位的 {{ flow.gaps.length }} 段时间</summary>
          <small v-for="(gap, i) in flow.gaps" :key="i" class="block">
            {{ elapsed(gap.start_ms) }} 至 {{ elapsed(gap.start_ms + gap.duration_ms) }}，共 {{ elapsed(gap.duration_ms) }}
          </small>
        </details>
      </div>
    </template>
  </section>
</template>

<style scoped>
.diagram { min-width: 0; container: diagram / inline-size; }
.caption { min-height: 36px; padding: 6px 15px; border-bottom: 1px solid var(--hair); font-size: 13px; }
.scroll-area { position: relative; overflow: auto; max-height: var(--list-height); }
.routes { position: absolute; top: 0; left: 0; pointer-events: none; z-index: 1; }
.route { fill: none; stroke: var(--signal); stroke-width: 1.4; }
.route.highlight { stroke: var(--brand); stroke-width: 2; }
.node {
  display: grid;
  align-items: center;
  width: 100%;
  padding: 0 16px 0 0;
  height: var(--step);
  text-align: left;
  gap: 10px;
  font-size: 14px;
  border: 0;
  border-radius: 0;
  background-color: transparent;
}
.node:focus-visible { outline-offset: -3px; }
.node[aria-pressed=true], .node[aria-pressed=true]:hover { background: var(--wash); color: var(--brand); }
.node[aria-pressed=true] { box-shadow: inset -3px 0 0 var(--brand); }
.node-text, .node-value { min-width: 0; display: grid; align-content: center; gap: 2px; }
.node-value { justify-items: end; text-align: right; font-size: 13px; }
.node-text strong { font-weight: 560; }
.flow-node { grid-template-columns: var(--rail-width) minmax(0, 1fr) minmax(56px, max-content); gap: 6px; }
.pinpoint {
  width: 11px; height: 11px;
  margin-right: 8.5px;
  justify-self: end;
  border: 2px solid var(--signal);
  background: var(--paper);
  border-radius: 50%;
}
.pinpoint.failed { border-color: var(--alert); }
.pinpoint.pending { border-color: var(--warn); }
.related .pinpoint { border-color: var(--brand); }
.node[aria-pressed=true] .pinpoint { background: var(--brand); border-color: var(--brand); box-shadow: 0 0 0 3px var(--paper); }
.outcome { color: var(--muted); }
.outcome.ok { color: var(--focus); }
.outcome.failed { color: var(--alert); }
.outcome.pending { color: var(--warn); }
.waterline {
  display: grid;
  grid-template-columns: minmax(86px, 28%) minmax(0, 1fr) 78px;
  padding-inline: 15px;
  gap: 10px;
  align-items: center;
  height: 47px;
}
.scale { height: 30px; }
.scale-marks { display: flex; justify-content: space-between; color: var(--muted); font-size: 12px; }
.scale > small:last-child { text-align: right; }
.track {
  position: relative;
  display: flex;
  align-items: center;
  height: 100%;
  border-right: 1px solid var(--hair);
  background: repeating-linear-gradient(to right, var(--hair) 0 1px, transparent 1px 25%);
}
.wechat-time { font-size: 12px; color: var(--brand); }
.track small { padding-inline: 5px; }
.track > i { position: absolute; pointer-events: none; }
.interval { height: 12px; border-radius: 2px; background: var(--signal); }
.node[aria-pressed=true] .interval { background: var(--brand); }
.interval.failed { background: var(--alert); }
.interval.pending { background: var(--warn); }
.interval.instant { box-shadow: 0 0 0 1px var(--focus); }
.interval.point { width: 8px; height: 8px; translate: -50% 0; border: 2px solid var(--muted); border-radius: 50%; background: var(--paper); }
.milestone { height: 100%; border-left: 1px dashed var(--border); }
.milestone.first { border-color: var(--brand); }
.gap {
  height: 100%;
  background: repeating-linear-gradient(135deg, color-mix(in srgb, var(--warn) 20%, transparent) 0 1px, transparent 1px 5px);
}
.gap-note { display: inline-flex; align-items: center; gap: 7px; color: var(--warn); font-size: 13px; }
.gap-note i { width: 18px; height: 14px; background-color: var(--warn-paper); }
.foot { border-top: 1px solid var(--hair); padding: 12px 16px; }
.markers { gap: 2px 16px; }
.markers button, details { font-size: 13px; }
summary { cursor: pointer; }
@container diagram (max-width: 430px) {
  .waterline { grid-template-columns: 27% minmax(0, 1fr) 60px; padding-inline: 8px; gap: 7px; }
  .node, .node-value { font-size: 13px; }
  .node small { font-size: 12px; }
  .flow-node { padding-right: 10px; }
  .caption { gap: 4px 10px; padding-inline: 10px; }
}
</style>
