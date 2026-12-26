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

const {state, post} = useConsole()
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
            <small v-if="file.size" class="block">常用文件合计 {{ size(file.size) }}</small>
            <code class="muted">{{ file.path }}</code>
          </div>
          <span class="mark" :class="file.available ? 'active' : 'failed'">{{ file.available ? '可用' : '缺失' }}</span>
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
