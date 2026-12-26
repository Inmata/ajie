<script setup lang="ts">
import { ref, watch } from 'vue'
import type { Memory, MemoryDetail } from '../api'
import { useConsole, useResult } from '../console'
import Sheet from './Sheet.vue'

const props = defineProps<{memory: Memory; room: string}>()
const emit = defineEmits<{close: []; corrected: []}>()
const {post, ask, run, pending} = useConsole()
const {result, error, busy, load} = useResult<MemoryDetail>()
const page = ref(1)
const labels: Record<string, string> = {
  add: '人工添加', correct: '人工修订', 'correct-with-source': '依据新消息修订',
  forget: '停用记忆', move: '变更所属人物', classify: '调整分类',
}
const key = {room: props.room, id: props.memory.id, revision: props.memory.revision}
watch(page, value => load(() => post('memory_detail', {...key, page: value})), {immediate: true})

async function undo(content: string) {
  if (!await ask({title: '恢复修订前的内容？', body: '会保存为一条新的人工修订，原记录仍保留。\n' + content,
    ok: '确认恢复'})) return
  if (await run('edit_memory', {...key, content}, '已恢复修订前的内容')) emit('corrected')
}
</script>

<template>
  <Sheet title="依据与修订记录" wide @close="emit('close')">
    <div class="stack compact">
      <strong>{{ memory.name }} · {{ memory.kind }}</strong>
      <p class="preserve">{{ memory.content }}</p>
      <small>更新于 {{ memory.updated_at }}{{ memory.status === 'forgotten' ? ' · 已停用' : '' }}</small>
    </div>
    <p v-if="busy" role="status">正在读取记录…</p>
    <p v-else-if="error" class="callout error" role="alert">{{ error }}</p>
    <template v-else-if="result">
      <section v-if="page === 1 || result.sources.length" class="stack compact">
        <h3>记忆依据</h3>
        <small v-if="!result.sources.length">来源未知。没有保存可核对的依据。</small>
        <div v-else class="divided">
          <article v-for="(source, index) in result.sources" :key="index" class="item stack compact">
            <div class="row wrap">
              <strong>{{ source.kind }}{{ source.message_id ? ' #' + source.message_id : '' }}</strong>
              <small>{{ source.speaker }} {{ source.time }}</small>
            </div>
            <p v-if="source.text" class="preserve">{{ source.text }}</p>
            <small v-else-if="source.message_id">仅保留了消息线索，当前无法查看这条原话。</small>
          </article>
        </div>
      </section>
      <section v-if="page === 1 || result.edits.length" class="stack compact">
        <h3>修订记录</h3>
        <small v-if="!result.edits.length">没有保存修订记录。</small>
        <div v-else class="divided">
          <article v-for="(edit, index) in result.edits" :key="index" class="item stack compact">
            <div class="row wrap between">
              <strong>{{ labels[edit.action] || '历史更新' }}</strong>
              <small>{{ edit.edited_at }}</small>
            </div>
            <template v-if="edit.action !== 'forget'">
              <p v-if="edit.previous" class="preserve"><small>修改前　</small>{{ edit.previous }}</p>
              <p class="preserve"><small>修改后　</small>{{ edit.replacement }}</p>
            </template>
            <button v-if="memory.status !== 'forgotten' && edit.previous && edit.previous !== memory.content &&
              ['correct', 'correct-with-source'].includes(edit.action)" :disabled="pending.has('edit_memory')"
              @click="undo(edit.previous)">恢复这次修订前的内容</button>
          </article>
        </div>
      </section>
    </template>
    <template #actions>
      <div v-if="page > 1 || result?.more" class="row grow">
        <button :disabled="page === 1 || busy" @click="page--">上一页</button>
        <small>第 {{ page }} 页</small>
        <button :disabled="!result?.more || busy" @click="page++">下一页</button>
      </div>
      <button @click="emit('close')">关闭</button>
    </template>
  </Sheet>
</template>
