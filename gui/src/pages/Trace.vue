<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { CheckCheck, ChevronRight, Eye, EyeOff, FileClock, RefreshCw, Settings2, X } from '@lucide/vue'
import { useConsole } from '../console'
import { duration, matches, stamp, taskLabels, taskRoomName } from '../format'
import type { Task, TraceRef } from '../api'
import Empty from '../common/Empty.vue'
import Search from '../common/Search.vue'
import TraceBatch from '../trace/TraceBatch.vue'
import TraceDetail from '../trace/TraceDetail.vue'

const {state, post, go, offline, traceTarget, hidden} = useConsole()
const error = ref('')
const busy = ref(false)
const saved = ref(false)
const room = ref('')
const filterDay = ref('')
const query = ref('')
const category = ref('')
const entries = shallowRef<Task[]>([])
const allowPreview = computed(() => state.value.config['logs.capture_scene'] === true)
const showing = ref(false)
const previews = shallowRef(new Map<Task, Pick<Task, 'question' | 'answer'>>())
const before = ref<number | null>(null)
const notice = ref('')
const incomplete = ref(false)
const catalog = ref<HTMLElement>()
const group = (id: string) => taskRoomName(state.value.groups, id)
const groups = computed(() => state.value.groups.map(({id}) => ({id, name: group(id)})))
let sequence = 0
const scope = computed(() => {
  const {profile, account, chat_scope, config, groups} = state.value
  return JSON.stringify([profile, account, chat_scope, config['logs.capture_scene'], config['logs.trace'],
    config['members.history_enabled'], config['members.daily_clear'], groups.map(g => [g.id, g.enabled]), !!offline.value])
})
const days = computed(() => {
  const byDay = new Map<string, Task[]>()
  for (const task of entries.value) {
    const filter = category.value
    if (filter && !(filter === 'frozen' ? task.frozen_at : task.todo === filter || task.label === filter)) continue
    const preview = previews.value.get(task)
    if (!matches(query.value, task.id, task.stage, task.model || '', group(task.room),
      task.time.replace('T', ' '), preview?.question || '', preview?.answer || '')) continue
    const day = task.time.slice(0, 10)
    if (!byDay.has(day)) byDay.set(day, [])
    byDay.get(day)!.push(task)
  }
  return byDay
})

const samples = computed(() => saved.value ? Array.from(days.value.values()).flat().filter(t => t.label) : [])
const batch = shallowRef<Task[]>()
function compare() {
  const selected = samples.value
  clearPreview()
  batch.value = selected
}
function clearPreview() {
  batch.value = undefined
  sequence++
  busy.value = false
  showing.value = false
  query.value = ''
  previews.value = new Map()
}
async function read(append = false) {
  const request = ++sequence
  error.value = ''
  if (!append) {
    entries.value = []
    previews.value = new Map()
    before.value = null
    notice.value = ''
    incomplete.value = false
  }
  if (offline.value || hidden.value || traceTarget.value) return
  busy.value = true
  try {
    const data = await post('trace_catalog', {
      saved: saved.value, room: room.value || undefined, before: before.value ?? undefined,
      day: filterDay.value || undefined, reveal: showing.value && allowPreview.value ? true : undefined,
    })
    if (request !== sequence) return
    const snippets = new Map(previews.value)
    const tasks = data.tasks.map(({question, answer, ...task}) => {
      if (showing.value && (question || answer)) snippets.set(task, {question, answer})
      return task
    })
    entries.value = [...entries.value, ...tasks]
    previews.value = snippets
    before.value = data.next_before
    if (data.notice) notice.value = data.notice
    incomplete.value ||= data.incomplete
  } catch (e) {
    if (request !== sequence) return
    if (showing.value) clearPreview()
    error.value = (e as Error).message
  } finally {
    if (request === sequence) busy.value = false
  }
}
function togglePreview() {
  if (showing.value) {
    clearPreview()
    if (!entries.value.length) void read()
  } else if (allowPreview.value) {
    showing.value = true
    void read()
  }
}
function refresh() {
  clearPreview()
  void read()
}
function filterCategory() {
  query.value = ''
  if (showing.value) togglePreview()
}
watch([scope, saved, room, filterDay], ([s, mode], [previous, oldMode]) => {
  if (s !== previous) {
    traceTarget.value = undefined
    category.value = ''
    if (room.value && !groups.value.some(g => g.id === room.value)) {
      room.value = ''
      return
    }
  }
  if (mode !== oldMode) category.value = ''
  refresh()
})
watch(hidden, value => {
  if (value) clearPreview()
  else if (!traceTarget.value && !entries.value.length) void read()
})
onBeforeUnmount(clearPreview)
if (!traceTarget.value && !offline.value) read()

