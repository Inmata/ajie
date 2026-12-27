<script setup lang="ts">
import { ref } from 'vue'
import { useConsole, useResult } from '../console'
import type { TraceRef } from '../api'
import Sheet from '../common/Sheet.vue'

const props = defineProps<{target: TraceRef; edit: boolean; saving: boolean}>()
const emit = defineEmits<{close: []; save: [note: string]}>()
const {post} = useConsole()
const {busy, error, load, result} = useResult<string>()
const note = ref('')
if (props.edit) {
  void load(async () => (await post('trace_detail', {...props.target, show_note: true})).record.note)
    .then(() => { note.value = result.value || '' })
}
</script>

<template>
  <Sheet :title="edit ? '编辑待办备注' : '添加待办'" @close="emit('close')">
    <p v-if="error" class="callout error" role="alert">{{ error }}</p>
    <p v-else-if="busy" role="status">正在读取本机备注…</p>
    <template v-else>
      <div class="field">
        <label for="trace-note">需要跟进的事 <small>选填</small></label>
        <textarea id="trace-note" v-model="note" rows="4" maxlength="200" autofocus
          :disabled="saving" autocomplete="off" spellcheck="false"/>
        <small>{{ note.length }} / 200　备注仅保存在本机，不会写入脱敏导出。</small>
      </div>
    </template>
    <template #actions>
      <button @click="emit('close')">取消</button>
      <button class="primary" :disabled="busy || !!error || saving" @click="emit('save', note)">保存待办</button>
    </template>
  </Sheet>
</template>
