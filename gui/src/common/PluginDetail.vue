<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArrowUpCircle, RefreshCw, Trash2 } from '@lucide/vue'
import { useConsole } from '../console'
import { fieldGroups, useDraft } from '../draft'
import { duration, number, pluginLabels, roomName } from '../format'
import type { Plugin } from '../api'
import FieldInput from './FieldInput.vue'
import SaveBar from './SaveBar.vue'
import Sheet from './Sheet.vue'
import PluginInstall from './PluginInstall.vue'
import RoomOptions from './RoomOptions.vue'
import Empty from './Empty.vue'
import MemberPicker from './MemberPicker.vue'
import ToolThresholds from './ToolThresholds.vue'
import IdiomNames from './IdiomNames.vue'

const props = defineProps<{plugin: Plugin}>()
const emit = defineEmits<{close: []; toggle: []}>()
const {state, pending, offline, ask, discard, run} = useConsole()
const tab = ref('运行状态')
const upgrade = ref(false)
const limited = ref(false)
const overrides = ref<InstanceType<typeof RoomOptions>>()
const parameterError = ref('')
const selected = ref<string[]>([])
const rooms = ref<{id: string; name: string; hint: string}[]>([])
let original: string[]
let originalMode: boolean
const scopeDirty = computed(() => limited.value !== originalMode ||
  selected.value.length !== original.length || selected.value.some(id => !original.includes(id)))
const scopeError = computed(() => limited.value && !selected.value.length)
const effective = computed(() => state.value.groups
  .filter(group => props.plugin.effective_rooms?.includes(group.id)).map(roomName))

function resetScope() {
  const plugin = props.plugin
  const list = state.value.groups.map(group => ({
    id: group.id, name: roomName(group), hint: group.enabled ? '' : '群已停用',
  }))
  for (const id of new Set([...plugin.include_rooms, ...plugin.exclude_rooms])) {
    if (!list.some(group => group.id === id)) list.push({id, name: id, hint: '未绑定'})
  }
  rooms.value = list
  originalMode = !!plugin.include_rooms.length
  limited.value = originalMode
  original = list.map(g => g.id).filter(id => (!originalMode || plugin.include_rooms.includes(id))
    && !plugin.exclude_rooms.includes(id))
  selected.value = [...original]
}
resetScope()

const {fields, values, saved, dirty, validation, conflict, prepare, reset} = useDraft(
  () => props.plugin.fields, () => props.plugin.settings, () => scopeDirty.value || !!overrides.value?.dirty,
)
const roomFields = computed(() => fields.value.filter(field => field.per_room))
const tabs = computed(() => ['运行状态', '适用群聊', '插件参数', ...(roomFields.value.length ? ['分群参数'] : [])])
const mode = computed(() => fields.value.find(field => field.key === 'sender_scope'))
const memberList = computed(() => fields.value.find(field => field.key === 'sender_ids'))
const memberMissing = computed(() => values.value.sender_scope === '指定成员' &&
  !String(values.value.sender_ids || '').trim())
const parameters = computed(() => fields.value.filter(field => field !== mode.value && field !== memberList.value))
const sections = computed(() => fieldGroups(parameters.value, field => field.group || '插件参数'))
const draining = computed(() => props.plugin.state === 'draining')
const busy = computed(() => draining.value || pending.has('plugin') || pending.has('install') || !!offline.value)
watch(() => state.value.revision, () => { if (!dirty.value) resetScope() })

