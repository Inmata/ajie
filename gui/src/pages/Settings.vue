<script setup lang="ts">
import { computed } from 'vue'
import { ArrowUpRight, Archive, RotateCcw } from '@lucide/vue'
import type { Field } from '../api'
import { themes, useConsole, type Route } from '../console'
import { size, stamp } from '../format'
import ConfigForm from '../common/ConfigForm.vue'
import SettingHistory from '../common/SettingHistory.vue'
import Empty from '../common/Empty.vue'

const {state, section, go, theme, pending, ask, run} = useConsole()
const destinations: Record<string, Route> = {模型: 'models', 人格: 'persona', 媒体: 'media', 群公告: 'announcements'}
const categories = computed(() => [...new Set(state.value.fields.map(f => f.group || '系统'))])
const tabs = computed(() => ['外观', ...categories.value.filter(k => !destinations[k]), '修改记录', '备份与恢复'])
const tab = computed(() => tabs.value.includes(section.value) ? section.value : '外观')

function sectionTitle(field: Field) {
  const [group, key] = field.key.split('.')
  switch (group) {
    case 'wechat': return ['account', 'owner'].includes(key!) ? '账号和权限' : '客户端连接'
    case 'maintenance': return '私聊管理'
    case 'members': return '历史记录'
    case 'text_send_delay': return '发送节奏'
    case 'memory':
      if (key === 'seed_file') return '本机知识'
      return key?.startsWith('persona_') ? '群人格补充' : '学习进度'
    case 'hourly_chat':
      if (key === 'enabled' || key?.endsWith('_hour')) return '允许发言的时段'
      if (key?.startsWith('active_')) return '白天频率'
      if (key?.startsWith('evening_')) return '晚间频率'
      if (['daily_limit','cooldown_minutes','stale_candidate_minutes'].includes(key!)) return '发言次数与冷却'
      return '群聊活跃度与取材'
    case 'logs': return ['level','retention_days'].includes(key!) ? '本机日志' : '回复追踪与原文'
    default: return ''
  }
}

async function restore(id: string) {
  if (state.value.running || !await ask({
    title: '从备份恢复？', body: '恢复会替换当前配置和数据。回复追踪的原文、冻结样本、待办和微信实收记录不在备份中，恢复后会清除。请确认要使用的备份。\n' + id,
    ok: '恢复备份', danger: true,
  })) return
  await run('restore', {id}, '已从备份恢复')
}
</script>

<template>
  <div class="split settings-grid">
    <aside class="panel padded stack pin">
      <div class="vertical-tabs" aria-label="设置分类">
        <button v-for="name in tabs" :key="name" :aria-pressed="tab === name"
          @click="go('settings', name)">{{ name }}</button>
      </div>
      <div class="vertical-tabs sublinks">
        <button v-for="(target, name) in destinations" :key="name" @click="go(target)">
          {{ name }}设置<ArrowUpRight/>
        </button>
      </div>
    </aside>
    <section class="panel padded stack">
      <template v-if="tab === '外观'">
        <div class="row between wrap">
          <h2>外观</h2>
          <button v-if="!state.running" class="link" @click="go('setup')">重新打开初次设置<ArrowUpRight/></button>
        </div>
        <div class="theme-options">
          <button v-for="(label, key) in themes" :key="key" :aria-pressed="theme === key"
            :disabled="pending.has('theme')" @click="theme !== key && run('theme', {theme: key})">
            <span class="theme-sample" :class="key"><span/></span>{{ label }}
          </button>
        </div>
        <small>只在本机生效。跟随系统会自动适应桌面的深浅色设置。</small>
        <h3>本机信息</h3>
        <dl class="facts">
          <dt>版本</dt><dd>{{ state.version }}</dd>
          <dt>数据目录</dt><dd><code>{{ state.data_dir }}</code></dd>
        </dl>
      </template>
      <SettingHistory v-else-if="tab === '修改记录'"/>
      <template v-else-if="tab === '备份与恢复'">
        <h2>{{ tab }}</h2>
        <p>备份包含设置、聊天与记忆库、头像、插件及其数据。音色模型、参考照片和曲库需另行保管。</p>
        <div class="row wrap">
          <button class="primary" :disabled="pending.has('backup')" @click="run('backup', {}, '已创建本机备份')">
            <Archive/>创建备份
          </button>
        </div>
        <p v-if="state.running">请先在运行概览停止服务，再恢复备份。</p>
        <small>数据目录　<code>{{ state.data_dir }}</code></small>
        <div v-if="state.backups.length" class="divided">
          <div v-for="file in state.backups" :key="file.id" class="row item wrap">
            <div class="grow">
              <strong>{{ stamp(file.time, true) }} · {{ size(file.size) }}</strong>
              <small class="block">{{ file.id }}</small>
            </div>
            <button :disabled="state.running || pending.has('restore')" @click="restore(file.id)">
              <RotateCcw/>恢复
            </button>
          </div>
        </div>
        <Empty v-else title="还没有本机备份"/>
      </template>
      <template v-else>
        <h2>{{ tab }}设置</h2>
        <div v-if="tab === '定时' || tab === '记忆'" class="stack compact">
          <div v-if="!state.config['members.history_enabled'] || state.config['members.daily_clear']" class="callout row wrap">
            <span class="grow">启用{{ tab === '定时' ? '定时聊天' : '后台学习' }}需要保存聊天记录，并关闭每天清空。</span>
            <button class="link" @click="go('settings', '聊天')">调整聊天记录<ArrowUpRight/></button>
          </div>
          <button class="link" style="align-self:flex-start" @click="go('plugins', tab === '定时' ? 'scheduled_chat' : 'memory_learning')">
            查看插件和适用群聊<ArrowUpRight/>
          </button>
        </div>
        <ConfigForm :key="tab" :group="tab" :bucket="sectionTitle"/>
      </template>
    </section>
  </div>
</template>
