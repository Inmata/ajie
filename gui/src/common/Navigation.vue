<script setup lang="ts">
import {
  Boxes, Brain, ChartNoAxesCombined, Images, Layers, MessageSquareHeart, Megaphone,
  Route as RouteIcon, Settings2, SlidersHorizontal, UsersRound, Vote, Waypoints,
} from '@lucide/vue'
import { computed } from 'vue'
import { titles, useConsole, type Route } from '../console'

const { state, route, go } = useConsole()
const emit = defineEmits<{selected: []}>()
const sections = [
  ['工作区', [['home', Layers], ['rooms', UsersRound], ['announcements', Megaphone], ['tasks', ChartNoAxesCombined], ['trace', RouteIcon]]],
  ['对话能力', [['persona', MessageSquareHeart], ['models', Waypoints], ['plugins', Boxes]]],
  ['数据与偏好', [['memory', Brain], ['media', Images], ['review', Vote], ['settings', Settings2]]],
] as const
const issues = computed(() => state.value.plugins.filter(item => item.enabled && (item.error || item.missing.length)).length)

async function select(item: Route) {
  if (route.value === item || await go(item)) emit('selected')
}
</script>

<template>
  <nav aria-label="主导航">
    <button v-if="!state.configured && !state.running" :aria-current="route === 'setup' ? 'page' : undefined" @click="select('setup')">
      <SlidersHorizontal/>初次设置
    </button>
    <div v-for="[title, pages] in sections" :key="title" class="nav-group">
      <div class="nav-section">{{ title }}</div>
      <button v-for="[page, Icon] in pages" :key="page" :aria-current="route === page ? 'page' : undefined"
        @click="select(page)">
        <component :is="Icon"/>{{ titles[page] }}
        <span v-if="page === 'plugins' && issues" class="badge failed">{{ issues }}</span>
      </button>
    </div>
  </nav>
</template>
