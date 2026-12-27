<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { Check, ChevronRight, FileText, Inbox, Megaphone, RefreshCw, Save, Search } from '@lucide/vue'
import { guardChanges, useConsole } from '../console'
import type { Announcement, Values } from '../api'
import { stamp, scheduled } from '../format'
import Portrait from '../common/Portrait.vue'
import Empty from '../common/Empty.vue'

const {state, run, ask, pending, offline, notify, go, room, section} = useConsole()
const tabs = ['写公告', '待发与记录', '启动问候'] as const
const tab = ref<typeof tabs[number]>(section.value === '待发与记录' ? '待发与记录' : '写公告')
const groups = computed(() => state.value.groups.filter(g => g.enabled))
const roomId = ref('')
const body = ref('')
const credits = ref<Record<string, string>>({})
const plugins = ref<string[]>([])
const available = computed(() => state.value.plugins.filter(p => credits.value[p.name] && !plugins.value.includes(p.name)))
const unknownCredits = computed(() => plugins.value.some(p => !credits.value[p]))
const draftGroup = () => String(state.value.config.notice_draft_room || '')
const draftCredits = () => (state.value.config.notice_draft_plugins || []) as string[]
const disabledTarget = computed(() => roomId.value && !groups.value.some(g => g.id === roomId.value))
const greetingRoom = ref('')
const greeting = ref('')
const greetingOn = ref(false)
const input = ref<HTMLInputElement>()
const revision = ref('')
const records = ref<Announcement[]>([])
const search = ref('')
const filter = ref('全部')
const loaded = ref(false)
const error = ref(false)
const draft = () => String(state.value.config.notice_draft || '')
const original = () => (state.value.config['maintenance.startup_greeting'] || {}) as {room?: string; text?: string}
const queue = () => (state.value.config['maintenance.announcements'] || []) as {id: string; room: string; text: string}[]
const name = (id: string) => groups.value.find(g => g.id === id)?.name || id
const noticeDirty = computed(() => body.value !== draft() ||
  (!!(body.value || plugins.value.length) && roomId.value !== draftGroup()) ||
  plugins.value.join('\n') !== draftCredits().join('\n'))
const greetingDirty = computed(() => greetingOn.value !== !!original().room || greetingOn.value &&
  (greetingRoom.value !== original().room || greeting.value !== original().text))
const conflict = computed(() => revision.value !== state.value.revision)
const busy = computed(() => pending.has('save') || !!offline.value)
const text = computed(() => tab.value === '启动问候' ? greeting.value.trim()
  : [body.value.trim(), ...plugins.value.map(id => credits.value[id])].filter(Boolean).join('\n'))
const selected = computed(() => tab.value === '启动问候' ? greetingRoom.value : roomId.value)

const queueCount = computed(() => records.value.filter(scheduled).length)
const byteCount = computed(() => new TextEncoder().encode(text.value.trim() +
  (tab.value === '写公告' && text.value && !plugins.value.length ? '\n' : '')).length)
const allowed = computed(() => (tab.value === '启动问候' || (!!body.value.trim() && !unknownCredits.value)) &&
  !!text.value && !!selected.value && byteCount.value <= 900 && !busy.value &&
  !state.value.running && !conflict.value && groups.value.some(g => g.id === selected.value))
const labels: Record<string, string> = {sent:'后台已确认', pending:'等待启动', sending:'提交中或待核实',
  unknown:'结果待核实', not_submitted:'未提交', archived:'已归档'}
