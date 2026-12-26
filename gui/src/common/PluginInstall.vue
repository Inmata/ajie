<script setup lang="ts">
import { ref } from 'vue'
import { PackagePlus } from '@lucide/vue'
import type { Plugin } from '../api'
import { useConsole } from '../console'
import Sheet from './Sheet.vue'

const props = defineProps<{plugin?: Plugin}>()
const emit = defineEmits<{close: []}>()
const { ask, run, pending } = useConsole()
const path = ref('')
const trusted = ref(false)
const action = props.plugin ? '升级插件' : '安装插件'

async function install() {
  if (!path.value || !trusted.value) return
  if (!await ask({
    title: action + '？',
    body: (props.plugin ? '将更新本地插件「' + props.plugin.title + '」。' : '将从以下目录安装插件。') +
      '\n' + path.value + '\n请确认你信任此来源，插件代码可在本机运行。',
    ok: action,
  })) return
  if (await run('install', {path: path.value, trusted: true, name: props.plugin?.name}, action + '成功')) emit('close')
}
</script>

<template>
  <Sheet :title="action" @close="emit('close')">
    <form id="plugin-install" class="stack" @submit.prevent="install">
      <div v-if="plugin" class="row">
        <strong>{{ plugin.title }}</strong><small>当前版本 {{ plugin.version }}</small>
      </div>
      <div class="field">
        <label for="plugin-path">本机插件目录</label>
        <input id="plugin-path" v-model.trim="path" required placeholder="填写已解包插件的完整目录" autocomplete="off">
        <small>请选择可信的插件目录。安装时将读取其中的插件清单和代码。</small>
      </div>
      <label class="check"><input v-model="trusted" type="checkbox" required>我信任此目录和其中的代码</label>
    </form>
    <template #actions>
      <button @click="emit('close')">取消</button>
      <button form="plugin-install" class="primary" :disabled="!path || !trusted || pending.has('install')"
        type="submit"><PackagePlus/>{{ action }}</button>
    </template>
  </Sheet>
</template>
