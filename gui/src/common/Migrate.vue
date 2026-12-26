<script setup lang="ts">
import { ref, watch } from 'vue'
import { FolderInput } from '@lucide/vue'
import { useConsole } from '../console'
import type { Output } from '../api'
import Sheet from './Sheet.vue'

const emit = defineEmits<{done: []}>()
const {state, pending, ask, run} = useConsole()
const open = ref(false)
const path = ref('')
const preview = ref<Output<'migrate'>>()
watch(path, () => preview.value = undefined)
async function inspect() {
  preview.value = await run('migrate', {path: path.value, preview: true}, '', false)
}
async function apply() {
  if (!preview.value || state.value.running || !await ask({
    title: '导入旧配置？',
    body: '将按预览更新当前本机配置。请核对来源目录，导入后再启动服务。\n' + path.value,
    ok: '确认导入', danger: true,
  })) return
  if (await run('migrate', {path: path.value, preview: false}, '旧配置已导入')) {
    open.value = false
    path.value = ''
    emit('done')
  }
}
</script>

<template>
  <button type="button" @click="open = true"><FolderInput/>导入旧配置</button>
  <Sheet v-if="open" title="从 helper 导入" @close="open = false">
    <p>选择原有配置所在的本机目录。管理台会先读取内容供你核对，保持源目录不变。</p>
    <form id="preview-migration" class="field" @submit.prevent="inspect">
      <label for="legacy-path">原配置目录</label>
      <input id="legacy-path" v-model.trim="path" required autocomplete="off" placeholder="填写本机完整目录"
        :disabled="pending.has('migrate')">
    </form>
    <div v-if="preview" class="callout stack">
      <strong>{{ preview.message || '导入预览' }}</strong>
      <ul v-if="preview.details?.length"><li v-for="(line, i) in preview.details" :key="i">{{ line }}</li></ul>
    </div>
    <p v-if="state.running" class="negative">请在运行概览停止服务后再应用导入。</p>
    <template #actions>
      <button :disabled="pending.has('migrate') || !path" :class="{primary: !preview}" form="preview-migration" type="submit">
        {{ preview ? '重新预览' : '预览' }}
      </button>
      <button v-if="preview" :disabled="state.running || pending.has('migrate')" class="primary" @click="apply">应用导入</button>
    </template>
  </Sheet>
</template>
