<script setup lang="ts">
import type { TokenKind, Usage } from '../api'
import { number } from '../format'

defineProps<{usage: Usage; attempts: number}>()
const labels: Record<TokenKind, string> = {
  input_tokens: '输入', output_tokens: '输出', cache_read_tokens: '读取缓存', cache_write_tokens: '写入缓存',
}
</script>

<template>
  <dl class="usage" aria-label="模型报告的词元数">
    <div v-for="(label, key) in labels" :key="key">
      <dt>{{ label }}</dt>
      <dd>{{ usage[key] ? number(usage[key].tokens) : '未知' }}</dd>
      <small v-if="usage[key] && usage[key].reports < attempts">{{ usage[key].reports }}/{{ attempts }} 次上报</small>
    </div>
  </dl>
</template>

<style scoped>
.usage {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(105px, 100%), 1fr));
  gap: 12px;
  font-variant-numeric: tabular-nums;
}
dt, small { color: var(--muted); font-size: 12px; }
dd { font-size: 19px; font-weight: 600; overflow-wrap: anywhere; }
</style>
