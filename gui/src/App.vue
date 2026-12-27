<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import {
  ChevronRight, CircleAlert, LaptopMinimal, Menu, Moon, RefreshCw, Sun,
  Unplug, WifiOff,
} from '@lucide/vue'
import { provideConsole, themes, titles } from './console'
import { runtime } from './format'
import Navigation from './common/Navigation.vue'
import Notice from './common/Notice.vue'
import RuntimeControls from './common/RuntimeControls.vue'
import Sheet from './common/Sheet.vue'
import Setup from './pages/Setup.vue'
import Home from './pages/Home.vue'
import Announcements from './pages/Announcements.vue'
import Rooms from './pages/Rooms.vue'
import Persona from './pages/Persona.vue'
import Models from './pages/Models.vue'
import Plugins from './pages/Plugins.vue'
import Memory from './pages/Memory.vue'
import Media from './pages/Media.vue'
import Tasks from './pages/Tasks.vue'
import Trace from './pages/Trace.vue'
import Review from './pages/Review.vue'
import Settings from './pages/Settings.vue'

const pages = { setup: Setup, home: Home, rooms: Rooms, announcements: Announcements, persona: Persona, models: Models,
  plugins: Plugins, memory: Memory, media: Media, tasks: Tasks, trace: Trace, review: Review, settings: Settings }
const logo = '/ajie.svg'
const {
  state, refreshing, refresh, question, answer, route, go, theme, pending, run, offline, modalCount,
} = provideConsole()
const status = computed(() => runtime(state.value))
const mobile = ref(false)
const main = ref<HTMLElement>()
const nextTheme = computed(() => ({system: 'light', light: 'dark', dark: 'system'} as const)[theme.value])
watch(route, async page => {
  document.title = titles[page] + ' · A 姐管理台'
  await nextTick()
  main.value?.scrollTo({top: 0})
  main.value?.focus({preventScroll: true})
})
</script>

<template>
  <div v-if="!state" class="connect">
    <img :src="logo" width="54" height="54" alt="A 姐">
    <h1>{{ offline ? '管理台未连接' : '正在连接本机服务' }}</h1>
    <template v-if="offline">
      <p role="alert">{{ offline }}</p>
      <button :disabled="refreshing" @click="refresh"><RefreshCw :class="{spin: refreshing}"/>重新连接</button>
    </template>
  </div>
  <div v-else class="workspace" :class="{guided: route === 'setup'}">
    <a href="#content" class="skip" @click.prevent="main?.focus()">跳到主内容</a>
    <aside v-if="route !== 'setup'" class="sidebar">
      <button class="brand" aria-label="A 姐管理台首页" @click="go('home')">
        <img :src="logo" alt="" width="34" height="34">
        <strong>A 姐</strong><span>管理台</span>
      </button>
      <Navigation/>
      <div class="side-info">
        <span class="mark" :class="offline ? 'failed' : status.kind">{{ offline ? '服务离线' : status.label }}</span>
        <small>本机 · {{ state.version }}</small>
      </div>
    </aside>
    <div class="work">
      <header v-if="route !== 'setup'" class="topbar row between">
        <div class="row">
          <button class="icon menu" aria-label="打开导航" @click="mobile = true"><Menu/></button>
          <h1>{{ titles[route] }}</h1>
        </div>
        <div class="row tools">
          <button class="icon" :aria-label="'切换到' + themes[nextTheme]" :title="'当前' + themes[theme] + '，切换到' + themes[nextTheme]"
            :disabled="pending.has('theme')" @click="run('theme', {theme: nextTheme})">
            <Sun v-if="theme === 'light'"/><Moon v-else-if="theme === 'dark'"/><LaptopMinimal v-else/>
          </button>
          <button class="icon" aria-label="刷新状态" title="刷新状态" :disabled="refreshing" @click="refresh">
            <RefreshCw :class="{spin: refreshing}"/>
          </button>
          <span class="divider"/>
          <button class="link account" :title="state.account || '微信与账号设置'"
            :aria-label="'微信与账号设置 ' + state.account" @click="go('settings', '微信')">
            <Unplug v-if="!state.connected"/>
            <span class="ellipsis">{{ state.account || '微信账号' }}</span>
            <ChevronRight/>
          </button>
        </div>
      </header>
      <main id="content" ref="main" tabindex="-1">
        <div class="container stack">
          <div v-if="offline" class="callout error row" role="alert"><WifiOff/><span>显示上次的状态。{{ offline }}</span></div>
          <div v-if="state.restart_required && state.running" class="callout row wrap">
            <CircleAlert/>部分配置将在重启后生效。<RuntimeControls compact/>
          </div>
          <component :is="pages[route]"/>
        </div>
      </main>
      <Notice v-if="!modalCount"/>
    </div>
    <Sheet v-if="mobile" title="A 姐管理台" @close="mobile = false">
      <Navigation @selected="mobile = false"/>
      <small>本机 · {{ state.version }}</small>
    </Sheet>
    <Sheet v-if="question" confirm :title="question.title" @close="answer(false)">
      <p class="preserve">{{ question.body }}</p>
      <template #actions>
        <button autofocus @click="answer(false)">取消</button>
        <button :class="question.danger ? 'danger' : 'primary'" @click="answer(true)">{{ question.ok }}</button>
      </template>
    </Sheet>
  </div>
</template>
