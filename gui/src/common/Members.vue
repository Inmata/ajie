<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronRight, Link2Off, Plus, UserRoundPlus, X } from '@lucide/vue'
import { useConsole, useResult } from '../console'
import type { Input, Person, Relation } from '../api'
import Search from './Search.vue'
import Empty from './Empty.vue'
import Sheet from './Sheet.vue'

const props = defineProps<{room: string}>()
const { post, run, pending, ask, state, offline } = useConsole()
const query = ref('')
const {result, error, busy, load} = useResult<Person[]>()
const bind = ref(false)
const wxid = ref('')
const name = ref('')
const alias = ref('')
const id = ref<number>()
const selected = computed(() => result.value?.find(member => member.id === id.value))
const saving = computed(() => pending.has('person') || pending.has('change_member_voice'))
const voiceUnavailable = computed(() => {
  if (!selected.value?.wxid) return '请先为这位成员绑定微信 ID。'
  if (selected.value.wxid === state.value.account) return '不能给机器人自己设置固定语音。'
  if (!state.value.config['members.history_enabled']) return '语音回答需要先在设置中开启聊天记录。'
  const voice = state.value.plugins.find(item => item.name === 'voice_reply')
  if (!voice?.enabled) return '请先在插件中心启用「语音回答」。'
  if (voice.missing.length || voice.state === 'failed' || (state.value.running && !voice.active)) {
    return '「语音回答」暂时不可用，请到插件中心查看原因。'
  }
  if (!voice.effective_rooms?.includes(props.room)) return '请在插件中心把本群加入「语音回答」和「艾特对话」的适用群聊。'
  return ''
})
const relation = ref<Relation | ''>('')
const labels: Record<Relation, string> = {
  creator: '设为创造者', friend: '设为挚友', clear_creator: '解除创造者关系', clear_friend: '解除挚友关系',
}
const available = computed(() => Object.entries(labels).filter(([op]) => {
  const creator = selected.value?.relation === '创造者'
  const friend = selected.value?.relation === '挚友'
  return ({creator: !creator, friend: !friend, clear_creator: creator, clear_friend: friend})[op]
}))

function refresh() {
  return load(async () => (await post('people', {room: props.room, query: query.value.trim()})).items)
}
watch(query, value => { if (!value) void refresh() })
void refresh()

function open(member?: Person) {
  id.value = member?.id
  bind.value = !member
  name.value = member?.name || ''
  wxid.value = ''
  alias.value = ''
  relation.value = ''
}
function close() {
  id.value = undefined
  bind.value = false
}

async function change(action: Input<'person'>, finish = false) {
  if (!await run('person', action, '成员资料已更新')) return
  if (finish) close()
  if (query.value) query.value = ''
  else await refresh()
  alias.value = ''
  relation.value = ''
}
function saveName() {
  if (!name.value) return
  if (bind.value && wxid.value) void change({room: props.room, op: 'bind', name: name.value, wxid: wxid.value}, true)
  else if (selected.value) void change({room: props.room, op: 'rename', name: name.value, id: selected.value.id}, true)
}
async function remove(item?: string) {
  const member = selected.value!
  const action = item ? '移除别名' : '解除绑定'
  if (!await ask({
    title: action + '？',
    body: item ? '从「' + member.name + '」移除别名「' + item + '」。' : '解除「' + member.name + '」与 ' + member.wxid + ' 的绑定。',
    ok: action, danger: true,
  })) return
  const target = {room: props.room, id: member.id}
  if (item) await change({...target, op: 'alias', alias: '-' + item})
  else await change({...target, op: 'unbind'}, true)
}
async function setRelation() {
  const op = relation.value
  const member = selected.value!
  if (!op || !await ask({
    title: labels[op] + '？', body: '此操作会更新本群成员「' + member.name + '」与 A 姐的关系。', ok: labels[op],
    danger: op.startsWith('clear'),
  })) return
  await change({room: props.room, id: member.id, op})
}

async function toggleVoice() {
  const member = selected.value
  if (!member || voiceUnavailable.value || saving.value || offline.value || busy.value) return
  const room = props.room
  const enabled = !member.fixed_voice
  const updated = await run('change_member_voice', {room, id: member.id, wxid: member.wxid, enabled},
    `已为「${member.name}」${enabled ? '开启' : '关闭'}本群固定语音`, false)
  if (!updated || room !== props.room) return
  result.value = result.value?.map(item => item.id === member.id && item.wxid === member.wxid
    ? {...item, fixed_voice: updated.fixed_voice} : item)
}
</script>

