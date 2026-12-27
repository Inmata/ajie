<script setup lang="ts">
import { Eye, EyeOff, Trash2, Undo2 } from '@lucide/vue'
import { computed, ref, useId, useSlots } from 'vue'
import type { Field } from '../api'
import { applyLabels, display, type Display } from '../draft'

const props = defineProps<{field: Field; saved?: unknown; error?: string; hidePolicy?: boolean; placeholder?: string; suggestions?: string[]}>()
const value = defineModel<Display>()
const initial = computed(() => display(props.field, props.field.default))
const resetLabel = computed(() => {
  if (props.placeholder != null || props.field.default === undefined || props.field.type === 'secret' ||
    value.value === initial.value) return ''
  const text = initial.value
  if (typeof text === 'boolean') return text ? '开启' : '关闭'
  return String(text || (text === 0 ? '0' : '留空'))
})
const multiline = computed({
  get: () => String(value.value ?? ''),
  set: (text: string) => value.value = text,
})
const visible = ref(false)
const slots = useSlots()
const id = useId()
const hint = id + '-help'
const invalid = id + '-error'
const help = computed(() => {
  const {type, min, max, step, help} = props.field
  const parts = [help]
  if (type === 'list' && !slots.default) parts.push('每行填写一项。')
  if (type === 'number') {
    if (min != null && max != null) parts.push(`${min}–${max}`)
    else if (min != null) parts.push(`至少 ${min}`)
    else if (max != null) parts.push(`至多 ${max}`)
    if (step === 1) parts.push('仅限整数')
  }
  return parts.filter(Boolean).join(' ')
})
const describedBy = () => [help.value || resetLabel.value ? hint : '', props.error ? invalid : ''].join(' ').trim()
</script>

<template>
  <div class="field" :class="field.type">
    <div class="row between">
      <strong v-if="slots.default" :id="id">{{ field.label }}</strong>
      <label v-else :for="id">{{ field.label }}</label>
      <small v-if="!hidePolicy" class="apply">{{ applyLabels[field.apply] }}</small>
    </div>
    <div v-if="slots.default" role="group" :aria-labelledby="id" :aria-describedby="describedBy()">
      <slot/>
    </div>
    <input v-else-if="field.type === 'bool'" :id="id" v-model="value" :name="field.key"
      :aria-describedby="describedBy()" type="checkbox" class="toggle" role="switch">
    <select v-else-if="field.type === 'select'" :id="id" v-model="value" :name="field.key" :aria-describedby="describedBy()">
      <option v-if="!field.options?.includes(String(value))" :value="value">{{ value || '请选择' }}</option>
      <option v-for="option in field.options" :key="option" :value="option">{{ option }}</option>
    </select>
    <input v-else-if="field.type === 'number'" :id="id" v-model.number="value" :name="field.key" type="number"
      :aria-invalid="!!error" :aria-describedby="describedBy()"
      :min="field.min" :max="field.max" :step="field.step ?? 'any'" :placeholder="placeholder">
    <div v-else-if="field.type === 'secret'" class="row">
      <input :id="id" v-model="value" :name="field.key" :disabled="value === null" :aria-describedby="describedBy()"
        :type="visible ? 'text' : 'password'" autocomplete="new-password" spellcheck="false"
        :placeholder="value === null ? '保存后清除' : saved ? '已配置，留空保持原值' : '尚未配置'">
      <button v-if="value" type="button" class="icon" :aria-label="visible ? '隐藏密钥' : '显示密钥'"
        @click="visible = !visible">
        <EyeOff v-if="visible"/><Eye v-else/>
      </button>
      <button v-if="saved" type="button" class="link" :class="{negative: value !== null}"
        @click="value = value === null ? '' : null; visible = false">
        <Undo2 v-if="value === null"/><Trash2 v-else/>{{ value === null ? '保留' : '清除' }}
      </button>
    </div>
    <textarea v-else-if="['list', 'json', 'textarea'].includes(field.type)" :id="id" v-model="multiline"
      :name="field.key" :rows="field.key === 'persona.prompt' ? 10 : field.type === 'json' ? 6 : 3"
      :aria-invalid="!!error" :aria-describedby="describedBy()" spellcheck="false"/>
    <input v-else :id="id" v-model="value" :name="field.key" type="text" :list="suggestions?.length ? id + '-choices' : undefined"
      :aria-describedby="describedBy()" autocomplete="off" spellcheck="false">
    <datalist v-if="suggestions?.length" :id="id + '-choices'">
      <option v-for="name in suggestions" :key="name" :value="name"/>
    </datalist>
    <small v-if="help || resetLabel" :id="hint">
      {{ help }}
      <button v-if="resetLabel" type="button" class="link default-action"
        :aria-label="field.label + '恢复默认值'" :title="'默认值为 ' + resetLabel" @click="value = initial">
        恢复默认值{{ resetLabel.length <= 16 && !resetLabel.includes('\n') ? ' · ' + resetLabel : '' }}
      </button>
    </small>
    <small v-if="error" :id="invalid" role="alert" class="negative">{{ error }}</small>
  </div>
</template>