const contextualRooms = computed<string[]>({
  get: () => String(values.value.contextual_rooms || '').split('\n').filter(Boolean),
  set: ids => { values.value.contextual_rooms = ids.join('\n') },
})
const contextualChoices = computed(() => {
  const list = rooms.value.map(room => ({
    ...room, hint: room.hint || (selected.value.includes(room.id) ? '' : '不在适用群聊内'),
  }))
  for (const id of contextualRooms.value) {
    if (!list.some(room => room.id === id)) list.push({id, name: id, hint: '未绑定'})
  }
  return list
})
const contextualError = computed(() => {
  if (props.plugin.name !== 'mention_chat') return ''
  const prior = (saved.value.contextual_rooms || []) as string[]
  const chosen = contextualChoices.value.filter(room => contextualRooms.value.includes(room.id))
  if (chosen.some(room => room.hint && !prior.includes(room.id))) return '请取消新增的不可用群，或调整「适用群聊」。'
  if (!values.value.contextual_routing) return ''
  if (!contextualChoices.value.some(room => !room.hint)) {
    return '请先启用群并加入「适用群聊」，或在「插件参数」关闭上下文判断。'
  }
  if (!chosen.some(room => !room.hint)) return '请在「插件参数」勾选至少一个适用群聊，或关闭上下文判断。'
  if (!String(values.value.contextual_model || '').trim()) return '开启上下文判断时请填写判断模型。'
  return ''
})
const invalid = computed(() => !validation.value.valid || scopeError.value || memberMissing.value ||
  !!contextualError.value || !!overrides.value?.error || !!parameterError.value)

function resetAll() {
  overrides.value?.reset()
  resetScope()
  reset()
}
async function close() {
  if (!dirty.value || await discard()) emit('close')
}
async function submit() {
  if (!dirty.value || busy.value || invalid.value) return
  const data = await prepare()
  if (!data) return
  const scope = scopeDirty.value ? {
    include_rooms: limited.value ? selected.value : [],
    exclude_rooms: limited.value ? [] : rooms.value.map(room => room.id).filter(id => !selected.value.includes(id)),
  } : {}
  if (await run('plugin', {
    name: props.plugin.name, op: 'save', settings: data.changes, revision: data.revision, ...scope,
    ...(overrides.value?.dirty ? {room_overrides: overrides.value.edits} : {}),
  }, '插件设置已保存')) resetAll()
}
async function remove() {
  const {name, title} = props.plugin
  const revision = state.value.revision
  if (!await ask({
    title: '移除本地插件？', body: '将移除「' + title + '」。如需暂时关闭功能，可选择停用。',
    ok: '移除插件', danger: true,
  })) return
  if (await run('plugin', {name, op: 'remove', revision}, '已移除本地插件')) emit('close')
}
</script>

