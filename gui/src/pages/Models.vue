<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArrowUpRight, BookOpen, Cable, ChevronRight, Globe, LoaderCircle, MessagesSquare, ScanEye, Timer } from '@lucide/vue'
import { useConsole } from '../console'
import { useDraft } from '../draft'
import { duration } from '../format'
import type { ModelCall } from '../api'
import FieldInput from '../common/FieldInput.vue'
import SaveBar from '../common/SaveBar.vue'
import ModelConnection from '../common/ModelConnection.vue'

const {state, section, run, pending, offline, notify, route, go} = useConsole()
const last = ref<ModelCall>()
const tabs = [
  {id:'chat', title:'对话模型', icon:MessagesSquare, hint:'服务商、密钥和推理', desc:'接收你的问题，写出最后发给群友的回答。', groups:[
    ['推理档位', 'reasoning_effort', 'chat_reasoning_effort']]},
  {id:'tools', title:'联网与看图', icon:Globe, hint:'检索等待、图片和工具', desc:'搜索网页和识别图片共用工具服务，联网检索有独立的等待上限。', groups:[
    ['联网搜索', 'magpie_tools.search_timeout_seconds','magpie_tools.max_result_chars'],
    ['工具服务','magpie_tools.base_url','magpie_tools.timeout_seconds'],
    ['图片识别','magpie_tools.max_image_bytes','magpie_tools.image_roots']]},
  {id:'timing', title:'超时与用量', icon:Timer, hint:'回复时间和长度', desc:'整轮从收到消息开始，排队和准备都会占用时间。等待网页搜索结果时暂停计时。',groups:[
    ['整轮回复时限','reply_timeout_seconds','detail_reply_timeout_seconds'],
    ['单次等待','chat_timeout_seconds','timeout_seconds'],
    ['回复长度','chat_max_tokens','detail_max_tokens','max_tokens']]},
  {id:'judge', title:'判断模型', icon:ScanEye, hint:'意图和材料核对',desc:'用于判断是否需要工具、资料能否支持回答。需要支持 Jev /systemone 的服务。主接口不支持时，请单独填写判断接口和密钥。',groups:[
    ['判断服务','jev.model','jev.base_url','jev.api_key','jev.timeout_seconds']]},
  {id:'learning', title:'后台学习', icon:BookOpen,hint:'长期记忆和群人格', desc:'后台整理记忆和试生成群人格时使用。共用主接口与密钥。',groups:[
    ['学习模型','learning.model','learning.reasoning_effort']]},
] as const
const primary = ['llm.base_url','llm.api_key','llm.model']
const active = ref<typeof tabs[number]>(tabs.find(t => t.id === section.value) || tabs[0])
const {fields, values, saved, dirty, validation, conflict, requiresStop, reset, save, changed} = useDraft(
  () => state.value.fields.filter(f => f.group === '模型'), () => state.value.config)
const groups = computed(() => active.value.groups.map(([title, ...items]) => ({
  title, fields: items.flatMap(k => fields.value.filter(f => f.key === 'llm.' + k)),
})))
const advanced = computed(() => {
  const covered = [...primary, ...tabs.flatMap(t => t.groups.flatMap(([, ...keys]) => keys.map(k => 'llm.'+k)))]
  return fields.value.filter(f => !covered.includes(f.key))
})
function contains(t: typeof tabs[number], key: string) {
  return (t.id === 'chat' && primary.includes(key)) || t.groups.some(([, ...keys]) => keys.some(k => 'llm.'+k === key))
}
const linked = computed(() => ['llm.api_key','llm.model','llm.base_url'].every(k => state.value.config[k]))
const hasErrors = (tab: typeof tabs[number]) => Object.keys(validation.value.errors).some(k => contains(tab,k))
const changedIn = (tab: typeof tabs[number]) => changed.value.some(f => contains(tab,f.key))
const saving = computed(() => pending.has('save') || pending.has('discover_models'))
const testing = computed(() => pending.has('test_model') || saving.value)
const number = (key:string) => values.value['llm.'+key] || '—'
const writing = (key: string) => {
  const round = Number(values.value['llm.' + key])
  const once = Number(values.value['llm.chat_timeout_seconds'])
  return round > 10 && once > 0 ? Math.min(round - 10, once) : '—'
}
const isOn = (name:string) => state.value.plugins.some(p => p.name === name && p.enabled)
watch(() => state.value.revision, () => last.value = undefined)
async function test() {
  const revision = state.value.revision
  const result = await run('test_model', {}, '', false)
  if (route.value !== 'models') return
  if (revision !== state.value.revision) return notify('配置已变更，请重新测试连接。')
  last.value = result
  if (result) notify(result.message || '模型已响应')
}
</script>

