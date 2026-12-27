<script setup lang="ts">
import { computed } from 'vue'
import type { Field } from '../api'
import { useConsole, useResult } from '../console'
import { fieldGroups, useDraft } from '../draft'
import AccountPicker from './AccountPicker.vue'
import FieldInput from './FieldInput.vue'
import SaveBar from './SaveBar.vue'

const props = defineProps<{group: string; bucket?: (field: Field) => string}>()
const emit = defineEmits<{saved: []}>()
const {state, pending, offline, post} = useConsole()
const {result: voices, load, error} = useResult<{choices: string[]}>()
function suggest(field: Field) {
  if (field.key === 'persona.voice' && !voices.value) void load(() => post('voice_choices', {}))
}
const {fields, values, saved, revision, dirty, validation, conflict, requiresStop, reset, save} = useDraft(
  () => state.value.fields.filter(field => (field.group || '系统') === props.group),
  () => state.value.config,
)
const sections = computed(() => fieldGroups(fields.value, props.bucket || (() => '')))
const rangeError = computed(() => {
  const data = values.value
  if (props.group === '定时') {
    if (Number(data['hourly_chat.start_hour']) >= Number(data['hourly_chat.end_hour'])) return '开始时刻要早于结束时刻。'
    for (const [period, label] of [['active', '白天'], ['evening', '晚间']]) {
      if (Number(data['hourly_chat.' + period + '_min_minutes']) > Number(data['hourly_chat.' + period + '_max_minutes'])) {
        return label + '最小间隔不能超过最大间隔。'
      }
    }
  }
  if (props.group === '聊天' && Number(data['text_send_delay.min_seconds']) > Number(data['text_send_delay.max_seconds'])) {
    return '每组最少秒数不能超过最多秒数。'
  }
  return ''
})
async function submit() {
  if (dirty.value && !rangeError.value && await save()) emit('saved')
}
defineExpose({dirty, conflict, revision, values})
</script>

<template>
  <form v-if="fields.length" class="stack form-area" @submit.prevent="submit">
    <fieldset v-for="{title, items, common, hint} in sections" :key="title" class="stack" :disabled="pending.has('save')">
      <div v-if="title || hint" class="row between">
        <h3 v-if="title">{{ title }}</h3><small v-if="hint">{{ hint }}</small>
      </div>
      <div class="field-grid">
        <template v-for="field in items" :key="field.key">
          <AccountPicker v-if="field.key === 'wechat.account'" v-model="values[field.key]" :field="field"
            :hide-policy="common" :busy="pending.has('save')"/>
          <FieldInput v-else-if="field.key === 'maintenance.default_room'" v-model="values[field.key]" :field="field" :hide-policy="common">
            <select v-model="values[field.key]" :aria-label="field.label" :name="field.key">
              <option value="">不指定默认群</option>
              <option v-for="g in state.groups.filter(g => g.enabled)" :key="g.id" :value="g.id">{{ g.name }} · {{ g.id }}</option>
            </select>
          </FieldInput>
          <FieldInput v-else v-model="values[field.key]" :field="field" @focusin="suggest(field)" :hide-policy="common" :saved="saved[field.key]"
            :suggestions="field.key === 'persona.voice' ? voices?.choices : undefined" :error="validation.errors[field.key]"/>
        </template>
      </div>
    </fieldset>
    <small v-if="error" role="alert">获取可用音色失败，可直接输入音色名。{{ error }}</small>
    <p v-if="rangeError" class="negative" role="alert">{{ rangeError }}</p>
    <SaveBar :dirty="dirty" :conflict="conflict" :requires-stop="requiresStop"
      :disabled="!!rangeError || !validation.valid || pending.has('save') || !!offline"
      @reset="reset"/>
  </form>
  <p v-else class="muted">当前版本没有可编辑的{{ group }}设置。</p>
</template>