function back() {
  traceTarget.value = undefined
  if (!entries.value.length) read()
  catalog.value?.closest('main')?.scrollTo({top: 0})
  void nextTick(() => catalog.value?.querySelector<HTMLButtonElement>('.tabs [aria-pressed=true]')?.focus())
}
function select(task: TraceRef) {
  clearPreview()
  traceTarget.value = {room: task.room, id: task.id}
  catalog.value?.closest('main')?.scrollTo({top: 0})
}
function sync(task: Task, keep: boolean) {
  entries.value = entries.value.flatMap(v => v.id !== task.id || v.room !== task.room ? [v]
    : saved.value && !keep ? [] : [task])
}
</script>

<template>
  <div ref="catalog" class="catalog stack">
    <TraceDetail v-if="traceTarget && !offline" :key="traceTarget.id" :target="traceTarget" @back="back" @change="sync" @related="select"/>
    <template v-else-if="!offline">
      <div class="row between wrap toolbar">
        <div class="tabs" aria-label="回复目录">
          <button :aria-pressed="!saved" @click="saved = false"><FileClock/>全部回复</button>
          <button :aria-pressed="saved" @click="saved = true"><CheckCheck/>已保存</button>
        </div>
        <div class="row wrap">
          <button v-if="samples.length" :disabled="busy" @click="compare">回放评测集（{{ samples.length }}）</button>
          <button v-if="allowPreview" :aria-pressed="showing" class="preview" @click="togglePreview">
            <EyeOff v-if="showing"/><Eye v-else/>{{ showing ? '隐藏问答' : '临时显示问答' }}
          </button>
          <button class="quiet" @click="go('settings', '日志')"><Settings2/>记录设置</button>
          <button :disabled="busy" @click="refresh"><RefreshCw :class="{spin: busy}"/>刷新目录</button>
        </div>
      </div>
      <TraceBatch v-if="batch" :tasks="batch" @close="batch = undefined" @select="select"/>
      <form class="row wrap filters" autocomplete="off" @submit.prevent>
        <Search v-model="query" :label="showing ? '搜索已加载的问答、时间、群或编号' : '搜索已加载的时间、群、模型、阶段或编号'"/>
        <div class="row date-filter">
          <input v-model="filterDay" type="date" aria-label="回复日期" title="按本机显示时区筛选回复日期">
          <button v-if="filterDay" type="button" class="icon" aria-label="清除日期" title="清除日期" @click="filterDay = ''"><X/></button>
        </div>
        <select v-model="room" aria-label="追踪所在群">
          <option value="">全部群聊</option>
          <option v-for="g in groups" :key="g.id" :value="g.id">{{ g.name }}</option>
        </select>
        <select v-if="saved" v-model="category" aria-label="保存分类" @change="filterCategory">
          <option value="">全部分类</option>
          <option value="good">优秀</option>
          <option value="issue">问题</option>
          <option value="frozen">已冻结</option>
          <option value="open">待办</option>
          <option value="done">待办已完成</option>
        </select>
      </form>
      <small v-if="showing" class="preview-hint">
        仅在本机临时展示当轮提问和已确认的首条文字答复，每段最多 96 字。切换范围或隐藏窗口后会清空。
      </small>
      <div v-if="notice || incomplete" class="callout stack compact">
        <span v-if="notice">{{ notice }}</span>
        <span v-if="incomplete">有些记录暂时无法读取，目录只列出可用的回复。</span>
      </div>
      <div v-if="error" class="callout error" role="alert">{{ error }}</div>
      <section v-for="[day, tasks] of days" :key="day" class="trace-day">
        <div class="day-heading">
          <h2>{{ day }}</h2>
          <small>群聊与阶段</small><small>状态</small><small>后台首答</small><small>记录跨度</small>
        </div>
        <div class="divided">
          <button v-for="task in tasks" :key="task.id" class="entry" @click="select(task)">
            <time :datetime="task.time">{{ stamp(task.time) }}</time>
            <span class="entry-main">
              <strong class="ellipsis">{{ group(task.room) }}</strong>
              <span v-if="task.label" class="badge" :class="task.label === 'issue' ? 'failed' : 'active'">
                {{ task.label === 'issue' ? '问题' : '优秀' }}
              </span>
              <span v-if="task.frozen_at" class="badge">已冻结</span>
              <span v-if="task.todo" class="badge">{{ task.todo === 'open' ? '待办' : '待办已完成' }}</span>
              <small class="ellipsis">{{ task.stage }}{{ task.model ? ' · ' + task.model : '' }} · {{ task.id }}</small>
            </span>
            <span :class="['mark', task.status]">{{ taskLabels[task.status] }}</span>
            <span class="first-time"><small>后台首答 </small>{{ duration(task.first_answer_ms) }}</span>
            <span class="span-time muted">{{ duration(task.duration_ms) }}</span>
            <ChevronRight/>
            <span v-if="showing" class="snippets">
              <span v-if="previews.get(task)?.question" class="snippet">
                <small>提问</small><span class="preserve">{{ previews.get(task)?.question }}</span>
              </span>
              <span v-if="previews.get(task)?.answer" class="snippet">
                <small>首答</small><span class="preserve">{{ previews.get(task)?.answer }}</span>
              </span>
              <small v-if="!previews.has(task)">暂无可显示的问答片段</small>
            </span>
          </button>
        </div>
      </section>
      <Empty v-if="!days.size && !busy && !error && (filterDay || category || room || query)"
        :title="category || query ? '已加载的回复中没有匹配项' : '当前范围没有匹配的回复'"
        :hint="before != null ? '换个关键词，或加载更早的回复继续找。' : '可以调整日期、群聊或搜索条件。'"/>
      <Empty v-else-if="!days.size && !busy && !error"
        :title="saved ? '还没有保存的回复' : '暂无可追踪的回复'"
        :hint="saved ? '在回复详情中标为优秀、问题，冻结现场或添加待办后，可以从这里找回。' : '记录需要启用保存聊天记录和脱敏任务详情，并关闭每天清空。'"/>
      <div class="row wrap between">
        <small v-if="busy" role="status">正在读取回复目录…</small>
        <small v-else-if="entries.length">已加载 {{ entries.length }} 条{{ showing ? '，正在临时显示问答。' : '，目录仅展示任务信息。' }}</small>
        <button v-if="before != null" :disabled="busy" @click="read(true)">加载更早的回复</button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.toolbar > .row { gap: 8px; }
