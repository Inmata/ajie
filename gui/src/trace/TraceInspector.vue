<script setup lang="ts">
import { computed } from 'vue'
import { ChartGantt, MessagesSquare, Route } from '@lucide/vue'
import type { TraceNode } from '../api'
import { elapsed, labels, timestamp, views, type TraceView } from './display'

const props = defineProps<{node: TraceNode; nodes: TraceNode[]; tab: TraceView}>()
const emit = defineEmits<{select: [id: string]; jump: [tab: TraceView]}>()
const icons = {flow: Route, timing: ChartGantt, scene: MessagesSquare}
const relations = computed(() => [
  {label: '依赖的步骤', nodes: props.nodes.filter(n => props.node.parents.includes(n.id))},
  {label: '后续步骤', nodes: props.nodes.filter(n => n.parents.includes(props.node.id))},
].filter(group => group.nodes.length))
</script>

<template>
  <aside class="inspector stack" aria-label="节点检查器">
    <div class="stack compact" aria-live="polite">
      <div class="row wrap between">
        <small>{{ node.lane }}</small>
        <span class="badge" :class="{failed: node.status === 'failed'}">{{ labels[node.status] }}</span>
      </div>
      <h3>{{ node.title }}</h3>
      <p v-if="node.detail" class="preserve">{{ node.detail }}</p>
    </div>
    <dl class="facts">
      <dt>记录时间</dt><dd>{{ timestamp(node.at) }}</dd>
      <template v-if="node.wechat">
        <dt>相对发出</dt><dd>{{ node.wechat }}</dd>
      </template>
      <template v-else>
        <dt>相对起点</dt><dd>{{ elapsed(node.start_ms) }}</dd>
        <dt>本步用时</dt><dd>{{ elapsed(node.duration_ms) }}</dd>
      </template>
    </dl>
    <dl v-if="node.facts.length" class="facts evidence">
      <template v-for="(fact, i) in node.facts" :key="i">
        <dt>{{ fact.label }}</dt><dd class="preserve">{{ fact.value }}</dd>
      </template>
    </dl>
    <div v-for="rel in relations" :key="rel.label" class="stack compact">
      <small>{{ rel.label }}</small>
      <button v-for="n in rel.nodes" :key="n.id" class="link related" @click="emit('select', n.id)">
        <span>{{ n.title }}</span>
        <small v-if="n.detail && n.detail !== n.title" class="ellipsis" :title="n.detail">{{ n.detail }}</small>
      </button>
    </div>
    <div class="row wrap cross-links">
      <template v-for="(label, key) in views" :key="key">
        <button v-if="tab !== key" class="link" @click="emit('jump', key)">
          <component :is="icons[key]"/>{{ label }}
        </button>
      </template>
    </div>
  </aside>
</template>

<style scoped>
.inspector { gap: 15px; }
.inspector .facts { grid-template-columns: minmax(58px, 30%) minmax(0, 1fr); gap: 7px 10px; }
.inspector p { font-size: 13px; }
.inspector .link { min-height: 24px; text-align: left; justify-content: start; overflow-wrap: anywhere; font-size: 13px; }
.related { flex-wrap: wrap; gap: 1px 8px; }
.evidence, .cross-links { padding-top: 13px; border-top: 1px solid var(--hair); }
</style>
