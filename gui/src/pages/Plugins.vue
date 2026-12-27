<script setup lang="ts">
import { computed, ref, type Component } from 'vue'
import {
  AtSign, BookOpen, Brain, CalendarClock, ChevronRight, FileText, Globe, History, ImagePlus,
  MessageCircle, Mic, Music, PackagePlus, Puzzle, Repeat2, ScanEye, Snowflake, Sticker, Volume2, WholeWord,
} from '@lucide/vue'
import { useConsole } from '../console'
import { matches, pluginLabels } from '../format'
import type { Plugin } from '../api'
import Search from '../common/Search.vue'
import Empty from '../common/Empty.vue'
import PluginDetail from '../common/PluginDetail.vue'
import PluginInstall from '../common/PluginInstall.vue'

const { state, pending, run, offline, section } = useConsole()
const selected = ref(section.value)
const install = ref(false)
const query = ref('')
const filter = ref('全部状态')
const category = ref('')
const icons: Record<string, Component> = {
  mention_chat: AtSign, knowledge: BookOpen, idiom_chain: WholeWord, stickers: Sticker,
  proactive_chat: MessageCircle, chat_summary: FileText, web_search: Globe, image_generation: ImagePlus,
  vision: ScanEye, voice_reply: Volume2, song_request: Music, voice_recognition: Mic, cold_reply: Snowflake,
  memory_recall: History, memory_learning: Brain, scheduled_chat: CalendarClock, repeat: Repeat2,
}
const plugin = computed(() => state.value.plugins.find(p => p.name === selected.value))
const categories = computed(() => [...new Set(state.value.plugins.map(p => p.category))].filter(Boolean))
const summary = computed(() => {
  const all = state.value.plugins
  return all.filter(p => p.active).length + ' 个运行中，' + all.filter(p => p.enabled).length + ' 个已启用，共 ' + all.length + ' 个插件'
})
const filters: Record<string, (p: Plugin) => boolean> = {
  全部状态: () => true,
  运行中: p => p.active,
  已启用: p => p.enabled,
  正在停用: p => p.state === 'draining',
  已停用: p => !p.enabled && p.state !== 'draining',
  异常: p => !!(p.error || (p.enabled && p.missing.length) || p.scope_note || p.state === 'failed'),
  本地安装: p => p.source === 'local',
}
const plugins = computed(() => state.value.plugins.filter(p => (!category.value || p.category === category.value)
  && filters[filter.value]!(p) && matches(query.value, p.title, p.name, p.category, p.description)))

async function toggle(item: Plugin) {
  await run('plugin', {
    name: item.name, op: item.enabled ? 'disable' : 'enable', revision: state.value.revision,
  }, item.title + (item.enabled ? '已停用' : '已启用'))
}
</script>

<template>
  <div class="row wrap between">
    <p>{{ summary }}</p>
    <button class="primary" :disabled="pending.has('install')" @click="install = true"><PackagePlus/>安装插件</button>
  </div>
  <div class="row wrap filters">
    <Search v-model="query" label="搜索名称或功能"/>
    <select v-model="category" aria-label="插件分类">
      <option value="">全部分类</option>
      <option v-for="name in categories" :key="name" :value="name">{{ name }}</option>
    </select>
    <select v-model="filter" aria-label="插件状态">
      <option v-for="(_, key) in filters" :key="key" :value="key">{{ key }}</option>
    </select>
  </div>
  <section class="plugin-catalog">
    <div v-if="plugins.length" class="divided">
      <div v-for="item in plugins" :key="item.name" class="plugin-item row">
        <button class="plugin-link grow" @click="selected = item.name">
          <span class="initial" :class="{local: item.source === 'local'}">
            <component :is="icons[item.name] || Puzzle"/>
          </span>
          <span class="plugin-copy grow">
            <span class="row wrap">
              <strong>{{ item.title }}</strong>
              <small>{{ item.category }}{{ item.source === 'local' && item.category !== '本地' ? ' · 本地' : '' }}</small>
            </span>
            <small class="plugin-description" :title="item.description">{{ item.description }}</small>
            <small v-if="item.error" class="negative block">{{ item.error }}</small>
            <small v-else-if="item.missing.length" class="block" :class="{negative: item.enabled}">
              {{ item.enabled ? '缺少 ' : '启用前需要 ' }}{{ item.missing.join('、') }}
            </small>
            <small v-else-if="item.scope_note" class="negative block">{{ item.scope_note }}</small>
          </span>
          <span v-if="item.enabled && !item.error && !item.effective_rooms?.length && item.scope_note" class="mark disabled">暂无可用群</span>
          <span v-else class="mark" :class="item.state">{{ pluginLabels[item.state] }}</span>
          <ChevronRight/>
        </button>
        <input type="checkbox" role="switch" class="toggle" :aria-label="'启用' + item.title" :checked="item.enabled"
          :disabled="item.state === 'draining' || pending.has('plugin') || pending.has('install') || !!offline" @click.prevent="toggle(item)">
      </div>
    </div>
    <Empty v-else title="没有匹配的插件" hint="可以更换筛选条件，或从本机目录安装插件。"/>
  </section>
  <PluginDetail v-if="plugin" :key="plugin.name" :plugin="plugin" @close="selected = ''" @toggle="toggle(plugin!)"/>
  <PluginInstall v-if="install" @close="install = false"/>
</template>
