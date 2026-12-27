<script setup lang="ts">
import { ChevronRight, CircleStop, RefreshCw, Route } from '@lucide/vue'
import { computed, ref, watch } from 'vue'
import { useConsole, useResult } from '../console'
import { duration, stamp, taskLabels, taskRoomName } from '../format'
import type { Task, TaskDetail } from '../api'
import Sheet from './Sheet.vue'
import Empty from './Empty.vue'
import TaskEvidence from './TaskEvidence.vue'

defineProps<{items: Task[]; compact?: boolean}>()
const {state, post, ask, pending, run, openTrace} = useConsole()
const {result, busy, error, load} = useResult<TaskDetail>()
const selected = ref('')
const allSteps = ref(false)
const keySteps = computed(() => result.value?.events.filter(event => event.key_step !== false) || [])
const visibleSteps = computed(() => allSteps.value || !keySteps.value.length ? result.value?.events : keySteps.value)
const current = computed(() => state.value.tasks.find(item => item.id === selected.value))
function groupName(id: string) {
  return taskRoomName(state.value.groups, id)
}
function open(id: string) {
  if (id !== selected.value) allSteps.value = false
  selected.value = id
  result.value = undefined
  void load(id ? () => post('task', {id}) : undefined)
}
watch(current, (task, previous) => {
  if (!task || busy.value || previous?.id !== task.id) return
  if (!['running', 'pending'].includes(previous.status)) return
  void load(() => post('task', {id: task.id}))
})
async function cancel() {
  const id = selected.value
  if (!await ask({title: '取消当前任务？', body: result.value!.task.summary, ok: '取消任务', danger: true})) return
  if (await run('cancel', {id}, '已请求取消任务') && id === selected.value) open(id)
}
</script>

<template>
  <div v-if="items.length" class="tasks divided" :class="{compact}">
    <div v-for="task in items" :key="task.id" class="task-entry row">
      <button class="task-row" @click="open(task.id)">
      <span class="task-main">
        <strong class="ellipsis" :title="task.summary">{{ task.summary || task.stage }}</strong>
        <small v-if="task.issue" class="negative ellipsis" :title="task.issue">{{ task.issue }}</small>
        <small class="ellipsis">{{ stamp(task.time, !compact) }} · {{ task.stage }}{{ task.room ? ' · ' + groupName(task.room) : '' }}</small>
      </span>
      <span v-if="!compact" class="task-model muted ellipsis" :title="task.model">{{ task.model || '—' }}</span>
      <span class="mark" :class="task.status">{{ taskLabels[task.status] }}</span>
      <span v-if="!compact || task.first_answer_ms !== task.duration_ms" class="task-time muted" title="任务总时长">{{ duration(task.duration_ms) }}</span>
      <ChevronRight/>
      </button>
      <button v-if="task.room" class="link task-trace" :aria-label="'追踪回复 ' + task.id"
        :title="'追踪回复 ' + task.id" @click="openTrace(task)"><Route/><span>追踪</span></button>
    </div>
  </div>
  <Empty v-else title="暂时没有任务" :hint="compact ? '有群友艾特我后，可以在这里看进度和首答耗时。' : '可以换个筛选条件，或在系统设置中检查任务记录。'"/>
  <Sheet v-if="selected" wide title="任务详情" @close="open('')">
    <div v-if="error" class="callout error" role="alert">{{ error }}</div>
    <template v-if="result">
      <div class="row between wrap">
        <span class="mark" :class="result.task.status">{{ taskLabels[result.task.status] }}</span>
        <span class="muted">{{ stamp(result.task.time, true) }}</span>
      </div>
      <h3 class="preserve">{{ result.task.summary || result.task.stage }}</h3>
      <div v-if="result.task.issue" class="callout error">{{ result.task.issue }}</div>
      <dl class="facts">
        <dt>任务编号</dt><dd>{{ result.task.id }}</dd>
        <dt v-if="result.task.room">所在群</dt><dd v-if="result.task.room">{{ groupName(result.task.room) }}</dd>
        <dt>当前阶段</dt><dd>{{ result.task.stage }}</dd>
        <dt>记录跨度</dt><dd>{{ duration(result.task.duration_ms) }}</dd>
        <dt>开始时间</dt><dd>{{ result.task.time.slice(0, 23).replace('T', ' ') }}</dd>
        <dt>首答提交确认</dt><dd>{{ result.first_at?.slice(0, 23).replace('T', ' ') || '暂无可配对时间' }}</dd>
        <dt>首答耗时</dt><dd>{{ result.task.first_answer_ms == null ? '未知' : duration(result.task.first_answer_ms) }}</dd>
      </dl>
      <small>首答从后台收到消息计到首个实际答复提交确认。进度提醒单独记录，群友在微信收到的时间未知。</small>
      <TaskEvidence :detail="result"/>
      <div class="row between wrap">
        <h3>处理过程</h3>
        <button v-if="keySteps.length && keySteps.length < result.events.length" class="link"
          :aria-expanded="allSteps" @click="allSteps = !allSteps">
          {{ allSteps ? '只看关键步骤' : '查看全部 ' + result.events.length + ' 步' }}
        </button>
      </div>
      <ol v-if="result.events.length" class="timeline">
        <li v-for="(event, index) in visibleSteps" :key="index">
          <div class="row between"><strong>{{ event.stage }}</strong><small>{{ event.time.slice(11, 23) }}</small></div>
          <p class="preserve">{{ event.message }}</p>
          <small v-if="event.duration_ms != null">本步用时 {{ duration(event.duration_ms) }}</small>
          <small v-if="event.lock_wait_ms != null"> · 等待发送锁 {{ duration(event.lock_wait_ms) }}</small>
          <small v-if="allSteps && event.kind"> · {{ event.kind }}</small>
        </li>
      </ol>
      <p v-else class="muted">当前任务没有分步记录。</p>
    </template>
    <p v-else-if="busy" role="status">正在读取任务…</p>
    <template #actions>
      <button v-if="result?.task.room" class="push-left" @click="openTrace(result.task)"><Route/>回复追踪</button>
      <button class="quiet" :disabled="busy" @click="open(selected)"><RefreshCw :class="{spin: busy}"/>刷新</button>
      <button v-if="result?.task.cancellable && result.task.status === 'running'"
        class="danger" :disabled="pending.has('cancel')" @click="cancel"><CircleStop/>取消任务</button>
    </template>
  </Sheet>
</template>
