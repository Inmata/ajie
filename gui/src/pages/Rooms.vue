<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowUpRight, Pencil, Plus, ShieldCheck, Trash2, UsersRound } from '@lucide/vue'
import { useConsole } from '../console'
import { idPattern, matches, roomName, trimRoom } from '../format'
import type { Room } from '../api'
import Sheet from '../common/Sheet.vue'
import Search from '../common/Search.vue'
import Empty from '../common/Empty.vue'
import Members from '../common/Members.vue'
import RoomVoice from '../common/RoomVoice.vue'
import RuntimeControls from '../common/RuntimeControls.vue'

const {state, room, pending, ask, go, run, discard} = useConsole()
const voice = ref<InstanceType<typeof RoomVoice>>()
const query = ref('')
const groups = computed(() => state.value.groups.filter(group => matches(query.value, group.name, group.id)))
const selected = computed(() => state.value.groups.find(group => group.id === room.value))
const edit = ref<Room>()
const original = ref('')
const revision = ref('')
const saving = computed(() => pending.has('save'))
const duplicate = computed(() => !original.value && state.value.groups.some(group => group.id === edit.value?.id))
const editNeedsStop = computed(() => {
  if (!state.value.running || !edit.value) return false
  const current = state.value.groups.find(group => group.id === original.value)
  return edit.value.enabled !== !!current?.enabled || (edit.value.enabled && edit.value.images !== current?.images)
})

function open(group?: Room) {
  edit.value = group ? trimRoom(group) : {id: '', name: '', enabled: false, images: true}
  original.value = group?.id || ''
  revision.value = state.value.revision
}

function canSelect(target: string) {
  return target === room.value || !voice.value?.dirty || discard()
}

async function select(target: string) {
  if (await canSelect(target)) room.value = target
}

async function save(group: Room, version: string) {
  if (!group.enabled && state.value.config['logs.trace'] && state.value.config['members.history_enabled']
    && state.value.groups.some(g => g.id === group.id && g.enabled) && !await ask({
      title: '停用群聊？', body: '会保留成员绑定，并清除该群的回复追踪现场、收藏、待办和微信收件记录。',
      ok: '停用并清除', danger: true,
    })) return
  const affectsSelection = edit.value || group.id === room.value
  if (affectsSelection && !await canSelect(group.enabled ? group.id : '')) return
  const groups = state.value.groups.map(trimRoom)
  const index = groups.findIndex(item => item.id === group.id)
  if (index === -1) groups.push(group)
  else groups[index] = group
  if (await run('save', {groups, revision: version, changes: {}}, '群设置已保存') && edit.value) {
    room.value = group.id
    edit.value = undefined
    query.value = ''
  }
}
async function remove() {
  const group = selected.value!
  const version = state.value.revision
  if (!await ask({
    title: '移除群聊？', body: '将从配置中移除「' + roomName(group) + '」及其成员绑定，并清除该群的回复追踪现场、收藏、待办和微信收件记录。',
    ok: '移除群聊', danger: true,
  })) return
  const groups = state.value.groups.filter(g => g.id !== group.id).map(trimRoom)
  await run('save', {groups, revision: version, changes: {}}, '已移除群聊')
}
</script>