<template>
  <div class="row between wrap">
    <div class="grow">
      <h3>成员与关系</h3>
      <small>点开成员可设置本群固定语音。</small>
    </div>
    <button @click="open()"><UserRoundPlus/>绑定成员</button>
  </div>
  <form class="row filters" @submit.prevent="refresh">
    <Search v-model="query" label="查找成员、别名或微信 ID"/>
    <button type="submit" :disabled="busy">查找</button>
  </form>
  <div v-if="error" role="alert" class="callout error">{{ error }}</div>
  <div v-else-if="result?.length" class="divided">
    <button v-for="member in result" :key="member.id" class="member-row" @click="open(member)">
      <span class="initial">{{ member.name.slice(0, 1) }}</span>
      <span class="grow">
        <strong>{{ member.name }}</strong>
        <small v-if="member.fixed_voice" class="voice-mark">固定语音</small>
        <small class="block">{{ member.wxid || '未绑定' }}{{ member.aliases.length ? ' · ' + member.aliases.join('、') : '' }}</small>
      </span>
      <span v-if="member.relation" class="badge active">{{ member.relation }}</span>
      <ChevronRight/>
    </button>
  </div>
  <p v-else-if="busy" role="status">正在查找成员…</p>
  <Empty v-else :title="query ? '未找到这位成员' : '还没有成员档案'"/>
  <Sheet v-if="bind || selected" :title="bind ? '绑定成员' : '成员资料'" @close="close">
    <form id="person-form" class="stack" @submit.prevent="saveName">
      <div v-if="bind" class="field">
        <label for="person-id">微信 ID</label>
        <input id="person-id" v-model.trim="wxid" required autocomplete="off">
      </div>
      <small v-else>{{ selected?.wxid }}</small>
      <div class="field">
        <label for="person-name">姓名</label>
        <input id="person-name" v-model.trim="name" required>
      </div>
    </form>
    <template v-if="selected">
      <div class="field fixed-voice">
        <label class="row between" for="fixed-voice">
          <span>本群固定语音</span>
          <input id="fixed-voice" type="checkbox" class="toggle" role="switch" :checked="!!selected.fixed_voice"
            aria-describedby="voice-detail" :disabled="!!voiceUnavailable || saving || busy || !!offline"
            @click.prevent="toggleVoice">
        </label>
        <small id="voice-detail">{{ voiceUnavailable || '开启后，回复这位成员时优先发语音，10 秒内再次回复会发文字。关闭后恢复原有回复偏好。' }}</small>
      </div>
      <h3>别名</h3>
      <div v-if="selected.aliases.length" class="row wrap">
        <button v-for="item in selected.aliases" :key="item" type="button" :aria-label="'移除别名' + item"
          :disabled="saving" @click="remove(item)">{{ item }}<X/></button>
      </div>
      <form class="row" @submit.prevent="alias && change({room, id: selected!.id, op: 'alias', alias: '+' + alias})">
        <input v-model.trim="alias" aria-label="新别名" placeholder="填写新别名" required>
        <button type="submit" :disabled="saving || !alias"><Plus/>添加</button>
      </form>
      <h3>当前关系 · {{ selected.relation || '普通成员' }}</h3>
      <div class="row">
        <select v-model="relation" aria-label="要更新的关系">
          <option value="">选择关系操作</option>
          <option v-for="[op, label] in available" :key="op" :value="op">{{ label }}</option>
        </select>
        <button :disabled="saving || !relation" @click="setRelation">应用</button>
      </div>
    </template>
    <template #actions>
      <button v-if="selected?.wxid" class="link negative push-left" :disabled="saving" @click="remove()">
        <Link2Off/>解除绑定
      </button>
      <button @click="close">关闭</button>
      <button class="primary" type="submit" form="person-form"
        :disabled="saving || !name || (bind ? !wxid : name === selected?.name)">
        {{ bind ? '绑定' : '保存姓名' }}
      </button>
    </template>
  </Sheet>
</template>

<style scoped>
.fixed-voice { border-block: 1px solid var(--hair); padding-block: 14px; }
.voice-mark { margin-left: 8px; color: var(--focus); white-space: nowrap; }
</style>