<template>
  <div class="model-head row wrap between">
    <div class="stack compact grow">
      <small>{{ linked ? '当前对话模型' : '先连接一个对话模型' }}</small>
      <h2>{{ state.config['llm.model'] && state.config['llm.base_url'] ? state.config['llm.model'] : '尚未连接' }}</h2>
    </div>
    <div class="row wrap">
      <small v-if="last && !dirty" role="status">模型已响应 · {{ duration(last.latency_ms) }}</small>
      <small v-if="dirty">保存后可测试</small>
      <button type="button" :disabled="testing || !!offline || dirty || !linked" @click="test">
        <LoaderCircle v-if="pending.has('test_model')" class="spin"/><Cable v-else/>{{ pending.has('test_model') ? '正在测试' : '测试连接' }}
      </button>
      <button v-if="linked" :disabled="testing" @click="go('persona')">试聊<ArrowUpRight/></button>
    </div>
  </div>
  <div class="split model-grid">
    <aside class="model-tabs pin">
      <button v-for="tab in tabs" :key="tab.id" :aria-pressed="active.id === tab.id" :aria-label="tab.title"
        @click="active = tab">
        <component :is="tab.icon"/>
        <span><strong>{{ tab.title }}</strong><small>{{ hasErrors(tab) ? '请检查输入' : changedIn(tab) ? '有未保存的修改' : tab.hint }}</small></span>
        <ChevronRight v-if="active.id === tab.id"/>
      </button>
    </aside>
    <form class="stack form-area model-form" @submit.prevent="save">
      <div class="stack compact">
        <h2>{{ active.title }}</h2><p>{{ active.desc }}</p>
      </div>
      <fieldset class="stack" :disabled="saving">
        <ModelConnection v-if="active.id === 'chat'" v-model="values" :fields="fields" :saved="saved"
          :errors="validation.errors" :dirty="dirty" :persist="save"/>
        <div v-for="group in groups" :key="group.title" class="stack model-section">
          <h3>{{ group.title }}</h3>
          <div class="field-grid">
            <FieldInput v-for="f in group.fields" :key="f.key" v-model="values[f.key]" :field="f" :saved="saved[f.key]"
              :error="validation.errors[f.key]" hide-policy/>
          </div>
          <div v-if="group.title === '联网搜索'" class="tool-timing">
            <div><strong>{{ number('magpie_tools.search_timeout_seconds') }} 秒</strong><small>本轮检索共用</small></div>
            <span class="muted">/</span>
            <div><strong>{{ number('chat_timeout_seconds') }} 秒</strong><small>模型单次撰写上限</small></div>
            <button type="button" class="link" @click="active = tabs[2]">调整回复等待<ChevronRight/></button>
          </div>
          <p v-if="group.title === '整轮回复时限'">最后 10 秒留给核对与发送。详答或明确检索包含要求逐步解释、联网核实及带链接的问题。群内深度取材单独计时。</p>
          <div v-if="group.title === '单次等待'" class="tool-timing" aria-live="polite">
            <div><strong>{{ writing('reply_timeout_seconds') }} 秒</strong><small>普通艾特单次撰写最多</small></div>
            <div><strong>{{ writing('detail_reply_timeout_seconds') }} 秒</strong><small>详答或检索单次撰写最多</small></div>
            <small>按无排队、无准备耗时估算。实际还要扣除本轮已用的时间。</small>
          </div>
          <p v-if="group.title === '单次等待'">
            <button type="button" class="link" @click="active = tabs[1]">联网搜索最多等 {{ number('magpie_tools.search_timeout_seconds') }} 秒<ChevronRight/></button>
          </p>
          <p v-if="group.title === '推理档位'">选「默认」可沿用模型本身的设置。对话档位留为默认时跟随主档位。</p>
        </div>
        <div v-if="active.id === 'tools'" class="row wrap">
          <button type="button" @click="go('plugins', 'web_search')">联网搜索 · {{ isOn('web_search') ? '已启用' : '未启用' }}<ArrowUpRight/></button>
          <button type="button" @click="go('plugins', 'vision')">看图 · {{ isOn('vision') ? '已启用' : '未启用' }}<ArrowUpRight/></button>
        </div>
        <button v-if="active.id === 'judge'" type="button" class="link align-start" @click="go('plugins', 'mention_chat')">上下文路由与模型选择<ArrowUpRight/></button>
        <button v-if="active.id === 'learning'" type="button" class="link align-start" @click="go('settings', '记忆')">学习开关与整理频率<ArrowUpRight/></button>
        <div v-if="active.id === 'chat' && advanced.length" class="field-grid">
          <FieldInput v-for="f in advanced" :key="f.key" v-model="values[f.key]" :field="f" :saved="saved[f.key]" :error="validation.errors[f.key]"/>
        </div>
      </fieldset>
      <small>保存后自动重载。连接测试只检查对话模型，会向保存的接口发出一次短请求。</small>
      <SaveBar :dirty="dirty" :conflict="conflict" :requires-stop="requiresStop" :disabled="!validation.valid || !!offline || saving"
        @reset="reset"/>
    </form>
  </div>
