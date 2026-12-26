<script setup lang="ts">
import { ChevronRight, CircleStop, RefreshCw } from '@lucide/vue'
import { computed, ref, watch } from 'vue'
import { useConsole, useResult } from '../console'
import { duration, roomName, stamp, taskLabels } from '../format'
import type { Task, TaskDetail } from '../api'
import Sheet from './Sheet.vue'
import Empty from './Empty.vue'

defineProps<{items: Task[]; compact?: boolean}>()
const {state, post, ask, pending, run} = useConsole()
const {result, busy, error, load} = useResult<TaskDetail>()
const selected = ref('')
const current = computed(() => state.value.tasks.find(item => item.id === selected.value))
function groupName(id: string) {
  const group = state.value.groups.find(item => item.id === id)
  return group ? roomName(group) : id
}
function open(id: string) {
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
    <button v-for="task in items" :key="task.id" class="task-row" @click="open(task.id)">
      <span class="task-main">
        <strong class="ellipsis">{{ task.summary || task.stage }}</strong>
        <small class="ellipsis">{{ stamp(task.time, !compact) }} · {{ task.stage }}{{ task.room ? ' · ' + groupName(task.room) : '' }}</small>
      </span>
      <span v-if="!compact" class="task-model muted ellipsis">{{ task.model || '—' }}</span>
      <span class="mark" :class="task.status">{{ taskLabels[task.status] }}</span>
      <span class="task-time muted">{{ duration(task.duration_ms) }}</span>
      <ChevronRight/>
    </button>
  </div>
  <Empty v-else title="暂时没有任务" hint="新任务会在这里显示。"/>
  <Sheet v-if="selected" wide title="任务详情" @close="open('')">
    <div v-if="error" class="callout error" role="alert">{{ error }}</div>
    <template v-if="result">
      <div class="row between wrap">
        <span class="mark" :class="result.task.status">{{ taskLabels[result.task.status] }}</span>
        <span class="muted">{{ stamp(result.task.time, true) }}</span>
      </div>
      <h3 class="preserve">{{ result.task.summary || result.task.stage }}</h3>
      <dl class="facts">
        <dt>任务编号</dt><dd>{{ result.task.id }}</dd>
        <dt v-if="result.task.room">所在群</dt><dd v-if="result.task.room">{{ groupName(result.task.room) }}</dd>
        <dt v-if="result.task.model">模型</dt><dd v-if="result.task.model">{{ result.task.model }}</dd>
        <dt>当前阶段</dt><dd>{{ result.task.stage }}</dd>
        <dt>总耗时</dt><dd>{{ duration(result.task.duration_ms) }}</dd>
        <template v-if="result.task.first_answer_ms != null">
          <dt>后台接收到首答提交</dt><dd>{{ duration(result.task.first_answer_ms) }}</dd>
        </template>
      </dl>
      <h3>处理过程</h3>
      <p v-if="result.truncated" class="callout">记录较长，当前只显示部分处理步骤。</p>
      <ol v-if="result.events.length" class="timeline">
        <li v-for="(event, index) in result.events" :key="index">
          <div class="row between"><strong>{{ event.stage }}</strong><small>{{ stamp(event.time) }}</small></div>
          <p class="preserve">{{ event.message }}</p>
          <small v-if="event.duration_ms != null">本步用时 {{ duration(event.duration_ms) }}</small>
        </li>
      </ol>
      <p v-else class="muted">当前任务没有分步记录。</p>
    </template>
    <p v-else-if="busy" role="status">正在读取任务…</p>
    <template #actions>
      <button class="quiet" :disabled="busy" @click="open(selected)"><RefreshCw :class="{spin: busy}"/>刷新</button>
      <button v-if="result?.task.cancellable && result.task.status === 'running'"
        class="danger" :disabled="pending.has('cancel')" @click="cancel"><CircleStop/>取消任务</button>
    </template>
  </Sheet>
</template>