.preview[aria-pressed=true] { background: var(--wash); color: var(--brand); border-color: transparent; }
.preview-hint { margin-top: -8px; }
.date-filter { gap: 3px; }
.date-filter input { min-width: 142px; }
.snippets {
  grid-column: 2 / -1;
  display: grid;
  gap: 6px;
  min-width: 0;
  color: var(--ink);
  font-weight: 400;
  line-height: 1.65;
}
.snippet { display: grid; grid-template-columns: 34px minmax(0, 1fr); gap: 7px; align-items: baseline; }
.snippet small { color: var(--focus); }
.snippet + .snippet small { color: var(--brand); }
.trace-day { container: day / inline-size; }
.day-heading, .entry {
  display: grid;
  grid-template-columns: 104px minmax(0, 1fr) 84px 92px 92px 18px;
  gap: 10px;
  align-items: center;
  padding: 12px;
  text-align: left;
}
.day-heading { border-bottom: 1px solid var(--border); padding-block: 5px 10px; }
.day-heading h2 { font-size: 15px; }
.entry { width: 100%; background: transparent; border: 0; border-radius: 0; }
.entry:not(:disabled):hover { color: var(--brand); border-color: var(--hair); }
.entry-main { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 6px; min-width: 0; }
.entry-main small { flex-basis: 100%; }
.entry svg, time { color: var(--muted); }
.first-time small { display: none; }
@container day (max-width: 740px) {
  .entry, .day-heading { grid-template-columns: 90px minmax(0, 1fr) 80px 94px 18px; padding-inline: 4px; }
  .day-heading small:last-child, .span-time { display: none; }
}
@container day (max-width: 540px) {
  .entry { grid-template-columns: minmax(0, 1fr) auto; gap: 3px 9px; }
  .day-heading small, .entry svg { display: none; }
  .entry-main { grid-column: 1; grid-row: 2 / span 2; }
  .mark, .first-time { justify-self: end; }
  .first-time { font-size: 13px; }
  .first-time small { display: block; text-align: right; }
  .snippets { grid-column: 1 / -1; grid-row: 4; margin-top: 8px; }
}
@media (max-width: 640px) {
  .toolbar > .row { gap: 5px; }
  .toolbar > .row button { padding-inline: 8px; }
  .filters .search { flex-basis: 100%; }
  .date-filter { flex: 1 1 180px; }
  .filters select { flex: 1 1 120px; }
}
</style>
