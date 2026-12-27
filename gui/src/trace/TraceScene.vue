<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChartGantt, Eye, EyeOff, Route } from '@lucide/vue'
import { useConsole, useResult } from '../console'
import type { TraceNode, TraceRef, TraceScene } from '../api'
import Empty from '../common/Empty.vue'

const props = defineProps<{target: TraceRef; scene: TraceScene; nodes: TraceNode[]; selected?: TraceNode}>()
const emit = defineEmits<{jump: [id: string, tab: 'flow' | 'timing']}>()
const {post, go} = useConsole()
const {result, error, busy, load} = useResult<TraceScene>()
const current = computed(() => result.value || props.scene)
const visible = computed(() => current.value.state === 'visible')
const selectedOnly = ref(false)
const matches = computed(() => current.value.items.filter(item => props.selected?.events.includes(item.event)))
const items = computed(() => selectedOnly.value ? matches.value : current.value.items)
const eventNodes = computed(() => {
  const map = new Map<string, TraceNode[]>()
  for (const node of props.nodes) for (const event of node.events) {
    if (!map.has(event)) map.set(event, [])
    map.get(event)!.push(node)
  }
  return map
})
watch([result, () => props.selected], () => { selectedOnly.value = !!matches.value.length })
function reveal() {
  void load(async () => (await post('trace_detail', {...props.target, reveal: true})).scene)
}
</script>

<template>
  <section class="scene stack">
    <div class="row wrap between">
      <h3>对话现场</h3>
      <button v-if="visible || busy" class="link" @click="load()"><EyeOff/>隐藏原文</button>
    </div>
    <p v-if="current.partial" class="callout">这条回复只保留了部分现场，缺少的内容无法还原。</p>
    <p v-if="error" class="callout error" role="alert">{{ error }}</p>
    <p v-if="busy" role="status">正在读取本机现场…</p>
    <Empty v-else-if="current.state === 'off'" title="没有开启现场记录"
      hint="在系统设置的日志中开启“保存对话现场”，只记录之后的回复。">
      <button @click="go('settings', '日志')">查看日志设置</button>
    </Empty>
    <Empty v-else-if="current.state === 'missing'" title="这条回复没有可用的现场"
      hint="可以在流程图和耗时瀑布中查看已记录的步骤。"/>
    <Empty v-else-if="!visible" title="原文默认隐藏"
      hint="现场可能包含聊天、提示词和模型答复。请确认屏幕只对你可见，离开现场后会自动隐藏。">
      <button class="primary" @click="reveal"><Eye/>查看本机原文</button>
    </Empty>
    <template v-else>
      <div class="row wrap">
        <div class="tabs" aria-label="现场范围">
          <button v-if="selected" :aria-pressed="selectedOnly" @click="selectedOnly = true">本节点 {{ matches.length }}</button>
          <button :aria-pressed="!selectedOnly" @click="selectedOnly = false">全部现场 {{ current.items.length }}</button>
        </div>
      </div>
      <Empty v-if="!items.length" title="此处没有记录原文"/>
      <div v-else class="divided">
        <article v-for="(item, i) in items" :key="i" class="item stack compact">
          <h3>{{ item.title }}</h3>
          <div v-for="(section, j) in item.sections" :key="j" class="passage">
            <small>{{ section.label }}</small>
            <div class="preserve" tabindex="0">{{ section.value }}</div>
          </div>
          <div v-for="node in eventNodes.get(item.event)" :key="node.id" class="row wrap">
            <small class="push-left">{{ node.title }}</small>
            <button class="link" @click="emit('jump', node.id, 'flow')"><Route/>定位流程</button>
            <button class="link" @click="emit('jump', node.id, 'timing')"><ChartGantt/>定位耗时</button>
          </div>
        </article>
      </div>
    </template>
  </section>
</template>

<style scoped>
.scene { padding: var(--pad); }
.passage .preserve {
  font-size: 14px;
  line-height: 1.8;
  overflow-wrap: anywhere;
  max-height: 44dvh;
  overflow: auto;
  padding: 10px 13px;
  background: var(--canvas);
  border-left: 2px solid var(--signal);
  margin-top: 5px;
}
article { min-width: 0; }
</style>
