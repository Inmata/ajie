<script setup lang="ts">
import { computed } from 'vue'
import { ArrowUpRight, Archive, RotateCcw } from '@lucide/vue'
import { themes, useConsole, type Route } from '../console'
import { size, stamp } from '../format'
import ConfigForm from '../common/ConfigForm.vue'
import SettingHistory from '../common/SettingHistory.vue'
import Migrate from '../common/Migrate.vue'
import Empty from '../common/Empty.vue'

const {state, section, go, theme, pending, ask, run} = useConsole()
const destinations: Record<string, Route> = {模型: 'models', 人格: 'persona', 媒体: 'media'}
const categories = computed(() => [...new Set(state.value.fields.map(f => f.group || '系统'))])
const tabs = computed(() => ['外观', ...categories.value.filter(k => !destinations[k]), '修改记录', '备份与迁移'])
const tab = computed(() => tabs.value.includes(section.value) ? section.value : '外观')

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
        <h2>外观</h2>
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
      <template v-else-if="tab === '备份与迁移'">
        <h2>{{ tab }}</h2>
        <p>备份包含配置、数据库、头像、插件及其数据和迁移历史。模型、曲库等外部媒体只保留原路径。</p>
        <div class="row wrap">
          <button class="primary" :disabled="pending.has('backup')" @click="run('backup', {}, '已创建本机备份')">
            <Archive/>创建备份
          </button>
          <Migrate/>
        </div>
        <p v-if="state.running">请先在运行概览停止服务，再恢复备份或应用导入。</p>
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
        <ConfigForm :key="tab" :group="tab"/>
      </template>
    </section>
  </div>
</template>
