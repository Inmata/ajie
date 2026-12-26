<script setup lang="ts">
import { FolderOutput } from '@lucide/vue'
import { computed, ref } from 'vue'
import { useConsole } from '../console'
import { matches, stamp, taskLabels, taskRoomName } from '../format'
import type { Task } from '../api'
import TaskList from '../common/TaskList.vue'
import UsageCounts from '../common/UsageCounts.vue'
import Empty from '../common/Empty.vue'
import Search from '../common/Search.vue'

const { state, section, run, pending } = useConsole()
const page = computed(() => section.value || '任务')
const status = ref<Task['status'] | ''>('')
const room = ref('')
const level = ref('')
const query = ref('')
const path = ref('')
const levels = computed(() => [...new Set(state.value.logs.map(log => log.level))])
const labels: Record<string, string> = {DEBUG: '调试', INFO: '信息', WARNING: '警告', ERROR: '错误', CRITICAL: '严重'}
const taskRooms = computed(() => [...new Set(state.value.tasks.map(task => task.room).filter(Boolean))]
  .map(id => ({id, name: taskRoomName(state.value.groups, id)})))
const tasks = computed(() => state.value.tasks.filter(task =>
  (!status.value || task.status === status.value) && (!room.value || task.room === room.value)
  && matches(query.value, task.id, task.stage, task.summary, task.room, taskRoomName(state.value.groups, task.room),
    task.model || '', task.issue || '')))
const logs = computed(() => state.value.logs.filter(log =>
  (!level.value || log.level === level.value) && matches(query.value, log.message, log.level)))

async function exportDiagnostics() {
  const result = await run('export_diagnostics', {}, '诊断信息已导出')
  if (result) path.value = result.path
}
</script>

<template>
  <div class="row wrap between">
    <div class="tabs" aria-label="诊断分类">
      <button v-for="tab in ['任务', '日志']" :key="tab" :aria-pressed="page === tab"
        @click="section = tab; query = ''">{{ tab }}</button>
    </div>
    <button :disabled="pending.has('export_diagnostics')" @click="exportDiagnostics"><FolderOutput/>导出诊断</button>
  </div>
  <div v-if="path" class="callout">已保存到 <code>{{ path }}</code></div>
  <small>诊断包保留统计、匿名事件和操作时间，省略群名、账号、聊天、模型请求内容和控制台原文。</small>
  <section v-if="page === '任务' && !state.metrics.notice" class="panel padded stack">
    <div class="row between wrap">
      <h2>今日模型用量</h2>
      <small>{{ state.metrics.model_attempts ? '已结束 ' + state.metrics.model_attempts + ' 次调用' : '暂无已结束的调用记录' }}</small>
    </div>
    <div v-if="state.metrics.incomplete" class="callout">本次统计涉及的运行记录可能不全，数据只包含已保存的部分。</div>
    <UsageCounts :usage="state.metrics.usage" :attempts="state.metrics.model_attempts"/>
    <small>按模型服务返回的词元数统计。缓存读写单列，未上报的部分显示未知。</small>
  </section>
  <div class="row wrap filters">
    <Search v-model="query" :label="page === '任务' ? '搜索模型、原因或编号' : '搜索日志内容'"/>
    <template v-if="page === '任务'">
      <select v-model="status" aria-label="任务状态">
        <option value="">全部状态</option>
        <option v-for="(label, key) in taskLabels" :key="key" :value="key">{{ label }}</option>
      </select>
      <select v-model="room" aria-label="任务所在群">
        <option value="">全部群聊</option>
        <option v-for="group in taskRooms" :key="group.id" :value="group.id">{{ group.name }}</option>
      </select>
    </template>
    <select v-else v-model="level" aria-label="日志级别">
      <option value="">所有级别</option>
      <option v-for="item in levels" :key="item" :value="item">{{ labels[item] || item }}</option>
    </select>
  </div>
  <section class="panel padded">
    <div v-if="page === '任务' && state.metrics.notice" class="callout">{{ state.metrics.notice }}</div>
    <TaskList v-if="page === '任务'" :items="tasks"/>
    <div v-else-if="logs.length" class="divided">
      <div v-for="(log, i) in logs" :key="i" class="log">
        <time :datetime="log.time">{{ stamp(log.time, true) }}</time>
        <strong :class="log.level.toLowerCase()">{{ labels[log.level] || log.level }}</strong>
        <code class="preserve">{{ log.message }}</code>
      </div>
    </div>
    <Empty v-else title="没有符合条件的日志"/>
  </section>
</template>
