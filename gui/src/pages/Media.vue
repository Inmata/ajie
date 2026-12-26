<script setup lang="ts">
import { Folder, RefreshCw } from '@lucide/vue'
import { computed, ref, watch } from 'vue'
import type { FileItem } from '../api'
import { useConsole, useResult } from '../console'
import { matches, size } from '../format'
import AvatarEditor from '../common/AvatarEditor.vue'
import ConfigForm from '../common/ConfigForm.vue'
import Empty from '../common/Empty.vue'
import Search from '../common/Search.vue'

const {state, post, pending, run} = useConsole()
const transcription = computed(() => state.value.transcription)
const asrStatus = computed(() => {
  const {state: status, rooms, failure} = transcription.value
  if (status === 'ready') return '正在转写 ' + rooms + ' 个群的语音'
  if (status === 'disabled') return '语音识别插件已关闭'
  if (status === 'waiting') return '等待微信连接或分配启用的群聊'
  if (status === 'stopped') return '服务已停止'
  return {
    resources: '转写资源不完整，请检查目录',
    dependency: '转写依赖未加载，请检查安装文件',
    io: '转写文件无法读取，请检查目录权限',
    model: '转写模型加载失败，请检查模型文件',
    '': '语音转写启动失败',
  }[failure]
})
const {result, busy, error, load} = useResult<FileItem[]>()
const query = ref('')
const missing = ref(false)
const items = computed(() => (result.value || []).filter(file =>
  (!missing.value || !file.available) && matches(query.value, file.type, file.path, file.name)))
function refresh() {
  return load(async () => (await post('media', {})).items)
}
watch(() => state.value.revision, refresh, {immediate: true})
</script>

<template>
  <div class="split media-grid">
    <section class="panel padded stack">
      <div class="row between">
        <h2>本机资源</h2>
        <button class="icon" aria-label="刷新资源" :disabled="busy" @click="refresh">
          <RefreshCw :class="{spin: busy}"/>
        </button>
      </div>
      <div v-if="transcription.state === 'failed'" class="callout error row wrap" role="alert">
        <span class="grow">{{ asrStatus }}。{{ state.connected ? '文字连接正常。' : '' }}</span>
        <button v-if="state.mode === 'wechat'" :disabled="pending.has('reconnect')"
          @click="run('reconnect', {}, '已请求重新连接')">重连后重试</button>
      </div>
      <div class="row wrap filters">
        <Search v-model="query" label="搜索名称、类型或路径"/>
        <label class="check"><input v-model="missing" type="checkbox">只看缺失</label>
      </div>
      <p v-if="error" class="callout error" role="alert">{{ error }}</p>
      <div v-else-if="items.length" class="divided">
        <div v-for="file in items" :key="file.type + file.path" class="row item resource">
          <Folder/>
          <div class="grow">
            <strong>{{ file.type }}</strong>
            <small class="block">{{ file.name }}</small>
            <small v-if="file.kind === 'asr' && transcription.state !== 'failed'" class="block">{{ asrStatus }}</small>
            <small v-if="file.size" class="block">常用文件合计 {{ size(file.size) }}</small>
            <code class="muted">{{ file.path }}</code>
          </div>
          <span class="mark" :class="file.available ? 'active' : 'failed'">{{ file.available ? '齐全' : '缺失' }}</span>
        </div>
      </div>
      <p v-else-if="busy" role="status">正在检查本机资源…</p>
      <Empty v-else title="没有匹配的资源" hint="可检查资源目录或修改筛选条件。"/>
    </section>
    <div class="stack">
      <section class="panel padded stack">
        <h2>管理台头像</h2>
        <AvatarEditor/>
      </section>
      <section class="panel padded stack">
        <h2>资源目录</h2>
        <ConfigForm group="媒体"/>
      </section>
    </div>
  </div>
</template>