const matching = computed(() => {
  const q = search.value.trim().toLowerCase()
  return records.value.filter(n => (filter.value === '全部' || (filter.value === '待发送' ? scheduled(n) :
    filter.value === '已确认' ? n.status === 'sent' : filter.value === '归档' ? n.source === 'archived' :
    ['sending', 'unknown', 'not_submitted'].includes(n.status))) &&
    [n.id, name(n.room), n.text].some(v => v.toLowerCase().includes(q)))
})
guardChanges(() => noticeDirty.value || greetingDirty.value)
function reset() {
  revision.value = state.value.revision
  body.value = draft()
  const current = original()
  greetingRoom.value = current.room || room.value
  greeting.value = current.text || ''
  greetingOn.value = !!current.room
  const currentRoom = groups.value.find(g => g.id === room.value)?.id || groups.value[0]?.id || ''
  roomId.value = draftGroup() || (body.value ? '' : currentRoom)
  plugins.value = [...draftCredits()]
  if (!greetingOn.value) greetingRoom.value = currentRoom
}
async function refresh() {
  const result = await run('notices', {}, '', false)
  loaded.value = true
  error.value = !result
  if (result) records.value = result.items
}
async function loadCredits() {
  if (!Object.keys(credits.value).length) {
    const result = await run('notice_credits', {}, '', false)
    if (result) credits.value = result.credits
  }
}
function storeDraft() {
  return save({notice_draft: body.value, notice_draft_room: body.value.trim() || plugins.value.length ? roomId.value : '',
    notice_draft_plugins: [...plugins.value]}, '已保存到本机，未加入待发')
}
reset()
onMounted(async () => {
  if (plugins.value.length) await loadCredits()
  await refresh()
})
watch(() => state.value.revision, () => {
  if (!noticeDirty.value && !greetingDirty.value && !pending.has('save')) {
    reset()
    if (tab.value === '待发与记录') void refresh()
  }
})
watch(tab, value => { if (value === '待发与记录') void refresh() })
async function save(changes: Values, message: string) {
  if (conflict.value || busy.value) return
  if (await run('save', {revision: revision.value, changes}, message)) {
    revision.value = state.value.revision
    if ('maintenance.startup_greeting' in changes) {
      greetingOn.value = !!original().room
      greeting.value = original().text || ''
    }
    if ('notice_draft' in changes) {
      body.value = draft()
      plugins.value = [...draftCredits()]
    }
    return true
  }
}
async function schedule() {
  if (!allowed.value) return
  const content = body.value.trim()
  const target = roomId.value
  if (queue().some(n => n.room === target && n.text?.trim() === content)) {
    notify('同一群已有这条公告，请先检查待发与记录。', true)
    return
  }
  if (!await ask({title: '列入下次启动？',
    body: '下次启动并连接微信后，会向「' + name(target) + '」发送一次。现在不会发送。\n\n' + text.value,
    ok: '确认加入待发'})) return
  const entry = {id:'notice-' + crypto.randomUUID(), room:target, text:content,
    ...(plugins.value.length ? {plugins: [...plugins.value]} : {})}
  if (await save({'maintenance.announcements': [...queue(), entry], notice_draft: '', notice_draft_room: '',
    notice_draft_plugins: []}, '已列入下次启动')) {
    filter.value = '待发送'
    search.value = ''
    tab.value = '待发与记录'
  }
}
async function unqueue(n: Announcement) {
  const title = scheduled(n) ? '移出待发' : '移出启动配置'
  if (!await ask({title: title + '？', body: name(n.room) + '\n' + n.text +
    '\n\n已提交的消息不会被撤回。历史保留尝试状态，移出后可能无法查看原文。', ok: title, danger: true})) return
  if (await save({'maintenance.announcements': queue().filter(v => v.id !== n.id)}, '已移出启动配置')) await refresh()
}
async function setGreeting() {
  const message = greetingOn.value ? {room: greetingRoom.value, text: greeting.value.trim()} : {}
  if (greetingOn.value && !await ask({title: '启用启动问候？', body: '每次启动连接后，若没有要发送或待确认的公告，会向「' +
    name(greetingRoom.value) + '」问候。\n\n' + greeting.value.trim(), ok: '保存并启用'})) return
  await save({'maintenance.startup_greeting': message}, '启动问候已保存')
}
async function useText(value: string, target = '') {
  if (noticeDirty.value && (body.value || plugins.value.length) && !await ask({title:'替换正在编辑的内容？',
    body:'当前未保存的公告内容会被替换。', ok:'替换'})) return
  body.value = value
  plugins.value = []
  if (target) roomId.value = target
  tab.value = '写公告'
}
async function openFile() {
  const file = input.value!.files?.[0]
  input.value!.value = ''
  if (!file) return
  if (file.size > 32768) return notify('请选择小于 32 KiB 的纯文本文稿。', true)
  await useText((await file.text()).replace(/\r\n/g, '\n').trim())
}
</script>

