<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef } from 'vue'
import { ChevronRight } from '@lucide/vue'
import type { Output, Task } from '../api'
import Sheet from '../common/Sheet.vue'
import { useConsole } from '../console'
import { stamp, taskRoomName } from '../format'

const props = defineProps<{tasks: Task[]}>()
const emit = defineEmits<{close: []; select: [task: Task]}>()
const {post, state} = useConsole()
type Row = {task: Task; result?: Output<'trace_evaluate'>; error?: string}
const rows = shallowRef<Row[]>([])
const changed = computed(() => rows.value.filter(r => r.result?.changed).length)
const unavailable = computed(() => rows.value.filter(r => !r.result?.compared).length)
const running = ref(true)
let stopped = false
onBeforeUnmount(() => { stopped = true })

async function compare() {
  for (const task of props.tasks) {
    const row: Row = {task}
    try {
      row.result = await post('trace_evaluate', {id: task.id, room: task.room})
    } catch (e) {
      row.error = (e as Error).message
    }
    if (stopped) break
    rows.value = [...rows.value, row]
  }
  running.value = false
}
void compare()
</script>

<template>
  <Sheet title="评测集回放" wide @close="emit('close')">
    <p>按当前筛选，逐条复算已加载的优秀和问题样本。只在本机使用冻结材料，不连接微信、模型或工具。变动的回复需要点开看，才能判断改得好不好。</p>
    <div class="row wrap counts" role="status">
      <strong>{{ running ? '回放中' : '已核对' }} {{ rows.length }} / {{ tasks.length }} 条</strong>
      <span>{{ changed }} 条有变化</span>
      <span>{{ unavailable }} 条无法比较</span>
    </div>
    <div class="divided">
      <button v-for="{task, result, error} in rows" :key="task.id" class="row entry" @click="emit('select', task)">
        <span class="badge" :class="task.label === 'good' ? 'active' : 'failed'">{{ task.label === 'good' ? '优秀' : '问题' }}</span>
        <span class="identity">
          <strong class="ellipsis">{{ taskRoomName(state.groups, task.room) }}</strong>
          <small :title="task.id">{{ stamp(task.time, true) }} · #{{ task.id.slice(-7) }}</small>
        </span>
        <span class="result">
          <span v-if="error">{{ error }}</span>
          <template v-else-if="result">
            <strong v-if="result.compared">{{ result.compared }} 项可比，{{ result.changed }} 项有变化</strong>
            <strong v-else>缺少可比材料</strong>
            <small v-if="result.missing">{{ result.missing }} 项缺少一侧或两侧记录</small>
            <small v-if="result.incomplete">现场不完整</small>
          </template>
        </span>
        <ChevronRight/>
      </button>
    </div>
    <template #actions>
      <button @click="emit('close')">{{ running ? '停止并关闭' : '关闭评测' }}</button>
    </template>
  </Sheet>
</template>

<style scoped>
.counts { padding-block: 8px; gap: 6px 16px; }
.entry { width: 100%; padding: 12px 4px; border: 0; border-radius: 0; background: transparent; text-align: left; }
.identity, .result { min-width: 0; display: grid; gap: 4px; }
.identity { flex: 1; overflow-wrap: anywhere; }
.result { max-width: 48%; text-align: right; font-size: 13px; }
@media (max-width: 600px) {
  .entry { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; }
  .result { grid-column: 2; max-width: 100%; text-align: left; }
  .entry > svg { grid-column: 3; grid-row: 1 / 3; }
}
</style>