<template>
  <div class="row between wrap">
    <p>只接收已启用群的消息，停用后保留成员绑定。</p>
    <button class="primary" :disabled="saving" @click="open()"><Plus/>添加群聊</button>
  </div>
  <div v-if="state.running" class="callout room-pause row wrap">
    <span class="grow">更改群收发范围前请先停止服务。运行中仍可修改群名、添加或移除未启用的群。</span>
    <RuntimeControls stop-only/>
  </div>
  <div class="split rooms-grid">
    <aside class="panel padded stack">
      <h2>群聊 <small>{{ state.groups.length }}</small></h2>
      <Search v-model="query" label="查找群名或群 ID"/>
      <div v-if="groups.length" class="room-list">
        <div v-for="group in groups" :key="group.id" class="row room-item" :class="{selected: group.id === room}">
          <button class="grow" :aria-pressed="group.id === room" :title="roomName(group) + ' · ' + group.id"
            @click="select(group.id)">
            <UsersRound/>
            <span class="grow">
              <strong class="ellipsis block">{{ roomName(group) }}</strong>
              <small class="room-caption">
                <span>{{ group.members }} 位成员</span>
                <span v-if="group.name && group.name !== group.id" :title="group.id">#{{ group.id.split('@')[0]?.slice(-4) }}</span>
              </small>
            </span>
          </button>
          <input type="checkbox" role="switch" class="toggle" :checked="group.enabled" :disabled="state.running || saving"
            :aria-label="'启用' + roomName(group)" @click.prevent="save({...trimRoom(group), enabled: !group.enabled}, state.revision)">
        </div>
      </div>
      <Empty v-else :title="query ? '没有找到这个群' : '还没有添加群聊'"/>
      <div class="owner stack compact">
        <h3 class="row"><ShieldCheck/>私聊管理</h3>
        <code>{{ state.config['wechat.owner'] || '尚未指定维护者' }}</code>
        <button class="link" @click="go('settings', '微信')">账号与管理权限<ArrowUpRight/></button>
      </div>
    </aside>
    <section class="panel padded stack">
      <template v-if="selected">
        <div class="row wrap">
          <div class="grow">
            <h2>{{ roomName(selected) }}</h2>
            <small>{{ selected.id }} · {{ selected.enabled ? '已启用' : '已停用' }}{{ !selected.images ? ' · 不下载图片' : '' }}</small>
          </div>
          <button :disabled="saving" @click="open(selected)"><Pencil/>编辑群聊</button>
          <button class="icon negative" aria-label="移除群聊" :disabled="saving || (state.running && selected.enabled)"
            @click="remove"><Trash2/></button>
        </div>
        <Empty v-if="!selected.enabled" title="此群已停用" hint="启用群聊后，可查看成员档案并修改绑定。"/>
        <Empty v-else-if="!state.config['wechat.account']" title="请先设置机器人微信 ID" hint="成员资料按微信账号分开保存。">
          <button @click="go('settings', '微信')">设置账号</button>
        </Empty>
        <template v-else>
          <RoomVoice ref="voice" :key="'voice-' + selected.id" :room="selected.id"/>
          <Members :key="selected.id" :room="selected.id"/>
        </template>
      </template>
      <Empty v-else title="添加第一个群聊" hint="输入群 ID 后，就能在这里管理成员、别名和关系。">
        <button :disabled="saving" @click="open()"><Plus/>添加群聊</button>
      </Empty>
    </section>
  </div>
  <Sheet v-if="edit" :title="original ? '编辑群聊' : '添加群聊'" @close="!saving && (edit = undefined)">
    <form id="room-edit" class="stack" @submit.prevent="!duplicate && !editNeedsStop && save(edit!, revision)">
      <div class="field">
        <label for="room-id">群 ID</label>
        <input id="room-id" v-model.trim="edit.id" required :disabled="saving" :readonly="!!original" :pattern="idPattern"
          maxlength="127" placeholder="数字加 @chatroom" title="请填写数字加 @chatroom">
        <small v-if="duplicate" role="alert" class="negative">这个群已在列表中。</small>
      </div>
      <div class="field">
        <label for="room-name">群名称</label>
        <input id="room-name" v-model.trim="edit.name" :disabled="saving" maxlength="128" placeholder="留空显示群 ID">
      </div>
      <label class="check"><input v-model="edit.enabled" type="checkbox" class="toggle" role="switch" :disabled="saving">启用此群</label>
      <div class="field">
        <label class="check"><input v-model="edit.images" type="checkbox" class="toggle" role="switch" :disabled="saving">接收群图片</label>
        <small>只在本群启用时生效。关闭后不下载新图片，文字消息照常接收。</small>
      </div>
      <div v-if="editNeedsStop" class="callout room-pause row wrap">
        <span class="grow">请先停止服务。群聊草稿会保留，停止后可继续编辑并保存。</span>
        <RuntimeControls stop-only/>
      </div>
    </form>
    <template #actions>
      <button :disabled="saving" @click="edit = undefined">取消</button>
      <button class="primary" type="submit" form="room-edit" :disabled="saving || duplicate || editNeedsStop">
        {{ saving ? '正在保存…' : '保存群聊' }}
      </button>
    </template>
  </Sheet>
</template>

<style scoped>
.room-pause { background: var(--hover); color: var(--ink); }
.room-caption { display: flex; gap: 7px; flex-wrap: wrap; font-variant-numeric: tabular-nums; }
.room-caption > span { white-space: nowrap; }
@media (min-width: 820px) and (max-width: 1080px) {
  .room-caption { font-size: 12px; gap: 0 5px; }
}
</style>
