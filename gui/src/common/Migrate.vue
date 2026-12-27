<script setup lang="ts">
import { ref, watch } from 'vue'
import { CircleCheck, FolderInput } from '@lucide/vue'
import { useConsole } from '../console'
import type { Output } from '../api'
import Sheet from './Sheet.vue'

const props = defineProps<{hasDraft?: boolean}>()
const emit = defineEmits<{done: []}>()
const {state, pending, ask, run} = useConsole()
const open = ref(false)
const path = ref('')
const useSongs = ref(false)
const preview = ref<Output<'migrate'>>()
const imported = ref<Output<'migrate'>>()
watch(path, () => preview.value = undefined)
async function inspect() {
  useSongs.value = false
  preview.value = await run('migrate', {path: path.value, preview: true}, '', false)
}
async function apply() {
  if (!preview.value || state.value.running || !await ask({
    title: '导入旧配置？',
    body: (props.hasDraft ? '导入成功后会放弃初次设置中未保存的修改。\n' : '') +
      '会先备份当前实例，再按预览导入。来源有聊天库时会替换现有聊天、人物和记忆。回复追踪的原文、冻结样本、待办和微信实收记录会被清除，备份无法找回。导入后服务保持停止。\n' + path.value,
    ok: props.hasDraft ? '放弃修改并导入' : '确认导入', danger: true,
  })) return
  imported.value = await run('migrate', {path: path.value, preview: false,
    song_folder: useSongs.value ? preview.value.song_folder : undefined})
}
function close() {
  if (pending.has('migrate')) return
  open.value = false
  useSongs.value = false
  if (!imported.value) return
  imported.value = undefined
  path.value = ''
  emit('done')
}
</script>

<template>
  <button type="button" :disabled="pending.has('save')" @click="open = true"><FolderInput/>导入旧配置</button>
  <Sheet v-if="open" :title="imported ? '迁移结果' : '从 helper 导入'" @close="close">
    <template v-if="!imported">
      <p>选择原有配置所在的本机目录。管理台会先读取内容供你核对，保持源目录不变。</p>
      <form id="preview-migration" class="field" @submit.prevent="inspect">
        <label for="legacy-path">原配置目录</label>
        <input id="legacy-path" v-model.trim="path" required autocomplete="off" placeholder="填写本机完整目录"
          :disabled="pending.has('migrate')">
      </form>
    </template>
    <strong v-if="imported" role="status" class="row"><CircleCheck/>{{ imported.message || '旧配置已导入' }}</strong>
    <strong v-else-if="preview">{{ preview.message || '导入预览' }}</strong>
    <ul v-if="imported || preview" class="stack compact">
      <li v-for="(line, i) in (imported || preview)?.details" :key="i">{{ line }}</li>
    </ul>
    <label v-if="preview?.song_folder && !imported" class="check">
      <input v-model="useSongs" type="checkbox" :disabled="pending.has('migrate')">
      <span>使用这台电脑下载目录里的原曲库
        <small class="block">{{ preview.song_folder }}</small>
      </span>
    </label>
    <small v-if="imported?.rollback">迁移前的备份编号　<code>{{ imported.rollback }}</code></small>
    <p v-if="!imported && state.running" class="negative">请在运行概览停止服务后再应用导入。</p>
    <template #actions>
      <button v-if="imported" class="primary" @click="close">完成</button>
      <template v-else>
        <button :disabled="pending.has('migrate') || !path" :class="{primary: !preview}" form="preview-migration" type="submit">
          {{ preview ? '重新预览' : '预览' }}
        </button>
        <button v-if="preview" :disabled="state.running || pending.has('migrate')" class="primary" @click="apply">应用导入</button>
      </template>
    </template>
  </Sheet>
</template>

<style scoped>
strong svg { color: var(--focus); }
ul { margin: 0; padding-left: 1.4em; overflow-wrap: anywhere; }
li::marker { color: var(--focus); }
</style>
