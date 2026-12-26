<script setup lang="ts">
import { ArrowRight, Box, ChevronRight, CircleAlert, MessageCircle, MessagesSquare, UsersRound } from '@lucide/vue'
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
  if (!bot.configured) return '完成初次设置后，就能在这里启动服务。'
  if (bot.running && bot.started_at) return '启动于 ' + stamp(bot.started_at, true) + ' · ' + (bot.mode === 'wechat' ? '微信模式' : '离线模式')
  if (!groups.value.length) return '当前没有启用的群，启动后也不会接收群消息。'
  if (!bot.account && bot.mode === 'wechat') return '启动前，请先确认微信账号与管理权限。'
  return '已启用 ' + groups.value.length + ' 个群 · ' + (bot.mode === 'wechat' ? '微信模式' : '离线模式')
})
</script>

<template>
  <div class="hero">
    <div class="hero-copy stack">
      <div class="row wrap">
        <span class="mark" :class="status.kind">{{ status.label }}</span>
        <span v-if="state.account" class="muted ellipsis">{{ state.account }}</span>
      </div>
      <div>
        <h2>{{ name }}</h2>
        <p>{{ subtitle }}</p>
      </div>
      <div class="row wrap">
        <RuntimeControls/>
        <button class="quiet" @click="go('persona')"><MessageCircle/>试聊</button>
      </div>
    </div>
    <button class="orbit" aria-label="编辑人格与头像" @click="go('persona')">
      <span class="echo echo-a"/><span class="echo echo-b"/><span class="echo echo-c"/>
      <Portrait/>
    </button>
  </div>
  <div v-if="state.error" class="callout error row wrap">
    <CircleAlert/><span class="grow">{{ state.error }}</span>
    <button class="link" @click="go('tasks', '日志')">查看日志<ChevronRight/></button>
  </div>
  <div class="home-links">
    <button @click="go('rooms')">
      <UsersRound/><span class="grow">启用群聊</span><strong>{{ groups.length }} / {{ state.groups.length }}</strong><ChevronRight/>
    </button>
    <button @click="go('plugins')">
      <Box/><span class="grow">运行插件</span>
      <span v-if="issues.length" class="negative">{{ issues.length }} 项异常</span>
      <strong v-else>{{ active.length }} / {{ state.plugins.length }}</strong><ChevronRight/>
    </button>
    <button @click="go('models')">
      <MessagesSquare/><span>模型</span><strong class="ellipsis">{{ state.config['llm.model'] || '未配置' }}</strong><ChevronRight/>
    </button>
  </div>
  <div class="split home-grid">
    <section class="panel padded stack">
      <h2>今日收发</h2>
      <div v-if="metrics.notice" class="stack">
        <div class="callout">{{ metrics.notice }}</div>
        <p>暂无可靠的收发统计与首答耗时。启用任务记录后，新消息会加入统计。</p>
        <div><button @click="go('settings', '日志')">查看日志设置<ChevronRight/></button></div>
      </div>
      <template v-else>
        <dl class="numbers">
          <div><dt>收到消息</dt><dd>{{ number(metrics.messages) }}</dd></div>
          <div><dt>实际回复</dt><dd>{{ number(metrics.replies) }}</dd></div>
          <div>
            <dt>{{ metrics.usage_missing && metrics.tokens != null ? '已报告部分用量' : '模型用量' }}</dt>
            <dd v-if="metrics.tokens != null">{{ number(metrics.tokens) }} <small>词元</small></dd>
            <dd v-else>未知</dd>
          </div>
          <div><dt>首答中位数</dt><dd>{{ metrics.p50_ms == null ? '暂无样本' : duration(metrics.p50_ms) }}</dd></div>
        </dl>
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
          <small>{{ metrics.source }}。进度提示和收件方微信收到时间另计。</small>
        </div>
        <Trend/>
      </template>
    </section>
    <section class="panel padded stack">
      <div class="row between">
        <h2>最近任务</h2>
        <button class="link" @click="go('tasks')">全部任务<ArrowRight/></button>
      </div>
      <TaskList :items="state.tasks.slice(0, 5)" compact/>
    </section>
  </div>
</template>
