<script setup lang="ts">
import { computed } from 'vue'
import { duration } from '../format'
import type { ReviewTurn, Side } from '../review'

const props = defineProps<{side: Side; turn: ReviewTurn}>()
const measurement = computed(() => props.turn.measurement)
const labels: Record<string, string> = {
  answer: '实际答复', progress: '进度提示', tool: '工具记录', status: '状态说明', silence: '未回复',
  image: '图片', audio: '音频', voice: '语音', media: '媒体', text: '文字', received: '接收记录',
  submitted: '发送确认', receipt: '回执', trace: '处理记录', model: '模型调用', failure: '失败',
  cancelled: '已取消', end: '任务结束', state: '状态', text_compare: '正文对照', ok: '成功',
  failed: '失败', success: '成功', missing: '缺失', offline: '隔离回放', history: '后台记录',
  wechat: '微信', passed: '通过', blocked: '受阻', no_answer: '没有答复', progress_only: '仅有进度',
  receipt_unknown: '回执不明', evidence_gap: '证据缺失', backend_only: '仅后台确认',
  identical: '相同', split_only: '仅分段变化', layout_only: '仅检出排版变化',
  content_changed: '正文变化', missing_evidence: '缺少完整正文', matched: '相符',
  missing_or_short: '缺失或变短', changed: '有变化', unknown: '待核实', source_text: '完整正文',
  numbers: '数字', operators: '运算符', tail: '尾句', meaning: '语义', insert: '添加', delete: '删除', replace: '替换',
}
const describe = (key: string) => labels[key] || key
const grade = (value?: boolean | null) => value == null ? '待核实' : value ? '相同' : '不同'
</script>

<template>
  <article class="review-answer stack compact" :aria-label="side + ' 侧答复'">
    <h3>{{ side }}</h3>
    <p v-if="!turn.events.length" class="muted">本轮未提供答复事件</p>
    <section v-for="(event, index) in turn.events" :key="index" class="review-event">
      <div class="row wrap">
        <strong>{{ describe(event.kind) }}</strong>
        <small v-if="event.stage">{{ event.stage }}</small>
        <small v-if="event.purpose">{{ describe(event.purpose) }}</small>
        <small v-if="event.medium">{{ describe(event.medium) }}</small>
        <small v-if="event.status">{{ describe(event.status) }}</small>
        <small v-if="event.at_ms != null">入站后 {{ duration(event.at_ms) }}</small>
        <small v-if="event.duration_ms != null">用时 {{ duration(event.duration_ms) }}</small>
        <small v-if="event.verified != null">{{ event.verified ? '已核实' : '待核实' }}</small>
      </div>
      <p v-if="event.text" class="preserve">{{ event.text }}</p>
      <div v-if="event.comparison" class="stack compact">
        <small>{{ event.ref }}　{{ describe(event.comparison.category) }}</small>
        <dl class="facts">
          <dt>原回放</dt><dd>{{ grade(event.comparison.text_matches_fixture) }}</dd>
          <dt>逐字比较</dt><dd>{{ grade(event.comparison.strict_match) }}</dd>
          <dt>数字</dt><dd>{{ grade(event.comparison.numbers_match) }}</dd>
          <dt>运算符</dt><dd>{{ grade(event.comparison.operators_match) }}</dd>
          <dt>尾句</dt><dd>{{ describe(event.comparison.tail) }}</dd>
        </dl>
        <small v-if="event.comparison.review?.length">待复核　{{ event.comparison.review.map(describe).join('、') }}</small>
        <details v-if="event.comparison.changes?.length">
          <summary>差异位置 · {{ event.comparison.changes.length }} 处</summary>
          <ul>
            <li v-for="(item, i) in event.comparison.changes" :key="i">
              {{ describe(item.op) }}　原第 {{ item.reference.part }} 段第 {{ item.reference.char }} 字起 {{ item.reference.length }} 字，
              现第 {{ item.actual.part }} 段第 {{ item.actual.char }} 字起 {{ item.actual.length }} 字
            </li>
          </ul>
        </details>
      </div>
    </section>
    <div v-if="turn.evidence.length" class="row wrap">
      <small>依据</small>
      <small v-for="(proof, i) in turn.evidence" :key="i">{{ describe(proof.kind) }} {{ proof.ref }}</small>
    </div>
    <details v-if="measurement">
      <summary>计时与交付记录</summary>
      <dl class="facts">
        <dt>来源</dt><dd>{{ describe(measurement.source || 'unknown') }}</dd>
        <dt>交付状态</dt><dd>{{ describe(measurement.state || 'unknown') }}</dd>
        <dt>进度提示</dt><dd>{{ duration(measurement.first_progress_ms) }}</dd>
        <dt>后台首答确认</dt><dd>{{ duration(measurement.first_backend_answer_ms) }}</dd>
        <dt>接收首答</dt><dd>{{ duration(measurement.first_answer_ms) }}</dd>
        <dt>最后答复</dt><dd>{{ duration(measurement.final_answer_ms) }}</dd>
        <dt>收到答复</dt><dd>{{ measurement.confirmed_answers ?? '—' }}</dd>
        <dt>回执不明</dt><dd>{{ measurement.unknown_receipts ?? '—' }}</dd>
      </dl>
      <small v-if="measurement.gaps?.length">缺项　{{ measurement.gaps.join('、') }}</small>
    </details>
  </article>
</template>
