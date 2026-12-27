<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { ArrowLeft, ArrowRight, Check, ChevronRight, Monitor, Plus, X } from '@lucide/vue'
import type { Guide, Room } from '../api'
import { useConsole, type Route } from '../console'
import { useDraft } from '../draft'
import { trimRoom } from '../format'
import AccountPicker from '../common/AccountPicker.vue'
import AvatarEditor from '../common/AvatarEditor.vue'
import FieldInput from '../common/FieldInput.vue'
import ModelConnection from '../common/ModelConnection.vue'
import TrialChat from '../common/TrialChat.vue'
import Portrait from '../common/Portrait.vue'

const {state, run, go, offline, pending, discard} = useConsole()
const steps = [
  {key:'profile', label:'认识一下', title:'在群里，大家叫我什么？'},
  {key:'model', label:'连接模型', title:'选个模型，咱们就能聊了。'},
  {key:'chat', label:'试聊', title:'先在这里聊两句。'},
  {key:'wechat', label:'微信和群', title:'准备去哪儿见大家？'},
  {key:'ready', label:'确认', title:'最后，一起看一遍。'},
] as const
const step = ref<Guide>(state.value.guide && state.value.guide !== 'home' ? state.value.guide : 'welcome')
const index = computed(() => steps.findIndex(s => s.key === step.value))
const heading = ref<HTMLElement>()
const groupId = ref('')
const title = ref('')
const requestedId = computed(() => groupId.value.trim().replace(/^([0-9]+)$/, '$1@chatroom'))
const groupField = ref<HTMLInputElement>()
const validId = computed(() => /^[0-9]+@chatroom$/.test(requestedId.value))
const active = computed(() => state.value.groups.filter(g => g.enabled))
const matching = computed(() => state.value.groups.find(g => g.id === requestedId.value))
const profile = ['persona.name','persona.prompt']
const model = ['llm.base_url','llm.api_key','llm.model','llm.reasoning_effort']
const wechat = ['wechat.account','wechat.owner','members.history_enabled']
const keys = [...profile, ...model, ...wechat]
const {fields, values, saved, dirty, validation, conflict, requiresStop, reset, save, prepare} = useDraft(
  () => state.value.fields.filter(f => keys.includes(f.key)), () => state.value.config,
  () => !!(groupId.value || title.value))
const getFields = (keys: string[]) => fields.value.filter(f => keys.includes(f.key))
const persona = computed(() => ({
  name: String(state.value.config['persona.name'] || 'A 姐'),
  voice: String(state.value.config['persona.voice'] || ''),
  prompt: String(state.value.config['persona.prompt'] || ''),
}))
const linked = computed(() => ['llm.api_key','llm.base_url','llm.model'].every(key => state.value.config[key]))
const busy = computed(() => pending.has('guide') || pending.has('save') || pending.has('chat') ||
  pending.has('avatar') || pending.has('discover_models') || pending.has('inspect_accounts'))
const shortcuts = computed(() => [
  {step:'profile', title:'名字', value: persona.value.name},
  {step:'model', title:'对话模型', value: linked.value ? state.value.config['llm.model'] : '待连接'},
  {step:'wechat', title:'微信账号', value:state.value.account || '待选择'},
  {step:'wechat', title:'启用的群', value:active.value.map(g => g.name).join('、') || '还没有启用群聊'},
  {step:'wechat', title:'聊天记录', value:state.value.config['members.history_enabled'] ? '保存在本机' : '不保存新聊天'},
] as const)

function revert() {
  groupId.value = title.value = ''
  reset()
}
async function move(target: Guide, destination: Route = 'home') {
  if (busy.value || (dirty.value && !await discard())) return
  if (!await run('guide', {step: target}, '', target === 'home')) return
  revert()
  if (target === 'home') {
    await go(destination, destination === 'settings' ? '备份与恢复' : '', true)
    return
  }
  step.value = target
  await nextTick()
  heading.value?.focus({preventScroll:true})
  heading.value?.closest('main')?.scrollTo({top:0})
}
async function next() {
  if (step.value === 'wechat' && (groupId.value || title.value)) {
    if (!validId.value || matching.value?.enabled) {
      groupField.value?.focus()
      return
    }
    const payload = await prepare()
    if (!payload) return
    const entry: Room = {id:requestedId.value, name:title.value.trim() || matching.value?.name || requestedId.value,
      images:matching.value?.images ?? false, enabled:true}
    const groups = state.value.groups.map(trimRoom)
    if (matching.value) groups[groups.findIndex(g => g.id === entry.id)] = entry
    else groups.push(entry)
    if (!await run('save', {...payload, groups}, '群设置已保存')) return
    revert()
  } else if (dirty.value && !await save()) return
  await move(steps[index.value + 1]?.key || 'home')
}
</script>

