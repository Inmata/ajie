<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RefreshCw, Undo2 } from '@lucide/vue'
import { useConsole, useResult } from '../console'
import type { PersonaChange, RoomPersona } from '../api'
import { roomName } from '../format'
import Empty from './Empty.vue'
import Sheet from './Sheet.vue'

const emit = defineEmits<{close: []}>()
const {state, room, post, run, ask, pending} = useConsole()
const {result, error, busy, load} = useResult<RoomPersona>()
const groups = computed(() => state.value.groups.filter(g => g.enabled))
const current = computed(() => groups.value.find(g => g.id === room.value))
const draft = ref('')
const dirty = computed(() => !!result.value && draft.value.trim() !== result.value.supplement)
const generating = computed(() => pending.has('preview_room_persona'))
const saving = computed(() => pending.has('change_room_persona') || generating.value)
const canPreview = computed(() => state.value.config['members.history_enabled'] && !state.value.config['members.daily_clear'])
const summary = ref('')
const labels: Record<string, string> = {manual: '管理台编辑', derived: '后台归纳', console: '手动归纳'}
const versionName = (v: number) => v ? '第 ' + v + ' 版' : '基准人格'

function refresh() {
  return load(current.value && state.value.account ? () => post('room_persona', {room: room.value}) : undefined)
}
watch(groups, list => {
  if (!current.value && list.length) room.value = list[0]!.id
}, {immediate: true})
watch([room, () => current.value?.id, () => state.value.account], refresh, {immediate: true})
watch(result, value => {
  draft.value = value?.supplement || ''
  summary.value = ''
})

async function preview() {
  if (!current.value || !result.value || dirty.value || saving.value) return
  const target = room.value
  const revision = result.value.revision
  const days = state.value.config['memory.persona_days']
  if (!await ask({
    title: '用本群的聊天试生成补充？',
    body: '将统计「' + roomName(current.value) + '」近 ' + days + ' 天的发言，把词频和隐去已知人名的短句样本发给学习模型，再用判断服务筛查。样本仍可能包含私密内容。结果只填入草稿。',
    ok: '确认试生成',
  })) return
  const next = await run('preview_room_persona', {room: target, revision}, '', false)
  if (!next || room.value !== target) return
  draft.value = next.text
  summary.value = '参考 ' + next.count + ' 条发言，保留 ' + next.kept + ' 项。' +
    (dirty.value ? '草稿可编辑，保存后生效。' : '和当前补充相同。')
}

async function close() {
  if (saving.value) return
  if (!dirty.value || await ask({title: '放弃未保存的群人格？', body: '草稿会被丢弃，已保存版本保持不变。',
    ok: '放弃修改', danger: true})) emit('close')
}

async function change(operation: PersonaChange) {
  if (!current.value || !result.value || saving.value) return
  const target = room.value
  const revision = result.value.revision
  if (operation.op !== 'save') {
    const name = operation.op === 'rollback' ? '上一版' : versionName(operation.version)
    if (!await ask({title: '切换到' + name + '？',
      body: '仅更改「' + roomName(current.value) + '」的群人格补充。保留每个已存版本，随时可以切回。',
      ok: '确认切换'})) return
  }
  const updated = await run('change_room_persona', {room: target, revision, ...operation}, '已更新群人格', false)
  if (updated && target === room.value) await refresh()
}
</script>

<template>
  <Sheet title="各群人格与历史版本" wide @close="close">
    <Empty v-if="!state.account" title="请先设置机器人微信 ID" hint="人格补充按账号和群分开保存。"/>
    <Empty v-else-if="!groups.length" title="还没有启用的群聊" hint="请先在群聊管理中启用群聊。"/>
    <template v-else>
      <div class="row">
        <select v-model="room" class="grow" aria-label="人格所属群" :disabled="dirty || saving">
          <option v-for="g in groups" :key="g.id" :value="g.id">{{ roomName(g) }}</option>
        </select>
        <button class="icon" aria-label="刷新群人格" :disabled="busy || dirty || saving" @click="refresh">
          <RefreshCw/>
        </button>
      </div>
      <p v-if="busy" role="status">正在读取群人格…</p>
      <p v-else-if="error" role="alert" class="callout error">{{ error }}</p>
      <template v-else-if="result">
        <div class="row between wrap">
          <h3>当前生效 · {{ versionName(result.version) }}</h3>
          <button v-if="result.version" :disabled="dirty || saving" @click="change({op: 'rollback'})">
            <Undo2/>恢复上一版
          </button>
        </div>
        <dl class="facts">
          <dt>自称</dt><dd>{{ result.spoken_name }} · {{ result.voice }}</dd>
          <dt>创造者</dt><dd>{{ result.creator || '未设置' }}</dd>
          <dt>挚友</dt><dd>{{ result.friend || '未设置' }}</dd>
        </dl>
        <details class="learning">
          <summary>查看普通群聊回复时的人格文本</summary>
          <p class="preserve">{{ result.prompt }}</p>
        </details>
        <form class="field" @submit.prevent="change({op: 'save', text: draft.trim()})">
          <div class="row wrap between">
            <label for="room-persona">本群人格补充</label>
            <button type="button" :disabled="!canPreview || dirty || saving" @click="preview">
              {{ generating ? '正在归纳…' : '试生成补充' }}
            </button>
          </div>
          <small v-if="!canPreview">试生成需要保存聊天记录，并关闭每日清空。</small>
          <small v-else-if="summary" role="status">{{ summary }}</small>
          <textarea id="room-persona" v-model="draft" @input="summary = ''" :maxlength="result.max_chars" :disabled="saving" rows="5"
            placeholder="当前使用基准人格，可以在这里添加本群的习惯和说话方式。"/>
          <div class="row wrap between">
            <small>{{ draft.length }} / {{ result.max_chars }} 字</small>
            <div class="row">
              <button v-if="dirty" type="button" :disabled="saving" @click="draft = result.supplement; summary = ''">取消修改</button>
              <button class="primary" type="submit" :disabled="!dirty || !draft.trim() || saving">保存为新版本</button>
            </div>
          </div>
        </form>
        <section class="stack compact">
          <h3>群人格历史</h3>
          <small>切换只影响本群补充。全局设定、音色和人物关系保持不变。</small>
          <div class="divided">
            <article v-for="v in result.versions" :key="v.version" class="item stack compact">
              <div class="row wrap between">
                <strong>{{ versionName(v.version) }}</strong>
                <small class="grow">{{ labels[v.source] || '来源未知' }} · {{ v.created_at }}</small>
                <span v-if="v.version === result.version" class="mark active">当前生效</span>
                <button v-else :aria-label="'启用' + versionName(v.version)" :disabled="!v.text || dirty || saving"
                  @click="change({op: 'activate', version: v.version})">启用</button>
              </div>
              <p class="preserve">{{ v.text || '此版本内容不可用' }}</p>
            </article>
            <div class="item row between">
              <strong>基准人格</strong>
              <span v-if="!result.version" class="mark active">当前生效</span>
              <button v-else :disabled="dirty || saving" @click="change({op: 'activate', version: 0})">恢复基准人格</button>
            </div>
          </div>
        </section>
      </template>
    </template>
  </Sheet>
</template>
