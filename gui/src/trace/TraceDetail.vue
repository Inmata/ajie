<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  ArrowLeft, Bookmark, ChartGantt, Check, ChevronDown, ChevronUp, CircleAlert, ClipboardList, FileDown, ListChecks,
  MessagesSquare, Play, RefreshCw, Route, Star, Trash2,
} from '@lucide/vue'
import type { Task, TraceDetail, TraceMark, TraceRef, WechatObservation } from '../api'
import { useConsole, useResult } from '../console'
import { taskLabels, taskRoomName } from '../format'
import Empty from '../common/Empty.vue'
import Sheet from '../common/Sheet.vue'
import TraceDiagram from './TraceDiagram.vue'
import TraceInspector from './TraceInspector.vue'
import TraceScene from './TraceScene.vue'
import TraceReplay from './TraceReplay.vue'
import TraceReadout from './TraceReadout.vue'
import TraceTodo from './TraceTodo.vue'
import TraceTimes from './TraceTimes.vue'
import WechatEditor from './WechatEditor.vue'
import { elapsed, timestamp, views, withWechat, type TraceView } from './display'

const props = defineProps<{target: TraceRef}>()
const emit = defineEmits<{back: []; change: [task: Task, saved: boolean]; related: [target: TraceRef]}>()
const {state, hidden, post, ask, notify} = useConsole()
const {result, error, busy, load} = useResult<TraceDetail>()
const group = computed(() => taskRoomName(state.value.groups, props.target.room))
const saving = ref(false)
const working = computed(() => saving.value || busy.value)
const selected = ref('')
const tab = ref<TraceView>('flow')
const dialog = ref<'wechat' | 'replay' | 'todo' | 'inspect' | ''>('')
const record = computed(() => result.value?.record)
const graph = computed(() => result.value && withWechat(result.value.flow, result.value.record.observation))
const node = computed(() => graph.value?.nodes.find(n => n.id === selected.value))
const sceneAvailable = computed(() => result.value?.scene.state === 'hidden' || result.value?.scene.state === 'visible')
const replayable = computed(() => record.value?.frozen_at && sceneAvailable.value)
const back = ref<HTMLButtonElement>()
const path = ref('')
const crowded = () => window.innerHeight < 700 || window.innerWidth < 640
let small = crowded()
const compact = ref(small)
const metadata = ref(false)
const warnings = computed(() => result.value?.flow.warnings.filter(w => !/^有 \d+ 毫秒未定位$/.test(w)) || [])
const gapTime = computed(() => result.value?.flow.gaps.reduce((total, g) => total + g.duration_ms, 0) || 0)
const icons = {flow: Route, timing: ChartGantt, scene: MessagesSquare}
let active = true
function resize() {
  if (small === crowded()) return
  small = crowded()
  compact.value = small
}
onBeforeUnmount(() => {
  active = false
  window.removeEventListener('resize', resize)
})
onMounted(() => {
  back.value?.focus({preventScroll: true})
  window.addEventListener('resize', resize)
})
watch(hidden, value => {
  if (value && dialog.value !== 'wechat') dialog.value = ''
})
watch(result, data => {
  if (!data) return
  if (!node.value) selected.value = graph.value?.nodes[0]?.id || ''
  const {record} = data
  emit('change', data.task, !!(record.observation || record.frozen_at || record.label || record.todo))
})

function reload() {
  if (tab.value === 'scene') tab.value = 'flow'
  return load(() => post('trace_detail', props.target))
}
void reload()

