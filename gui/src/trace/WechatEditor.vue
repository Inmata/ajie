<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import type { WechatObservation } from '../api'
import { useConsole } from '../console'
import Sheet from '../common/Sheet.vue'
import { precisionLabels, timestamp, zone } from './display'

const props = defineProps<{observation: WechatObservation | null; taskTime: string; busy: boolean}>()
const emit = defineEmits<{close: []; save: [WechatObservation | null]}>()
const {ask} = useConsole()
const source = props.observation
const tz = ref(zone(source?.sent || props.taskTime))
const precision = ref<WechatObservation['precision']>(source?.precision || 'second')
const noAnswer = ref(source?.no_answer || false)
const step = computed(() => ({minute: 60, second: 1, millisecond: 0.001})[precision.value])
const fields = [
  ['sent', '发出艾特'], ['progress', '收到进度提醒'], ['first', '收到第一条正文'], ['complete', '收齐全部正文'],
] as const
type Key = typeof fields[number][0]
const times = reactive({sent: '', progress: '', first: '', complete: ''})
for (const [key] of fields) times[key] = timestamp(source?.[key] || null, precision.value).replace('—', '').replace(' ', 'T')
watch(precision, value => {
  const length = {minute: 16, second: 19, millisecond: 23}[value]
  for (const [key] of fields) times[key] = times[key].slice(0, length)
})
const visible = computed(() => noAnswer.value ? fields.slice(0, 2) : fields)
const error = ref('')
function iso(key: Key) {
  let value = times[key]
  if (!value) return null
  if (precision.value === 'minute') value = value.slice(0, 16)
  if (value.length === 16) value += ':00'
  if (precision.value === 'second') value = value.slice(0, 19)
  if (precision.value === 'millisecond') value = (value.includes('.') ? value : value + '.').padEnd(23, '0')
  return value + tz.value
}
function submit() {
  if (!/^[+-](?:(?:0\d|1[0-3]):[0-5]\d|14:00)$/.test(tz.value)) {
    error.value = '请填写同一时区的偏移量，例如 +08:00。'
    return
  }
  const sent = iso('sent')
  const progress = iso('progress')
  const first = noAnswer.value ? null : iso('first')
  const complete = noAnswer.value ? null : iso('complete')
  if (!sent || (!first && !noAnswer.value)) {
    error.value = '请填发出时间，再填首答时间或勾选未收到正文。'
    return
  }
  const actual = [sent, progress, first, complete].filter((at): at is string => !!at).map(at => Date.parse(at))
  if (actual.some((at, i) => !Number.isFinite(at) || i > 0 && at < actual[i - 1]!)) {
    error.value = '请核对发出、提醒、首答和收齐的先后顺序。跨零点请同时修改日期。'
    return
  }
  error.value = ''
  emit('save', {sent, progress, first, complete, precision: precision.value, no_answer: noAnswer.value})
}
async function clear() {
  if (await ask({
    title: '清除微信记录？', body: '将移除这条回复的实收时间和未收到标记。后台记录会保留。', ok: '清除记录', danger: true,
  })) emit('save', null)
}
</script>

<template>
  <Sheet wide title="登记发起人微信时间" @close="emit('close')">
    <p>对照发起人的微信聊天记录，填写同一条艾特的发出和收件时间。第一条实际答复算首答，“已收到”等提醒另填。</p>
    <form id="wechat-editor" class="stack" autocomplete="off" @submit.prevent="submit">
      <fieldset class="stack" :disabled="busy">
        <div class="settings">
          <label class="field">记录精度
            <select v-model="precision" aria-label="记录精度">
              <option v-for="(title, key) in precisionLabels" :key="key" :value="key">{{ title }}</option>
            </select>
          </label>
          <label class="field">统一时区（UTC 偏移）
            <input v-model.trim="tz" aria-label="统一时区" placeholder="+08:00" required maxlength="6">
          </label>
        </div>
        <label class="check"><input v-model="noAnswer" type="checkbox" name="no_answer">未收到正文</label>
        <label v-for="[key, title] in visible" :key="key" class="field">
          <span>{{ title }}<small v-if="key === 'progress' || key === 'complete'">　选填</small></span>
          <input v-model="times[key]" :name="key" type="datetime-local" :step="step"
            :required="key === 'sent' || key === 'first'" :aria-label="title">
        </label>
        <small>各项按所选精度保存，允许同刻。没有看到提醒或无法确定收齐时间时可以留空。</small>
      </fieldset>
      <p v-if="error" class="callout error" role="alert">{{ error }}</p>
    </form>
    <template #actions>
      <button v-if="observation" class="link negative push-left" :disabled="busy" @click="clear">清除微信记录</button>
      <button @click="emit('close')">取消</button>
      <button type="submit" form="wechat-editor" class="primary" :disabled="busy">保存微信记录</button>
    </template>
  </Sheet>
</template>

<style scoped>
.settings { display: grid; grid-template-columns: 1fr 1.3fr; gap: 14px; }
.field { font-size: 14px; }
.field small, input, select { font-weight: 400; }
@media (max-width: 450px) { .settings { grid-template-columns: 1fr; } }
</style>