<template>
  <Sheet wide :title="plugin.title" @close="close">
    <div class="row wrap">
      <span class="mark" :class="plugin.state">{{ pluginLabels[plugin.state] }}</span>
      <small>{{ [plugin.source === 'local' ? '本地安装' : '内置', plugin.version, plugin.name].filter(Boolean).join(' · ') }}</small>
    </div>
    <p>{{ plugin.description }}</p>
    <div v-if="draining" class="callout">已停止接收新任务。手上的任务完成后，插件会自动停用。</div>
    <div v-if="plugin.error" class="callout error">{{ plugin.error }}</div>
    <div v-else-if="plugin.missing.length" class="callout error">缺少依赖　{{ plugin.missing.join('、') }}</div>
    <div v-if="plugin.scope_note && !dirty" class="callout">{{ plugin.scope_note }}</div>
    <div v-else-if="contextualError" class="callout error" role="alert">{{ contextualError }}</div>
    <div class="tabs" aria-label="插件详情">
      <button v-for="name in tabs" :key="name" :aria-pressed="tab === name"
        @click="tab = name">{{ name }}</button>
    </div>
    <div v-if="tab === '运行状态'" class="stack">
      <div class="row wrap">
        <button :disabled="busy || dirty" :class="{primary: !plugin.enabled}" @click="emit('toggle')">
          {{ draining ? '正在停用' : plugin.enabled ? '停用插件' : '启用插件' }}
        </button>
        <button :disabled="busy || dirty || !plugin.enabled" @click="run('plugin', {
          op: 'reload', name: plugin.name, revision: state.revision,
        }, '插件已重载')"><RefreshCw/>重载</button>
      </div>
      <dl class="facts">
        <dt>配置</dt><dd>{{ plugin.enabled ? '已启用' : '已停用' }}</dd>
        <dt>实际运行</dt><dd>{{ draining ? '正在完成已接任务' : plugin.active ? '运行中' : '未运行' }}</dd>
        <dt>依赖插件</dt><dd>{{ plugin.dependencies?.join('、') || '无' }}</dd>
        <dt>后端能力</dt><dd>{{ plugin.requires.join('、') || '无' }}</dd>
        <template v-if="plugin.enabled && plugin.effective_rooms">
          <dt>生效群聊</dt><dd>{{ effective.join('、') || '无' }}</dd>
        </template>
        <template v-if="mode"><dt>可用成员</dt><dd>{{ saved.sender_scope || mode.default }}</dd></template>
        <dt>提供能力</dt><dd>{{ plugin.provides.join('、') || '无' }}</dd>
        <dt>已处理</dt><dd>{{ number(plugin.handled) }}</dd>
        <dt>已丢弃</dt><dd>{{ number(plugin.dropped) }}</dd>
        <dt>出错</dt><dd>{{ number(plugin.errors) }}</dd>
        <template v-if="plugin.messages_pending != null">
          <dt>未完成消息</dt><dd>{{ number(plugin.messages_pending) }}</dd>
          <dt>服务借用中</dt><dd>{{ plugin.borrowed }}</dd>
          <dt>模型请求</dt><dd>{{ plugin.model_requests }}</dd>
          <dt>上次回调</dt><dd>{{ plugin.last_callback_at ? plugin.last_callback_at.slice(5, 19).replace('-', '/').replace('T', ' ') : '—' }}</dd>
          <dt>回调耗时</dt><dd>{{ plugin.last_callback_ms != null && plugin.last_callback_ms < 1 ? '不到 1 毫秒' : duration(plugin.last_callback_ms) }}</dd>
        </template>
      </dl>
      <small v-if="plugin.messages_pending != null">从本次加载起统计。未完成消息含排队和执行中的回调。模型请求含语言模型和判断器，按客户端所属插件计数。借用其他插件的客户端时，计入对方。消息回调结束后，后台任务仍可能在运行。查看完整等待时间请打开「回复追踪」。</small>
      <div v-if="plugin.source === 'local'" class="row wrap between">
        <button :disabled="busy || dirty" @click="upgrade = true"><ArrowUpCircle/>升级插件</button>
        <button class="link negative" :disabled="busy || dirty" @click="remove"><Trash2/>移除插件</button>
      </div>
      <small v-if="dirty">请先保存或撤销修改，再执行运行操作。</small>
    </div>
    <div v-if="tab === '适用群聊'" class="stack">
      <div class="field">
        <label for="scope">群聊范围</label>
        <select id="scope" v-model="limited" :disabled="busy">
          <option :value="false">包括以后新增的群</option>
          <option :value="true">仅指定群聊</option>
        </select>
        <small>{{ limited ? '将来新增的群默认禁用此插件。' : '取消勾选可排除个别群，将来新增的群默认使用此插件。' }}</small>
        <small>全局停用的群不会接收消息。没有启用群时插件不会处理群聊。</small>
      </div>
      <div v-if="rooms.length" class="divided">
        <div class="row between">
          <strong>已选择 {{ selected.length }} / {{ rooms.length }}</strong>
          <button class="link" :disabled="busy" @click="selected = selected.length === rooms.length ? [] : rooms.map(r => r.id)">
            {{ selected.length === rooms.length ? '取消全选' : '全选' }}
          </button>
        </div>
        <label v-for="group in rooms" :key="group.id" class="check item">
          <input v-model="selected" type="checkbox" :value="group.id" :disabled="busy">
          <span class="grow">{{ group.name }}<small v-if="group.name !== group.id" class="block">{{ group.id }}</small></span>
          <small>{{ group.hint }}</small>
        </label>
      </div>
      <Empty v-else title="还没有添加群聊"/>
      <p v-if="scopeError" role="alert" class="negative">仅指定群聊时，请至少选择一个群。</p>
      <fieldset v-if="mode && memberList" class="stack" :disabled="busy">
        <FieldInput v-model="values.sender_scope" :field="mode"/>
        <small v-if="values.sender_scope === '仅维护者' && !state.config['wechat.owner']" class="negative">
          尚未设置维护者。仅维护者模式下将无人可以使用此插件。
        </small>
        <template v-if="values.sender_scope === '指定成员'">
          <FieldInput v-model="values.sender_ids" :field="memberList" :error="memberMissing ? '请至少指定一位可用成员。' : ''"/>
          <MemberPicker v-model="values.sender_ids" :rooms="selected"/>
        </template>
      </fieldset>
    </div>
    <form v-show="tab === '插件参数'" id="plugin-draft" class="stack form-area" @submit.prevent="submit">
      <small v-if="roomFields.length">这里是全局默认值。需要单独调整时，请打开「分群参数」。</small>
      <fieldset v-for="{title, items, common, hint} in sections" :key="title" class="stack" :disabled="busy">
        <div class="row between"><h3>{{ title }}</h3><small v-if="hint">{{ hint }}</small></div>
        <template v-for="field in items" :key="field.key">
          <ToolThresholds v-if="plugin.name === 'mention_chat' && field.key === 'tools'"
            v-model="values[field.key]" v-model:error="parameterError"/>
          <IdiomNames v-else-if="plugin.name === 'idiom_chain' && field.key === 'member_names'"
            v-model="values[field.key]" v-model:error="parameterError" :selected="selected"/>
          <FieldInput v-else-if="plugin.name === 'mention_chat' && field.key === 'contextual_rooms'"
            v-model="values[field.key]" :field="field" :hide-policy="common">
            <label v-for="room in contextualChoices" :key="room.id" class="check item">
              <input v-model="contextualRooms" type="checkbox" :name="field.key" :value="room.id"
                :disabled="!!room.hint && !contextualRooms.includes(room.id)">
              <span class="grow">{{ room.name }}<small v-if="room.name !== room.id" class="block">{{ room.id }}</small></span>
              <small v-if="room.hint">{{ room.hint }}</small>
            </label>
            <small v-if="!contextualChoices.length">还没有添加群聊。</small>
          </FieldInput>
          <FieldInput v-else v-model="values[field.key]" :field="field"
            :hide-policy="common" :saved="saved[field.key]" :error="validation.errors[field.key]"/>
        </template>
      </fieldset>
      <Empty v-if="!parameters.length" title="此插件没有附加参数"/>
    </form>
    <RoomOptions v-if="roomFields.length" v-show="tab === '分群参数'" ref="overrides"
      :fields="roomFields" :defaults="values" :selected="selected" :busy="busy" :saved="plugin.room_overrides || {}"/>
    <p v-if="overrides?.error" class="negative" role="alert">{{ overrides.error }}</p>
    <p v-if="parameterError" class="negative" role="alert">{{ parameterError }}</p>
    <p v-if="!validation.valid && tab !== '插件参数'" class="negative">请先修正插件参数。</p>
    <p v-if="memberMissing && tab !== '适用群聊'" class="negative">请在「适用群聊」指定可用成员。</p>
    <p v-if="scopeError && tab !== '适用群聊'" class="negative">请先选择适用群聊。</p>
    <template #actions>
      <SaveBar v-if="dirty || conflict" :dirty="dirty" :conflict="conflict" form="plugin-draft"
        :disabled="busy || invalid" @reset="resetAll"/>
      <button v-else @click="close">完成</button>
    </template>
    <PluginInstall v-if="upgrade" :plugin="plugin" @close="upgrade = false"/>
  </Sheet>
</template>
