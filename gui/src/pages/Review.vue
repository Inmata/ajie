<script setup lang="ts">
import { computed, nextTick, ref, shallowRef } from 'vue'
import { ArrowLeft, ArrowRight, Check, Download, FileInput, FileUp, LockKeyhole, Undo2, Vote as Ballot } from '@lucide/vue'
import { guardChanges, useConsole } from '../console'
import { exportProgress, options, readPacket, readProgress, type Review, type Vote } from '../review'
import ReviewAnswer from '../common/ReviewAnswer.vue'

const {ask, notify} = useConsole()
const sides = ['A', 'B'] as const
const picker = ref<HTMLInputElement>()
const progress = ref<HTMLInputElement>()
const header = ref<HTMLElement>()
const items = shallowRef<Review[]>([])
const current = ref(0)
const votes = ref<Vote[]>([])
const busy = ref(false)
const dirty = ref(false)
const item = computed(() => items.value[current.value])
const choice = computed(() => votes.value[current.value])
const remaining = computed(() => votes.value.filter(choice => choice === null).length)
const skipped = computed(() => votes.value.filter(choice => choice === 'skip').length)
const completed = computed(() => items.value.length - remaining.value - skipped.value)
guardChanges(() => dirty.value)

async function read(event: Event, resume: boolean) {
  const target = event.target as HTMLInputElement
  const file = target.files?.[0]
  target.value = ''
  if (!file) return
  busy.value = true
  try {
    const source = await file.text()
    const selection = resume ? items.value : readPacket(source)
    const restored = resume ? readProgress(source, selection) : null
    if (dirty.value && !await ask({
      title: '替换当前投票进度？', body: '当前改动还没有导出。继续读取会清除本页的投票记录。', ok: '替换进度', danger: true,
    })) return
    items.value = selection
    votes.value = restored?.votes || selection.map(() => null)
    current.value = restored?.current ?? 0
    dirty.value = false
    if (restored) notify('已恢复 ' + new Date(restored.saved).toLocaleString('zh-CN') + ' 的进度')
    await nextTick()
    header.value?.focus({preventScroll: true})
  } catch (error) {
    notify(error instanceof Error ? error.message : '读取文件失败，请检查本机文件。', true)
  } finally {
    busy.value = false
  }
}
function choose(vote: Vote) {
  if (vote === choice.value) return
  votes.value[current.value] = vote
  dirty.value = true
}
function move(index: number) {
  current.value = index
  header.value?.scrollIntoView({block: 'start'})
  header.value?.focus({preventScroll: true})
}
function nextUnrated() {
  const next = votes.value.indexOf(null, current.value + 1)
  move(next === -1 ? votes.value.indexOf(null) : next)
}
function save() {
  const data = exportProgress(items.value, votes.value, current.value)
  const blob = new Blob([JSON.stringify(data, null, 2)], {type: 'application/json'})
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = 'ajie-votes-' + data.saved_at.replace(/[:.]/g, '-') + '.json'
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  dirty.value = false
  notify('已请求下载进度，请确认文件保存后再离开。')
}
</script>