<template>
  <div class="guide" :class="{intro: step === 'welcome'}">
    <header class="row between">
      <div class="row"><img :src="'/ajie.svg'" width="32" height="32" alt=""><strong>A 姐</strong><small>初次设置</small></div>
      <button v-if="step !== 'welcome'" class="link" :disabled="busy" @click="move('home')">退出引导<X/></button>
      <small v-else>{{ state.version }}</small>
    </header>
    <div v-if="step === 'welcome'" class="hello">
      <div class="salute">
        <h1>嗨，我是<span> A 姐。</span></h1>
        <p>听说你想把我拉进群？<br>要不先聊两句，看看咱俩合不合拍。</p>
        <div class="row wrap">
          <button class="primary" :disabled="busy || !!offline" @click="move('profile')">认识一下<ArrowRight/></button>
          <button class="link" :disabled="busy" @click="move('home')">先看看管理台</button>
        </div>
      </div>
      <div class="art" aria-hidden="true">
        <div class="orbit"></div>
        <div class="orbit tilted"></div>
        <b>✦</b><b>✦</b><b>✦</b>
        <div class="bubble">在吗？</div>
        <div class="answer"><Portrait/><strong>在，刚想问你呢。</strong></div>
      </div>
    </div>
    <footer v-if="step === 'welcome'" class="row between wrap">
      <small class="row"><Monitor/>设置期间不会接入微信</small>
      <button class="link" :disabled="busy" @click="move('home', 'settings')">从本机备份恢复<ChevronRight/></button>
    </footer>
    <div v-else class="guide-body">
      <nav class="journey" aria-label="设置进度">
        <button v-for="(item, i) in steps" :key="item.key" :aria-current="i === index ? 'step' : undefined"
          :disabled="busy || i >= index" @click="move(item.key)">
          <span><Check v-if="i < index"/><template v-else>{{ i+1 }}</template></span>{{ item.label }}
        </button>
      </nav>
      <section class="sheet-body stack">
        <h1 ref="heading" tabindex="-1">{{ steps[index]?.title }}</h1>
        <template v-if="step === 'profile'">
          <p>名字和头像可以随时换。想先听听我原来的说话方式，留空人格设定就好。</p>
          <AvatarEditor/>
          <FieldInput v-for="field in getFields(profile)" :key="field.key" v-model="values[field.key]" hide-policy
            :field="field" :saved="saved[field.key]" :error="validation.errors[field.key]"/>
        </template>
        <template v-if="step === 'model'">
          <p>选一个你有密钥的服务商，或填兼容接口。密钥加密保存在本机。获取列表只请求模型名称，试聊时才会发送对话，服务商可能收费。</p>
          <ModelConnection v-model="values" :fields="getFields(model)" :saved="saved" :dirty="dirty"
            :errors="validation.errors" :persist="save"/>
          <small>暂时没有密钥？可以跳过，稍后在「模型连接」里设置。</small>
        </template>
        <template v-if="step === 'chat'">
          <TrialChat v-if="linked" :persona="persona"/>
          <div v-else class="sample panel padded stack">
            <div class="row between wrap"><strong>示例对话</strong><small>预写示例 · 未调用模型</small></div>
            <div class="chat-line user"><p>跟我讲讲什么叫递归，别背书。</p></div>
            <div class="chat-line assistant">
              <Portrait/><p>你问我几楼，我就问楼下的朋友。他也往楼下问，直到一楼说「我在一楼」。每个人把听到的数加一，再往楼上传。<br><br>一楼得有人知道答案，不然大家就问到地心去了。</p>
            </div>
            <button @click="move('model')">连接模型后试聊<ArrowRight/></button>
          </div>
          <small>以后在「人格与试聊」里也能边改边试。试聊内容不会发到群里。</small>
        </template>
        <template v-if="step === 'wechat'">
          <p>在电脑微信登录要接入的账号，再点检测。检测只查看登录账号，由你选择。也可以手动填写。</p>
          <AccountPicker v-for="field in getFields(['wechat.account'])" :key="field.key" v-model="values[field.key]"
            :field="field" hide-policy :busy="busy"/>
          <details v-if="getFields(['wechat.owner']).length">
            <summary>私聊管理（可选）</summary>
            <FieldInput v-for="field in getFields(['wechat.owner'])" :key="field.key" v-model="values[field.key]" hide-policy :field="field"/>
          </details>
          <div class="stack compact">
            <h2>允许收发的群</h2>
            <div v-for="g in active" :key="g.id" class="row wrap"><Check/>{{ g.name }} <small>{{ g.id }}</small></div>
            <p>填一个群的数字 ID，保存后启用。新群默认关闭图片权限，之后可到「群与成员」调整。没有 ID 可以先跳过。</p>
            <div class="room-line">
              <label>群 ID<input ref="groupField" v-model="groupId" name="room-id" :aria-invalid="!!(groupId || title) && (!validId || !!matching?.enabled)" placeholder="例如 12345678" autocomplete="off"></label>
              <label>群备注（可选）<input v-model="title" name="room-name" placeholder="例如 周三放映室"></label>
            </div>
            <small v-if="matching?.enabled" role="alert" class="negative">已启用此群，请清空群 ID 或添加其他群。</small>
            <small v-else-if="validId" class="row"><Plus/>{{ matching ? '重新启用' : '添加' }} {{ requestedId }}</small>
            <small v-else-if="groupId || title" role="alert" class="negative">请输入数字或以 @chatroom 结尾的数字群 ID。</small>
          </div>
          <FieldInput v-for="field in getFields(['members.history_enabled'])" :key="field.key" v-model="values[field.key]"
            hide-policy :field="field"/>
        </template>
        <template v-if="step === 'ready'">
          <p>完成设置后先到管理台。只有你点启动，A 姐才会连接微信，在启用的群里收发消息。</p>
          <div class="summary-list">
            <button v-for="item in shortcuts" :key="item.title" @click="move(item.step)">
              <span>{{ item.title }}</span><strong>{{ item.value }}</strong><ChevronRight/>
            </button>
          </div>
          <p>已启用 {{ state.plugins.filter(p => p.enabled).length }} 个插件。在「插件中心」可以随时调整。</p>
          <small>启动前请在「群公告」检查待发和启动问候。回复时会将相关内容交给选用的服务。</small>
        </template>
        <div v-if="conflict || requiresStop" class="callout row between wrap" role="alert">
          {{ conflict ? '设置已在别处更新。' : '需要先停止服务。' }}
          <button v-if="conflict" @click="revert">重新载入</button>
        </div>
        <div class="controls row between wrap">
          <button class="link" :disabled="busy" @click="move(steps[index-1]?.key || 'welcome')"><ArrowLeft/>上一步</button>
          <div class="row wrap">
            <button v-if="(step === 'model' || step === 'wechat') && dirty" :disabled="busy" class="link"
              @click="move(steps[index + 1]!.key)">跳过此步</button>
            <button class="primary" :disabled="busy || !!offline || conflict || requiresStop || !validation.valid" @click="next">
              {{ step === 'ready' ? '完成并进入管理台' : dirty ? '保存并继续' :
                step === 'model' && !linked || step === 'wechat' && !active.length ? '稍后设置' : '继续' }}
              <ArrowRight/>
            </button>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.guide {
  --space: clamp(20px, 6vw, 110px);
  min-height: 100dvh;
  display: flex;
  flex-direction: column;
  padding: 0 var(--space);
}
.intro {
  background: radial-gradient(ellipse at 82% 48%, color-mix(in srgb, var(--signal) 18%, transparent), transparent 44%),
    radial-gradient(ellipse at 63% 83%, var(--wash), transparent 44%);
}
.guide > header, .guide > footer { min-height: clamp(70px, 11vh, 105px); padding: 14px 0; }
header strong { font-size: 19px; letter-spacing: -.02em; }
header small { margin-left: 6px; }
.hello { display: grid; grid-template-columns: 1.07fr 1fr; align-items: center; flex: 1; gap: 6vw; margin: 0 auto; width: min(100%, 1130px); }
.hello h1 { font-size: clamp(38px, 5.45vw, 78px); font-weight: 670; letter-spacing: -.045em; }
.hello h1 span { color: var(--brand); }
.salute p { font-size: clamp(16px, 1.6vw, 22px); line-height: 1.9; margin: 18px 0 clamp(25px, 4.4vw, 63px); }
.salute .row { gap: 24px; }
.salute .primary { min-height: 52px; font-size: 17px; border-radius: 14px; padding-inline: 24px; gap: 16px; }
.art { aspect-ratio: 1.2; position: relative; margin-inline: 7%; font-size: clamp(16px, 1.8vw, 24px); color: #352b45; }
.orbit { position: absolute; inset: 7% -8%; border: 1.4px solid var(--signal); transform: rotate(-36deg); border-radius: 50%; opacity: .53; }
.tilted { transform: rotate(32deg); inset: 4% -6%; opacity: .45; }
.art b { position: absolute; color: var(--focus); font-size: 1.7em; top: 8%; left: 10%; }
.art b:nth-of-type(2) { left: 85%; top: 67%; color: #e64c70; font-size: 2.7em; }
.art b:nth-of-type(3) { top: 80%; left: 78%; font-size: 1em; }
.art .bubble, .answer { display: flex; align-items: center; position: absolute; box-shadow: 0 18px 35px #49335e21; }
.art .bubble { background: #362d49; color: #fff9f3; padding: .65em 1.1em; border-radius: 1.4em 1.4em .25em 1.4em; right: 6%; top: 22%; transform: rotate(6deg); }
.answer { gap: .64em; background: #fffaf6; padding: .68em 1.2em .68em .72em; border-radius: 1.5em 1.5em 1.5em .25em; left: 3%; top: 49%; transform: rotate(-5deg); }
.answer .portrait { width: 2em; }
.guide-body { display: grid; width: min(100%, 930px); grid-template-columns: minmax(154px, 1fr) minmax(0, 3.4fr); gap: clamp(20px, 6vw, 80px); margin: 4vh auto 55px; align-items: start; }
.journey { display: flex; flex-direction: column; gap: 12px; position: sticky; top: 18px; }
.journey button { justify-content: flex-start; border: 0; background: transparent; box-shadow: none; color: var(--muted); gap: 12px; padding: 10px 0; font-size: 15px; }
.journey button:disabled { opacity: 1; }
.journey span { width: 30px; height: 30px; display: grid; place-items: center; border-radius: 50%; background: var(--rail); }
.journey [aria-current=step] { color: var(--brand); font-weight: 660; }
.journey [aria-current=step] span { background: var(--button); color: var(--on-button); }
.sheet-body { min-width: 0; gap: 18px; }
.sheet-body h1 { font-size: clamp(23px, 3vw, 34px); outline: none; }
.sheet-body :deep([name="persona.prompt"]) { height: 125px; }
.controls { border-top: 1px solid var(--hair); padding-top: 18px; }
.room-line { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
.room-line input, details[open] > summary { margin-block: 6px; }
.sheet-body summary { cursor: pointer; color: var(--brand); }
.sheet-body .chat-panel { height: clamp(385px, 55vh, 640px); }
.summary-list { border-block: 1px solid var(--hair); }
.summary-list button { width: 100%; padding: 16px 0; display: grid; grid-template-columns: 6em 1fr auto; text-align: left; background: transparent; border: none; border-radius: 0; box-shadow: none; }
.summary-list button + button { border-top: 1px solid var(--hair); }
.summary-list span { color: var(--muted); }
.summary-list button:hover, .journey button:enabled:hover { color: var(--brand); background: var(--wash); }
@media (max-width: 740px) {
  .hello, .guide-body, .room-line { grid-template-columns: minmax(0, 1fr); }
  .hello { gap: 0; justify-items: center; align-content: center; }
  .salute { order: 2; text-align: center; }
  .salute .row { justify-content: center; gap: 12px; }
  .art { width: min(75%, 285px); margin-bottom: 22px; }
  .guide-body { margin-top: 0; }
  .journey { flex-direction: row; justify-content: space-between; gap: 0; position: static; }
  .journey button { flex-direction: column; font-size: 12px; gap: 4px; }
  .guide > footer { justify-content: center; }
}
</style>
