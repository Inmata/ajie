<script setup lang="ts">
import { FolderOutput } from '@lucide/vue'
import { computed, ref } from 'vue'
import { useConsole } from '../console'
import { matches, roomName, stamp, taskLabels } from '../format'
import type { Task } from '../api'
import TaskList from '../common/TaskList.vue'
import Empty from '../common/Empty.vue'
import Search from '../common/Search.vue'

const { state, section, run, pending } = useConsole()
const page = ref(section.value || '任务')
const status = ref<Task['status'] | ''>('')
const room = ref('')
const level = ref('')
const query = ref('')
const path = ref('')
const levels = computed(() => [...new Set(state.value.logs.map(log => log.level))])
const labels: Record<string, string> = {DEBUG: '调试', INFO: '信息', WARNING: '警告', ERROR: '错误', CRITICAL: '严重'}
const taskRooms = computed(() => [...new Set(state.value.tasks.map(task => task.room).filter(Boolean))].map(id => {
  const group = state.value.groups.find(item => item.id === id)
  return {id, name: group ? roomName(group) : id}
}))
const tasks = computed(() => state.value.tasks.filter(task =>
  (!status.value || task.status === status.value) && (!room.value || task.room === room.value)
  && matches(query.value, task.id, task.stage, task.summary, task.room, task.model || '')))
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
        @click="page = tab; query = ''">{{ tab }}</button>
    </div>
    <button :disabled="pending.has('export_diagnostics')" @click="exportDiagnostics"><FolderOutput/>导出诊断</button>
  </div>
  <div v-if="path" class="callout">已保存到 <code>{{ path }}</code></div>
  <div class="row wrap filters">
    <Search v-model="query" :label="page === '任务' ? '搜索任务、模型或编号' : '搜索日志内容'"/>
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