<template>
  <input ref="picker" hidden type="file" accept=".jsonl,application/x-ndjson" aria-label="读取评审包"
    @change="read($event, false)">
  <input ref="progress" hidden type="file" accept=".json,application/json" aria-label="读取投票进度"
    @change="read($event, true)">
  <section v-if="!item" class="panel padded review-intro stack">
    <div class="mark-tile"><Ballot/></div>
    <h2>这一次，你更喜欢哪份回答？</h2>
    <p>打开 Ajie Eval 生成的匿名评审包，按题比较 A 和 B。可随时导出进度，下次打开同一个包继续。</p>
    <button class="primary" :disabled="busy" @click="picker?.click()"><FileInput/>打开评审包</button>
    <small>选择 review-1.jsonl 或 review-2.jsonl，每次只看一轮。</small>
    <small class="row"><LockKeyhole/>文件只在本页读取，不会上传。导出的进度不含聊天正文。</small>
  </section>
  <template v-else>
    <div class="row wrap between">
      <div>
        <strong>已投 {{ completed }} / {{ items.length }}</strong>
        <small>　跳过 {{ skipped }}　待评 {{ remaining }}</small>
      </div>
      <div class="row wrap">
        <button :disabled="busy" @click="picker?.click()"><FileInput/>更换评审包</button>
        <button :disabled="busy" @click="progress?.click()"><FileUp/>载入进度</button>
        <button class="primary" :disabled="busy" @click="save"><Download/>导出进度</button>
      </div>
    </div>
    <section ref="header" class="panel padded stack review-prompt" tabindex="-1">
      <div class="row wrap between">
        <div class="row filters">
          <select aria-label="选择评审题目" :value="current" @change="move(Number(($event.target as HTMLSelectElement).value))">
            <option v-for="(entry, index) in items" :key="entry.ticket" :value="index">
              第 {{ index + 1 }} 题 · {{ votes[index] ? options[votes[index]!] : '待评' }}
            </option>
          </select>
          <small>共 {{ item.turns.length }} 轮</small>
        </div>
        <button class="link" :disabled="!remaining" @click="nextUnrated">下一道待评<ArrowRight/></button>
      </div>
      <div>
        <h3>对话背景</h3>
        <p class="preserve">{{ item.context }}</p>
      </div>
      <details :key="item.ticket">
        <summary>查看评审要点</summary>
        <p class="preserve"><strong>期待　</strong>{{ item.expect }}</p>
        <p class="preserve"><strong>避免　</strong>{{ item.avoid }}</p>
      </details>
    </section>
    <section v-for="(turn, index) in item.turns" :key="item.ticket + index" class="stack review-turn">
      <div class="row">
        <span class="round-number">{{ index + 1 }}</span>
        <h2 class="preserve">{{ turn }}</h2>
      </div>
      <div class="answer-pair panel">
        <ReviewAnswer v-for="side in sides" :key="side" :side="side" :turn="item[side][index]!"/>
      </div>
    </section>
    <div class="panel vote-box stack compact">
      <div class="row wrap between">
        <strong>整题偏好</strong>
        <small role="status">{{ choice ? '已选' + options[choice] : '证据不足可跳过' }}{{ dirty ? ' · 有未导出的改动' : '' }}</small>
      </div>
      <div class="vote-choices" role="group" aria-label="整题偏好">
        <button v-for="(label, key) in options" :key="key" :aria-pressed="choice === key"
          :disabled="busy" @click="choose(key)"><Check v-if="choice === key"/>{{ label }}</button>
      </div>
      <div class="row between">
        <button class="link" :disabled="current === 0 || busy" @click="move(current - 1)"><ArrowLeft/>上一题</button>
        <button class="link" :disabled="!choice || busy" @click="choose(null)"><Undo2/>撤销选择</button>
        <button v-if="current + 1 < items.length" class="link" :disabled="busy" @click="move(current + 1)">下一题<ArrowRight/></button>
        <button v-else class="link" :disabled="busy" @click="save"><Download/>导出进度</button>
      </div>
    </div>
  </template>
</template>

<style scoped>
.review-intro { align-items: flex-start; padding: clamp(24px, 4vw, 50px); }
.review-intro h2 { font-size: clamp(20px, 2.1vw, 28px); }
.review-intro p { max-width: 32em; }
.mark-tile, .round-number {
  display: grid;
  flex: none;
  place-items: center;
  width: 42px;
  height: 42px;
  border-radius: 13px;
  background: var(--wash);
  color: var(--brand);
}
.mark-tile svg { width: 23px; height: 23px; }
.round-number { width: 28px; height: 28px; border-radius: 8px; font-weight: bold; }
.review-prompt { gap: 12px; scroll-margin-block-start: 12px; }
.review-prompt p { margin-top: 4px; }
.review-prompt details { border-top: 1px solid var(--hair); padding-top: 10px; }
.review-prompt summary, .answer-pair :deep(summary) { cursor: pointer; color: var(--brand); font-size: 13px; }
.review-turn { gap: 10px; }
.review-turn h2 { font-size: 15px; }
.answer-pair { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
.review-answer { padding: var(--pad); gap: 12px; overflow-wrap: anywhere; }
.review-answer + .review-answer { border-left: 1px solid var(--hair); }
.review-answer :deep(h3) { color: var(--brand); font-size: 19px; }
.review-answer :deep(.review-event strong) { color: var(--muted); font-size: 12.5px; }
.review-answer :deep(.review-event p) { color: var(--ink); line-height: 1.75; margin-top: 3px; }
.review-answer :deep(.facts) { margin-top: 10px; gap: 4px 10px; }
.vote-box {
  position: sticky;
  bottom: 10px;
  padding: 13px var(--pad) 7px;
  border-color: var(--border);
  box-shadow: 0 6px 24px #16384412;
}
.vote-choices { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 9px; }
.vote-choices button[aria-pressed=true] { background: var(--button); border-color: var(--button); color: var(--on-button); }
@media (max-width: 640px) {
  .answer-pair { grid-template-columns: minmax(0, 1fr); }
  .review-answer + .review-answer { border-left: none; border-top: 1px solid var(--hair); }
  .vote-box { padding: 10px 10px 5px; bottom: 4px; }
  .vote-choices { gap: 4px; }
  .vote-choices button { padding-inline: 3px; font-size: 12.5px; }
  .vote-choices svg { display: none; }
}
</style>
