<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { BookOpenCheck, Brain, Pencil, RefreshCw, Settings2, Trash2, Undo2 } from '@lucide/vue'
import { useConsole, useResult } from '../console'
import { roomName, stamp } from '../format'
import type { Memory } from '../api'
import Search from '../common/Search.vue'
import Empty from '../common/Empty.vue'
import Sheet from '../common/Sheet.vue'
import MemoryEvidence from '../common/MemoryEvidence.vue'

const {state, room, post, ask, pending, run, go} = useConsole()
const stats = computed(() => state.value.learning)
const groups = computed(() => state.value.groups.filter(group => group.enabled))
const query = ref('')
const limit = ref(50)
const forgotten = ref(false)
const entry = ref<Memory>()
const inspecting = ref<Memory>()
const content = ref('')
const {result, busy, error, load} = useResult<Memory[]>()
const current = computed(() => groups.value.find(group => group.id === room.value))
const progress = computed(() => stats.value.rooms.map(item => ({
  ...item, name: state.value.groups.find(g => g.id === item.id)?.name || item.id,
})))
const statuses: Record<string, string> = {active: '生效中', candidate: '待确认', forgotten: '已停用', archived: '已归档'}

function search() {
  return load(current.value && state.value.config['wechat.account'] ? async () =>
    (await post('memories', {room: room.value, query: query.value.trim(), limit: limit.value,
      forgotten: forgotten.value})).items
    : undefined)
}
watch(groups, list => {
  if (!current.value && list.length) room.value = list[0]!.id
}, {immediate: true})
watch([room, () => !!current.value, () => state.value.config['wechat.account']], () => {
  entry.value = undefined
  inspecting.value = undefined
  result.value = undefined
  if (query.value) query.value = ''
  else void search()
}, {immediate: true})
watch(query, value => { if (!value) void search() })
watch([limit, forgotten], search)

async function learn() {
  if (await run('learn', {}, '已请求学习')) await search()
}

async function save() {
  if (!entry.value || !content.value.trim()) return
  if (await run('edit_memory', {room: room.value, id: entry.value.id, content: content.value,
    revision: entry.value.revision}, '记忆已修订')) {
    entry.value = undefined
    await search()
  }
}

async function toggle(memory: Memory) {
  const target = room.value
  const restore = memory.status === 'forgotten'
  if (!await ask({
    title: restore ? '恢复这条记忆？' : '忘记这条记忆？',
    body: '「' + roomName(current.value!) + '」' + (restore
      ? '将重新启用这条记忆，留下人工修订记录。' : '将不再使用这条记忆。依据和修订记录仍可在已停用列表里查看。')
      + '\n' + memory.content,
    ok: restore ? '确认恢复' : '确认忘记', danger: !restore,
  })) return
  if (await run(restore ? 'restore_memory' : 'forget_memory',
    {room: target, id: memory.id, revision: memory.revision}, '已更新记忆')) await search()
}

function corrected() {
  inspecting.value = undefined
  void search()
}
</script>