function jump(id: string, view: TraceView) {
  dialog.value = ''
  selected.value = id
  tab.value = view
}
async function save(write: () => Promise<{message: string}>) {
  if (!active || working.value) return
  saving.value = true
  if (tab.value === 'scene') tab.value = 'flow'
  try {
    const response = await write()
    if (!active) return
    dialog.value = ''
    notify(response.message)
    await reload()
  } catch (e) {
    if (active) notify((e as Error).message, true)
  } finally {
    saving.value = false
  }
}
async function mark(op: TraceMark, note?: string) {
  if (op === 'forget') {
    if (!await ask({
      title: '清除这条回复的保存记录？',
      body: '冻结快照、评测标记、微信收件记录和待办将一起移除，无法恢复。后续查看会重新读取仍在保留期内的记录。',
      ok: '清除保存记录', danger: true,
    })) return
  }
  void save(() => post('trace_mark', {...props.target, op, note}))
}
function observe(observation: WechatObservation | null) {
  void save(() => post('trace_observe', {...props.target, observation}))
}
async function exportTrace() {
  saving.value = true
  path.value = ''
  try {
    const result = await post('trace_export', props.target)
    if (!active) return
    path.value = result.path
    notify(result.message)
  } catch (e) {
    if (active) notify((e as Error).message, true)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="detail stack" :class="{condensed: compact}">
    <div class="row wrap heading">
      <button ref="back" class="link" @click="emit('back')"><ArrowLeft/>返回回复目录</button>
      <template v-if="result">
        <h2 :title="group" class="ellipsis">{{ group }}</h2>
        <span :class="['mark', result.task.status]">{{ taskLabels[result.task.status] }}</span>
        <span v-if="!result.flow.diagnosis && !result.flow.speech" class="summary ellipsis" :title="result.flow.outcome">{{ result.flow.outcome }}</span>
        <button class="link meta-button" :aria-expanded="metadata" title="查看任务编号和记录信息" @click="metadata = !metadata">
          <time :datetime="result.task.time">{{ timestamp(result.task.time, 'second') }}</time>
          <span class="short-id">#{{ result.task.id.slice(-7) }}</span>
          <ChevronUp v-if="metadata"/><ChevronDown v-else/>
        </button>
      </template>
      <div class="row tools">
        <button class="icon" aria-label="刷新详情" title="刷新详情" :disabled="working" @click="reload"><RefreshCw :class="{spin: busy}"/></button>
        <button v-if="result" class="quiet" :disabled="working" title="导出这条回复的脱敏诊断信息，不含原文和待办备注" @click="exportTrace">
          <FileDown/>脱敏导出
        </button>
      </div>
    </div>
    <div v-if="error" class="callout error" role="alert">{{ error }}</div>
    <p v-else-if="busy && !result" role="status">正在读取回复…</p>
    <details v-if="path" class="exported">
      <summary>已导出脱敏诊断，查看保存路径</summary>
      <code tabindex="0">{{ path }}</code>
    </details>
    <template v-if="result && record">
      <div v-if="metadata" class="row wrap meta">
        <span>{{ result.task.stage }} · {{ result.flow.outcome }}</span>
        <span>任务 {{ target.id }}</span>
        <span>开始于 {{ result.task.time }}</span>
        <span v-if="record.frozen_at" class="frozen">已冻结于 {{ timestamp(record.frozen_at) }}{{ record.version ? ' · ' + record.version : '' }}</span>
      </div>
      <TraceReadout :detail="result" :disabled="working" :show-scene="sceneAvailable && !hidden" @scene="jump($event, 'scene')"
        @locate="jump($event, 'flow')" @open="emit('related', {room: target.room, id: $event})"/>
      <div class="actions row wrap" aria-label="本机保存与评测">
        <button title="加入本机优秀评测集，首次标注会自动冻结" :aria-pressed="record.label === 'good'" :disabled="working || record.label === 'good'" @click="mark('good')">
          <Star/>{{ record.label === 'good' ? '已标优秀' : '优秀' }}
        </button>
        <button title="加入本机问题评测集，首次标注会自动冻结" :aria-pressed="record.label === 'issue'" :disabled="working || record.label === 'issue'" @click="mark('issue')">
          <CircleAlert/>{{ record.label === 'issue' ? '已标问题' : '问题' }}
        </button>
        <button title="固定这条回复当前的步骤和可用现场" :disabled="working || !!record.frozen_at" :aria-pressed="!!record.frozen_at" @click="mark('freeze')">
          <Bookmark/>{{ record.frozen_at ? '已冻结' : '冻结' }}
        </button>
        <button v-if="record.todo !== 'done'" :disabled="working" @click="dialog = 'todo'">
          <ClipboardList/>{{ record.todo ? '查看 / 编辑备注' : '添加待办' }}
        </button>
        <button v-if="record.todo === 'open'" :disabled="working" @click="mark('done')"><Check/>完成待办</button>
        <button v-if="record.todo === 'done'" :disabled="working" @click="mark('todo')"><ListChecks/>重开待办</button>
        <button :disabled="working || !replayable" @click="dialog = 'replay'"
          :title="replayable ? '在本机展示冻结原文和当前回放对照' : '隔离回放需要已冻结的对话现场'">
          <Play/>隔离回放
        </button>
        <button v-if="record.frozen_at || record.todo || record.observation" class="quiet negative"
          :disabled="working" @click="mark('forget')"><Trash2/>清除保存记录</button>
        <small v-if="!compact" class="replay-hint">
          <template v-if="record.frozen_at">已冻结于 {{ timestamp(record.frozen_at, 'second') }}</template>
          <template v-else>标注或添加待办时自动冻结</template>
          {{ sceneAvailable ? '' : ' · 无可用现场' }}
        </small>
      </div>
      <div v-if="result.incomplete || result.pending_write || warnings.length" class="row wrap callout warning">
        <span v-if="result.incomplete">当前记录不完整，以下仅展示已取得的步骤。</span>
        <span v-if="result.pending_write">部分步骤正在写入，请稍后刷新。</span>
        <span v-for="(warning, i) in warnings" :key="i">{{ warning }}</span>
      </div>
      <TraceTimes :flow="result.flow" :observation="record.observation" :disabled="working" :compact="compact"
        :day="result.task.time.slice(0, 10)" @edit="dialog = 'wechat'" @locate="jump($event, tab === 'timing' ? 'timing' : 'flow')"/>
      <div class="row wrap view-strip">
        <div class="tabs" aria-label="追踪视图">
          <button v-for="(label, key) in views" :key="key" :aria-pressed="tab === key"
            @click="tab = key"><component :is="icons[key]"/>{{ label }}</button>
        </div>
        <small v-if="gapTime" class="missing">未定位 {{ elapsed(gapTime) }}</small>
        <button v-if="node" class="link see-node" aria-haspopup="dialog" @click="dialog = 'inspect'">检查所选节点</button>
        <button class="link toggle" :aria-expanded="!compact" @click="compact = !compact">
          <ChevronDown v-if="compact"/><ChevronUp v-else/>{{ compact ? '展开概览' : '收起概览' }}
        </button>
      </div>
      <div v-if="graph" class="box panel" :class="{solo: !node}">
        <template v-if="tab === 'scene'">
          <TraceScene v-if="!hidden" :target="target" :scene="result.scene" :nodes="graph.nodes" :selected="node" @jump="jump"/>
          <p v-else class="padded">窗口隐藏，已清空原文。</p>
        </template>
        <TraceDiagram v-else-if="graph.nodes.length || tab === 'timing'" v-model="selected"
          :flow="graph" :timing="tab === 'timing'"/>
        <Empty v-else title="这条回复没有记录处理步骤"/>
        <TraceInspector v-if="node && dialog !== 'inspect'" :key="node.id" :node="node" :nodes="graph.nodes" :tab="tab"
          @select="selected = $event" @jump="tab = $event"/>
      </div>
      <Sheet v-if="graph && node && dialog === 'inspect'" wide title="节点检查器" @close="dialog = ''">
        <TraceInspector :node="node" :nodes="graph.nodes" :tab="tab"
          @select="selected = $event" @jump="jump(selected, $event)"/>
      </Sheet>
      <WechatEditor v-if="dialog === 'wechat'" :observation="record.observation" :task-time="result.task.time"
        :busy="working" @close="dialog = ''" @save="observe"/>
      <TraceTodo v-if="dialog === 'todo'" :target="target" :edit="!!record.todo" :saving="working"
        @close="dialog = ''" @save="mark('todo', $event)"/>
      <TraceReplay v-if="dialog === 'replay'" :target="target" @close="dialog = ''"/>
    </template>
  </div>
</template>

<style scoped>
.detail {
  container: detail / inline-size;
  gap: 10px;
  margin-top: -12px;
  --list-height: clamp(260px, 100dvh - 367px, 850px);
}
.detail.condensed { --list-height: clamp(255px, 100dvh - 301px, 920px); }
.detail:has(.readout) { --list-height: clamp(243px, 100dvh - 505px, 850px); }
.heading { gap: 4px 14px; }
.heading h2 { font-size: 17px; max-width: 24%; }
.summary { font-size: 14px; flex: 0 1 auto; }
.heading .tools, .toggle { margin-left: auto; }
.heading .tools { gap: 1px; }
.heading .quiet { padding-inline: 5px; }
.meta-button { color: var(--muted); font-size: 13px; gap: 7px; }
.warning { padding: 8px 13px; font-size: 13px; }
.exported { color: var(--muted); font-size: 13px; }
.exported summary { cursor: pointer; width: fit-content; }
.exported code { display: block; padding: 7px 11px; background: var(--rail); user-select: all; }
.meta { font-size: 13px; color: var(--muted); gap: 4px 16px; }
.frozen { color: var(--focus); }
.actions { gap: 7px; }
.actions button { padding: 5px 10px; min-height: 32px; }
.actions button[aria-pressed=true] { opacity: 1; background: var(--wash); color: var(--brand); border-color: transparent; }
.replay-hint { margin-left: 4px; }
.missing { color: var(--warn); }
.view-strip { gap: 4px 12px; }
.box { display: grid; grid-template-columns: minmax(0, 1fr) clamp(233px, 30%, 350px); }
.box.solo { grid-template-columns: minmax(0, 1fr); }
.box > * { min-width: 0; }
.box > .inspector {
  align-self: start;
  position: sticky;
  top: 0;
  padding: 17px;
  border-left: 1px solid var(--hair);
  background: var(--paper);
  border-radius: 0 var(--radius) var(--radius) 0;
  max-height: calc(var(--list-height) + 36px);
  overflow: auto;
}
.see-node { display: none; }
@container detail (max-width: 960px) {
  .heading { gap: 4px 9px; }
  .summary { display: none; }
  .actions button { font-size: 13px; padding-inline: 8px; }
  .replay-hint { display: none; }
}
@container detail (max-width: 735px) {
  .box > .inspector { padding: 13px; }
  .short-id { display: none; }
  .tabs button { padding-inline: 8px; }
  .actions button { padding-inline: 6px; }
}
@container detail (max-width: 638px) {
  .box { grid-template-columns: minmax(0, 1fr); }
  .box > .inspector { display: none; }
  .see-node { display: inline-flex; }
}
@container detail (max-width: 550px) {
  .heading h2 { max-width: 47%; }
  .meta-button { order: 3; }
  .heading .tools { order: 4; }
}
@container detail (max-width: 375px) {
  .tabs button { padding-inline: 7px; font-size: 13px; }
  .tabs svg { display: none; }
}
</style>