<template>
  <div class="notice-tabs row wrap">
    <button v-for="item in tabs" :key="item" :aria-pressed="tab === item" @click="tab = item">{{ item }}
      <span v-if="item === '待发与记录' && queueCount" class="badge">{{ queueCount }}</span>
    </button>
  </div>
  <div v-if="conflict" role="alert" class="callout error row wrap">其他地方更新了设置，请保留文稿后再载入。
    <button @click="reset">重新载入</button>
  </div>
  <template v-if="tab === '待发与记录'">
    <div class="row wrap">
      <label class="row grow"><Search/><input v-model="search" type="search" placeholder="查找群名、正文或公告编号" aria-label="查找公告"></label>
      <select v-model="filter" aria-label="筛选状态" class="notice-filter">
        <option v-for="opt in ['全部','待发送','已确认','需核实','归档']" :key="opt">{{ opt }}</option>
      </select>
      <button :disabled="pending.has('notices')" @click="refresh"><RefreshCw/>刷新记录</button>
    </div>
    <p>后台确认指微信发送接口已受理。记录中的文字取自本机配置或归档，群友实收以微信为准。</p>
    <p v-if="error" role="alert">未能读取最新记录，请稍后刷新。</p>
    <div v-if="matching.length" class="divided">
      <details v-for="n in matching" :key="n.room + n.id" class="notice-item">
        <summary>
          <span class="mark" :class="{pending: scheduled(n)}">{{ labels[n.status] || '结果待核实' }}</span>
          <span class="ellipsis"><strong>{{ name(n.room) }}</strong>　{{ n.text.trim() || '未保留正文' }}</span>
          <small>{{ n.updated_at ? stamp(n.updated_at, true) : n.source === 'archived' ? '未记录时间' : '下次启动' }}</small>
          <ChevronRight/>
        </summary>
        <div class="stack compact padded">
          <p class="preserve">{{ n.text || '没有留存当时的公告文字。' }}</p>
          <small>{{ n.id }} · 记录到 {{ n.attempts }} 次尝试{{ n.source === 'archived' ? ' · 归档原文' : '' }}</small>
          <div class="row wrap">
            <button v-if="n.text" @click="useText(n.text.trim(), n.room)">复制到编辑区</button>
            <button v-if="n.queued" :disabled="state.running || busy || conflict" @click="unqueue(n)">
              {{ scheduled(n) ? '移出待发' : '移出启动配置' }}</button>
            <small v-if="n.queued && state.running">停止后可移出</small>
          </div>
        </div>
      </details>
    </div>
    <Empty v-else-if="loaded && !error" :title="search || filter !== '全部' ? '没有匹配的公告' : '还没有公告记录'"><Inbox/></Empty>
  </template>
  <div v-else class="split notice-layout">
    <section class="stack">
      <template v-if="tab === '写公告'">
        <div class="row between wrap">
          <h2>写给群友</h2>
          <input ref="input" hidden type="file" accept="text/plain,.txt" @change="openFile">
          <button class="link" :disabled="busy" @click="input?.click()"><FileText/>打开文稿</button>
        </div>
        <label class="stack compact">发到哪个群
          <select v-model="roomId" :disabled="!groups.length || busy">
            <option value="" disabled>请选择已启用的群</option>
            <option v-if="disabledTarget" :value="roomId" disabled>{{ roomId }} · 已停用</option>
            <option v-for="g in groups" :key="g.id" :value="g.id">{{ g.name }}{{ g.name === g.id ? '' : ' · ' + g.id }}</option>
          </select>
        </label>
        <p v-if="disabledTarget" class="negative" role="alert">草稿原来的群已停用。请重新选择目标群。</p>
        <label class="stack compact">公告正文
          <textarea v-model="body" rows="11" placeholder="跟大家说说这次的新鲜事…" :disabled="pending.has('save')"/>
        </label>
        <details class="credits" :open="plugins.length > 0" @toggle="($event.target as HTMLDetailsElement).open && loadCredits()">
          <summary>附上插件署名{{ plugins.length ? '（' + plugins.length + '）' : '（可选）' }}</summary>
          <div class="stack compact">
            <small>按添加顺序附在正文后，实际发送采用启动时的插件资料。</small>
            <div v-for="(id,i) in plugins" :key="id" class="row between">
              <span>{{ credits[id] || id }}</span><button :disabled="busy" class="link" @click="plugins.splice(i,1)">移除</button>
            </div>
            <select value="" aria-label="添加插件署名" :disabled="busy || !available.length"
              @change="plugins.push(($event.target as HTMLSelectElement).value)">
              <option value="" disabled>选择要署名的插件</option>
              <option v-for="p in available" :key="p.name" :value="p.name">{{ p.title }}</option>
            </select>
            <small v-if="unknownCredits && !pending.has('notice_credits')" class="negative">有署名暂不可用，请移除后再列入待发。</small>
          </div>
        </details>
      </template>
      <template v-else>
        <div class="stack compact">
          <h2>每次启动时问好</h2>
          <p>没有待发或待确认的公告时，连接成功后发送这句话。关闭开关可停用，平时重连不会重复问候。</p>
        </div>
        <label class="row between">启用启动问候<input v-model="greetingOn" :disabled="busy" type="checkbox" class="toggle" role="switch"></label>
        <template v-if="greetingOn">
          <label class="stack compact">问候的群
            <select v-model="greetingRoom" :disabled="busy"><option v-for="g in groups" :key="g.id" :value="g.id">{{ g.name }}</option></select>
          </label>
          <label class="stack compact">问候语<textarea v-model="greeting" :disabled="busy" rows="5" placeholder="我回来啦。"/></label>
        </template>
      </template>
      <div v-if="tab === '写公告' || greetingOn" class="row between wrap notice-counter">
        <small>{{ Array.from(text).length }} 字符 · 含换行按 UTF-8 计</small>
        <small :class="{negative: byteCount > 900}">{{ byteCount }} / 900 字节</small>
      </div>
      <div v-if="!groups.length" class="callout">可以先存草稿。<button class="link" @click="go('rooms')">去添加群聊</button></div>
      <p v-if="state.running" class="callout">机器人正在运行，可以先写草稿。停止后再调整启动时要发送的内容。</p>
      <div v-if="tab === '写公告'" class="row wrap">
        <button :disabled="!noticeDirty || busy || conflict" @click="storeDraft">
          <Save/>{{ noticeDirty || !body ? '保存草稿' : '草稿已保存' }}</button>
        <button class="primary" :disabled="!allowed" @click="schedule"><Megaphone/>列入下次启动</button>
      </div>
      <button v-else class="primary" :disabled="!greetingDirty || state.running || busy || conflict || (greetingOn && !allowed)"
        @click="setGreeting"><Check/>保存问候设置</button>
    </section>
    <aside class="stack notice-preview">
      <div class="row between"><strong>群聊预览</strong><small>仅本机可见</small></div>
      <div class="preview-chat">
        <strong class="ellipsis">{{ name(selected) || '还没选群' }}</strong>
        <div class="preview-message">
          <Portrait/>
          <div class="stack compact">
            <small>{{ state.config['persona.name'] }}</small>
            <div class="preview-text preserve">{{ tab === '启动问候' && !greetingOn ? '启动后保持安静' : text.trim() || '写好后，你会在这里看到完整内容。' }}</div>
          </div>
        </div>
      </div>
      <div class="stack compact">
        <strong>{{ tab === '写公告' ? '存草稿不会发到群里' : '问候与公告分开发送' }}</strong>
        <p>{{ tab === '写公告' ? '确认列入后，下次启动并连接微信时发送一次。结果不明时先核对群聊，避免重复发送。' : '有公告时优先发公告。关掉问候不会取消已经安排的公告。' }}</p>
      </div>
    </aside>
  </div>