<template>
  <div class="split settings-grid">
    <aside class="panel padded stack pin">
      <Brain class="lead-icon"/>
      <div class="row between">
        <h3>后台学习</h3>
        <span class="mark" :class="stats.running ? 'active' : 'muted'">
          {{ stats.running ? '运行中' : !stats.enabled ? '已关闭' : stats.eligible_rooms ? '已启用，待启动' : '未选中群聊' }}
        </span>
      </div>
      <dl class="facts">
        <dt>等待处理</dt><dd>{{ stats.pending ?? '—' }}</dd>
        <dt>上次成功</dt><dd>{{ stamp(stats.last_success, true) }}</dd>
        <dt>连续失败合计</dt><dd>{{ stats.failures }} 次</dd>
      </dl>
      <div v-if="stats.error" class="callout error">{{ stats.error }}</div>
      <button :disabled="!stats.running || pending.has('learn')" @click="learn">
        <BookOpenCheck/>{{ pending.has('learn') ? '正在学习…' : '立即学习' }}
      </button>
      <small v-if="stats.enabled && !stats.eligible_rooms">请在后台学习插件里选中要学习的群。</small>
      <small v-else-if="!stats.running">启动服务并启用后台学习后，可以手动处理积压。</small>
      <button class="link" @click="go('settings', '记忆')"><Settings2/>学习设置</button>
      <small>学习版本 {{ stats.version }}</small>
    </aside>
    <section class="panel padded stack">
      <details v-if="progress.length" class="learning">
        <summary>各群学习进度 · {{ progress.length }} 个群</summary>
        <div class="divided">
          <section v-for="item in progress" :key="item.id" class="item stack compact">
            <strong>{{ item.name }}</strong>
            <div class="row wrap">
              <small>游标 {{ item.cursor }}</small>
              <small>待处理 {{ item.pending }} 条</small>
              <small>上次成功 {{ stamp(item.last_success, true) }}</small>
            </div>
            <p v-if="item.failures" class="negative">
              连续失败 {{ item.failures }} 次 · 最近一次 {{ stamp(item.failed_at, true) }}　{{ item.error }}
            </p>
          </section>
        </div>
      </details>
      <Empty v-if="!state.config['wechat.account']" title="请先设置机器人微信 ID" hint="群记忆按微信账号分开保存。">
        <button @click="go('settings', '微信')">设置账号</button>
      </Empty>
      <template v-else-if="groups.length">
        <div class="row wrap between filters">
          <h2>记忆内容</h2>
          <select v-model="room" aria-label="记忆所属群">
            <option v-for="group in groups" :key="group.id" :value="group.id">{{ roomName(group) }}</option>
          </select>
        </div>
        <form class="row filters wrap" @submit.prevent="search">
          <Search v-model="query" label="在当前群查找记忆"/>
          <select v-model="forgotten" aria-label="记忆状态">
            <option :value="false">当前记忆</option>
            <option :value="true">已停用</option>
          </select>
          <select v-model.number="limit" aria-label="最多显示条数">
            <option v-for="count in [20, 50, 100]" :key="count" :value="count">{{ count }} 条</option>
          </select>
          <button type="submit" :disabled="busy"><RefreshCw v-if="!query"/>{{ query ? '查找' : '刷新' }}</button>
        </form>
        <p v-if="error" role="alert" class="callout error">{{ error }}</p>
        <p v-else-if="busy" role="status">正在读取记忆…</p>
        <div v-else-if="result?.length" class="divided">
          <article v-for="memory in result" :key="memory.id" class="item stack compact">
            <div class="row wrap">
              <strong>{{ memory.name || memory.kind }}</strong>
              <small class="grow">{{ memory.kind }} · {{ statuses[memory.status] || memory.status }}</small>
              <button v-if="memory.status === 'forgotten'" :disabled="pending.has('restore_memory')"
                :aria-label="'恢复记忆' + memory.name" @click="toggle(memory)"><Undo2/>恢复</button>
              <template v-else>
                <button class="icon" :aria-label="'修订记忆' + memory.name" @click="entry = memory; content = memory.content">
                  <Pencil/>
                </button>
                <button class="icon negative" :aria-label="'忘记记忆' + memory.name"
                  :disabled="pending.has('forget_memory')" @click="toggle(memory)"><Trash2/></button>
              </template>
            </div>
            <p class="preserve">{{ memory.content }}</p>
            <div class="row between wrap">
              <small>更新于 {{ stamp(memory.updated_at, true) }}</small>
              <button class="link" :aria-label="'查看记忆依据' + memory.name" @click="inspecting = memory">
                依据与修订记录
              </button>
            </div>
          </article>
        </div>
        <Empty v-else :title="query ? '没有找到匹配的记忆' : forgotten ? '这个群没有停用的记忆' : '这个群暂无记忆'"/>
      </template>
      <Empty v-else title="没有启用的群聊" hint="请先启用群聊，再查找和修订本群记忆。">
        <button @click="go('rooms')">管理群聊</button>
      </Empty>
    </section>
  </div>
  <Sheet v-if="entry" title="修订记忆" @close="entry = undefined">
    <form id="edit-memory" class="field" @submit.prevent="save">
      <label for="memory-text">{{ entry.name || entry.kind }}</label>
      <textarea id="memory-text" v-model="content" required rows="8" maxlength="600"/>
      <small>保存会留下修订记录，之后可恢复修改前的内容。{{ entry.status === 'candidate' ? '本条也会转为生效。' : '' }}</small>
    </form>
    <template #actions>
      <button @click="entry = undefined">取消</button>
      <button type="submit" form="edit-memory" class="primary"
        :disabled="pending.has('edit_memory') || !content.trim() || content === entry.content">保存修订</button>
    </template>
  </Sheet>
  <MemoryEvidence v-if="inspecting" :memory="inspecting" :room="room" @close="inspecting = undefined"
    @corrected="corrected"/>
</template>
