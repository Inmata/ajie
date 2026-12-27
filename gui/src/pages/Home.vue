<script setup lang="ts">
import { ArrowRight, ChevronRight, CircleAlert, MessageCircle } from '@lucide/vue'
import { computed } from 'vue'
import { useConsole } from '../console'
import { duration, number, runtime, stamp } from '../format'
import Trend from '../common/Trend.vue'
import Portrait from '../common/Portrait.vue'
import RuntimeControls from '../common/RuntimeControls.vue'
import TaskList from '../common/TaskList.vue'

const { state, go } = useConsole()
const name = computed(() => state.value.config['persona.name'] || 'A 姐')
const metrics = computed(() => state.value.metrics)
const status = computed(() => runtime(state.value))
const groups = computed(() => state.value.groups.filter(room => room.enabled))
const active = computed(() => state.value.plugins.filter(plugin => plugin.active))
const issues = computed(() => state.value.plugins.filter(p => p.enabled && (p.error || p.missing.length)))
const subtitle = computed(() => {
  const bot = state.value
  if (bot.cleanup_pending) return '先完成上次停止，再启动服务。'
  if (!bot.configured) return '完成初次设置后，就能在这里启动服务。'
  if (bot.running && bot.started_at) return '启动于 ' + stamp(bot.started_at, true) + ' · ' + (bot.mode === 'wechat' ? '微信模式' : '离线模式')
  if (!groups.value.length) return '启动前，请先到「群与成员」启用至少一个群。'
  if (!bot.account && bot.mode === 'wechat') return '启动前，请先确认微信账号与管理权限。'
  return bot.mode === 'wechat' ? '启动后接收已选群聊的消息' : '离线模式下不会收发微信消息'
})
</script>

<template>
  <div class="profile-row">
    <button class="profile-photo" aria-label="编辑人格与头像" @click="go('persona')">
      <Portrait/>
    </button>
    <div class="profile-copy">
      <div class="row wrap">
        <h2>{{ name }}</h2>
        <span class="mark" :class="status.kind">{{ status.label }}</span>
      </div>
      <p>{{ subtitle }}</p>
    </div>
    <div class="row wrap profile-actions">
      <button @click="go('persona')"><MessageCircle/>试聊</button>
      <RuntimeControls/>
    </div>
  </div>
  <div v-if="state.error" class="callout error row wrap">
    <CircleAlert/><span class="grow">{{ state.error }}</span>
    <button class="link" @click="go('tasks', '日志')">查看日志<ChevronRight/></button>
  </div>
  <section class="home-links" aria-label="服务配置">
    <button @click="go('rooms')">
      <span>启用群聊<ChevronRight/></span>
      <strong>{{ groups.length }} <small>/ {{ state.groups.length }}</small></strong>
    </button>
    <button @click="go('plugins')">
      <span>{{ state.running ? '运行插件' : '启用插件' }}<ChevronRight/></span>
      <strong v-if="issues.length" class="negative">{{ issues.length }} 项异常</strong>
      <strong v-else>{{ state.running ? active.length : state.plugins.filter(p => p.enabled).length }} <small>/ {{ state.plugins.length }}</small></strong>
    </button>
    <button @click="go('models')">
      <span>对话模型<ChevronRight/></span>
      <strong class="ellipsis" :title="String(state.config['llm.model'] || '')">{{ state.config['llm.model'] || '未配置' }}</strong>
    </button>
  </section>
  <div class="split home-grid">
    <section class="stack">
      <div class="row between">
        <h2>今日收发</h2>
        <small>本机统计</small>
      </div>
      <div v-if="metrics.notice" class="stack">
        <div class="callout">{{ metrics.notice }}</div>
        <p>暂无可靠的收发统计与首答耗时。启用任务记录后，新消息会加入统计。</p>
        <div><button @click="go('settings', '日志')">查看日志设置<ChevronRight/></button></div>
      </div>
      <template v-else>
        <div v-if="metrics.incomplete" class="callout">本次统计涉及的运行记录可能不全，数据只包含已保存的部分。</div>
        <dl class="numbers">
          <div><dt>收到消息</dt><dd>{{ number(metrics.messages) }}</dd></div>
          <div><dt>实际回复</dt><dd>{{ number(metrics.replies) }}</dd></div>
          <div>
            <dt>{{ metrics.usage_missing && metrics.tokens != null ? '已报告部分用量' : '模型用量' }}</dt>
            <dd v-if="metrics.tokens != null">{{ number(metrics.tokens) }} <small>词元</small></dd>
            <dd v-else><small>未知</small></dd>
          </div>
          <div><dt>首答中位数</dt><dd v-if="metrics.p50_ms != null">{{ duration(metrics.p50_ms) }}</dd><dd v-else><small>暂无样本</small></dd></div>
        </dl>
        <Trend/>
        <details class="metric-notes">
          <summary>首答与用量统计说明</summary>
          <div class="stack compact">
            <small>已配对 {{ metrics.paired }} 条 · 未配对 {{ metrics.unpaired }} 条 · 进度提示 {{ metrics.progress }} 条</small>
            <small v-if="metrics.p95_ms != null">95% 的可计时首答用时在 {{ duration(metrics.p95_ms) }} 以内。</small>
            <small v-if="metrics.coarse">{{ metrics.coarse }} 条旧记录缺少艾特标记，未计入配对。</small>
            <small v-if="metrics.partial || metrics.status || metrics.repeat">
              部分交付 {{ metrics.partial }} 次 · 状态说明 {{ metrics.status }} 条 · 自动加一 {{ metrics.repeat }} 条
            </small>
            <small v-if="metrics.unknown || metrics.untimed || metrics.usage_missing">
              待核对 {{ metrics.unknown }} 条 · 缺耗时 {{ metrics.untimed }} 条 · 缺用量 {{ metrics.usage_missing }} 次
            </small>
            <small>{{ metrics.source }}。首答不含进度提示，收件方微信收到的时间另计。</small>
          </div>
        </details>
      </template>
    </section>
    <section class="stack">
      <div class="row between">
        <h2>最近任务</h2>
        <button class="link" @click="go('tasks')">全部任务<ArrowRight/></button>
      </div>
      <TaskList :items="state.tasks.slice(0, 5)" compact/>
    </section>
  </div>
</template>