</template>

<style scoped>
.credits summary { cursor: pointer; font-size: 14px; color: var(--muted); }
.credits[open] summary { margin-bottom: 10px; }
.credits .link { flex: none; }
.notice-tabs { gap: 22px; border-bottom: 1px solid var(--hair); }
.notice-tabs button { background: transparent; border-radius: 0; padding: 6px 1px 13px; border: none; border-bottom: 2px solid transparent; color: var(--muted); }
.notice-tabs button[aria-pressed=true] { color: var(--brand); border-color: currentColor; font-weight: 640; }
.notice-layout { grid-template-columns: minmax(0, 1.28fr) minmax(300px, 1fr); gap: clamp(30px, 5vw, 78px); }
.notice-layout textarea { line-height: 1.75; padding: 14px 16px; }
.notice-layout label { font-weight: 580; }
.notice-layout :is(select, textarea) { font-weight: 430; }
.notice-counter { margin-top: -12px; }
.notice-preview { gap: 16px; padding-top: 5px; }
.preview-chat { border-radius: 15px; overflow: hidden; background: var(--rail); }
.preview-chat > strong { display: block; text-align: center; padding: 14px 18px; border-bottom: 1px solid var(--border); }
.preview-message { display: flex; align-items: flex-start; gap: 12px; padding: 22px 22px 38px; min-height: 258px; }
.preview-message .portrait { flex: none; width: 38px; height: 38px; border-radius: 10px; }
.preview-text { font-size: 15px; padding: 12px 15px; border-radius: 4px 14px 14px; background: var(--paper); overflow-wrap: anywhere; }
.notice-preview p { font-size: 14px; }
select.notice-filter { width: auto; }
.notice-item summary { display: grid; align-items: center; grid-template-columns: 114px minmax(0,1fr) auto auto; gap: 14px; cursor: pointer; list-style: none; padding: 17px 6px; }
.notice-item summary:hover { background: var(--hover); }
.notice-item[open] svg { transform: rotate(90deg); }
.notice-item[open] { background: var(--rail); }
.notice-item .preserve { color: var(--ink); }
@media (max-width: 970px) {
  .notice-layout { grid-template-columns: 1fr; }
  .notice-item summary { grid-template-columns: 1fr auto; gap: 6px; }
  .notice-item summary .ellipsis { grid-row: 1; grid-column: 1 / -1; }
  .notice-item summary svg { display: none; }
}
</style>
