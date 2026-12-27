<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RefreshCw } from '@lucide/vue'
import type { SettingChange, SettingRecord } from '../api'
import { useConsole, useResult } from '../console'
import { matches } from '../format'
import Empty from './Empty.vue'
import Search from './Search.vue'

const {state, post} = useConsole()
const {result, busy, error, load} = useResult<SettingRecord[]>()
const query = ref('')
const labels: Record<string, string> = {
  groups: '群聊设置', persona_presets: '人格预设', enabled: '启用状态',
  sender_scope: '可用成员', sender_ids: '成员名单',
  include_rooms: '限定群聊', exclude_rooms: '排除群聊', room_overrides: '分群参数',
}

function describe(change: SettingChange) {
  const {plugin, key} = change
  const entry = plugin ? state.value.plugins.find(p => p.name === plugin) : undefined
  const field = (plugin ? entry?.fields : state.value.fields)?.find(f => f.key === key)
  return {group: entry?.title || plugin || field?.group || '本机', name: field?.label || labels[key] || key, ...change}
}

function show(value: SettingChange['before']) {
  if (value == null) return '默认值'
  return typeof value === 'boolean' ? (value ? '开启' : '关闭') : value
}

const visible = computed(() => (result.value || []).map(row => ({
  time: row.time.slice(0, 19).replace('T', ' '),
  items: row.items.map(describe).filter(item => matches(query.value, item.name, item.group, item.key, item.plugin || '')),
})).filter(row => row.items.length))

function refresh() {
  return load(async () => (await post('settings_history', {})).records)
}
watch(() => state.value.revision, refresh, {immediate: true})
</script>

<template>
  <div class="row between wrap">
    <h2>修改记录</h2>
    <button :disabled="busy" @click="refresh"><RefreshCw/>刷新记录</button>
  </div>
  <p>按本机时间显示保留期内最近 100 次写入。只记录开关、部分数值和固定选项的变化。密钥、文本和群聊信息只记改了哪一项。</p>
  <Search v-model="query" label="查找设置项或插件"/>
  <p v-if="error" role="alert" class="negative">{{ error }}</p>
  <p v-else-if="busy && !result">正在读取修改记录</p>
  <Empty v-else-if="!visible.length" :title="query ? '没有匹配的设置项' : '还没有设置变动'"/>
  <div v-else class="divided">
    <section v-for="(row, index) in visible" :key="index" class="history-write">
      <h3>{{ row.time }}</h3>
      <div v-for="(item, i) in row.items" :key="i" class="row between wrap">
        <div class="row wrap"><small>{{ item.group }}</small><span>{{ item.name }}</span></div>
        <span v-if="item.before !== undefined" class="change-values">{{ show(item.before) }} → {{ show(item.after) }}</span>
        <small v-else>已修改</small>
      </div>
    </section>
  </div>
</template>

<style scoped>
.history-write { display: grid; min-width: 0; gap: 12px; padding-block: 20px; overflow-wrap: anywhere; }
.history-write h3 { color: var(--muted); font-size: 13px; font-weight: 500; }
.history-write .row { row-gap: 4px; }
.change-values { font-variant-numeric: tabular-nums; font-weight: 550; }
</style>
