<script setup lang="ts">
import { computed } from 'vue'
import type { TaskDetail } from '../api'
import { duration, number } from '../format'
import UsageCounts from './UsageCounts.vue'

const props = defineProps<{detail: TaskDetail}>()
const toolCalls = computed(() => props.detail.tools?.filter(t => !t.cached).length)
const tokens = (n: number | null) => n == null ? '未知' : number(n)
const elapsed = (ms: number | null) => ms == null ? '用时未知' : duration(ms)
</script>

<template>
  <p v-if="detail.truncated || detail.incomplete" class="callout">
    当前记录不完整，下方只统计已读取的步骤。
  </p>
  <p v-else-if="detail.pending_write" class="callout">部分记录正在写入，稍后刷新可查看最新步骤。</p>
  <section v-if="detail.timing?.length" class="stack compact">
    <h3>首答耗时分段</h3>
    <dl class="times">
      <div v-for="step in detail.timing" :key="step.name">
        <dt>{{ step.name }}</dt>
        <dd>{{ number(step.duration_ms) }} 毫秒</dd>
        <div aria-hidden="true">
          <span :style="{width: 100 * step.duration_ms / detail.task.first_answer_ms! + '%'}"></span>
        </div>
      </div>
    </dl>
    <small>同一时段只计一次。没有起止记录的时间列为未定位。</small>
  </section>

  <section class="stack compact">
    <h3>模型调用{{ detail.models?.length ? ' · ' + detail.models.length + ' 次尝试' : '' }}</h3>
    <template v-if="detail.models?.length">
      <UsageCounts :usage="detail.usage" :attempts="detail.models.length"/>
      <ol class="divided">
        <li v-for="(call, i) in detail.models" :key="i">
          <div class="row between wrap">
            <strong>{{ i + 1 }} · {{ call.purpose }}</strong>
            <small>{{ call.time.slice(11, 23) }} · {{ elapsed(call.duration_ms) }}</small>
          </div>
          <p>{{ call.actual || '实际模型未知' }} · {{ call.status }}</p>
          <small v-if="call.requested && call.requested !== call.actual">请求模型 {{ call.requested }}</small>
          <small>输入 {{ tokens(call.input_tokens) }} · 输出 {{ tokens(call.output_tokens) }} ·
            读取缓存 {{ tokens(call.cache_read_tokens) }} · 写入缓存 {{ tokens(call.cache_write_tokens) }}</small>
        </li>
      </ol>
    </template>
    <small v-else>暂无模型调用记录。</small>
  </section>

  <section class="stack compact">
    <h3>工具调用{{ toolCalls ? ' · ' + toolCalls + ' 次尝试' : '' }}</h3>
    <ol v-if="detail.tools?.length" class="divided">
      <li v-for="(tool, i) in detail.tools" :key="i">
        <div class="row between wrap">
          <strong>{{ tool.name }} · {{ tool.result }}</strong>
          <small>{{ tool.time.slice(11, 23) }}<template v-if="!tool.cached"> · {{ elapsed(tool.duration_ms) }}</template></small>
        </div>
      </li>
    </ol>
    <small v-else>暂无工具调用记录。</small>
  </section>
</template>

<style scoped>
.times { display: grid; gap: 7px; font-size: 13px; }
.times > div { display: grid; grid-template-columns: minmax(85px, auto) 1fr auto; align-items: center; gap: 12px; }
.times dd { grid-column: 3; font-variant-numeric: tabular-nums; }
.times div[aria-hidden] { grid-area: 1 / 2; background: var(--hair); border-radius: 3px; }
.times span { display: block; height: 6px; border-radius: 3px; background: var(--brand); }
ol { list-style: none; padding: 0; }
li { padding-block: 9px; overflow-wrap: anywhere; }
li small { display: block; font-variant-numeric: tabular-nums; }
li p { margin-block: 4px; }
</style>