</template>

<style scoped>
.model-head { padding-bottom: 21px; border-bottom: 1px solid var(--hair); }
.model-head .stack { gap: 3px; }
.model-head h2 { font-size: 23px; font-weight: 650; }
.model-grid { grid-template-columns: minmax(185px, 24%) minmax(0, 1fr); gap: clamp(26px, 4.3vw, 68px); }
.model-tabs { display: flex; flex-direction: column; gap: 5px; }
.model-tabs button { justify-content: start; gap: 13px; padding: 14px; background: transparent; border: 0; text-align: left; }
.model-tabs button:hover { background: var(--hover); }
.model-tabs button[aria-pressed=true] { background: var(--wash); color: var(--brand); }
.model-tabs button span { flex: 1; }
.model-tabs strong { font-weight: 550; }
.model-tabs small { display: block; margin-top: 2px; }
.model-tabs button[aria-pressed=true] small { color: inherit; }
.model-section { gap: 13px; }
.model-section + .model-section, .link-model + .model-section { padding-top: 20px; border-top: 1px solid var(--hair); }
.model-section > p { font-size: 14px; }
.model-form { max-width: 850px; }
.model-form h2 { font-size: 22px; }
.tool-timing { background: var(--rail); border-radius: 10px; padding: 14px 18px; display: flex; align-items: center; gap: 18px; flex-wrap: wrap; }
.tool-timing small { display: block; }
.tool-timing strong { font-size: 19px; }
.tool-timing button { margin-left: auto; }
.align-start { align-self: flex-start; }
@media(max-width:960px) {
  .model-grid { grid-template-columns: 1fr; gap: 22px; }
  .model-tabs { flex-direction: row; flex-wrap: wrap; position: static; }
  .model-tabs button { padding: 6px 10px; gap: 6px; }
  .model-tabs small, .model-tabs button svg:last-child { display: none; }
}
</style>
