<script setup lang="ts">
import { computed, watchEffect } from 'vue'
import type { Field } from '../api'
import type { Display } from '../draft'
import FieldInput from './FieldInput.vue'

const value = defineModel<Display>()
const error = defineModel<string>('error')
const tools = computed<Record<string, number>>(() => JSON.parse(String(value.value)))
const fields: Field[] = [
  {key: 'vision_threshold', label: '识图阈值', type: 'number', min: 0, max: 1, default: 0.6, apply: 'reload'},
  {key: 'search_threshold', label: '联网搜索阈值', type: 'number', min: 0, max: 1, default: 0.7, apply: 'reload'},
]
watchEffect(() => {
  const invalid = fields.find(({key}) => {
    const n = tools.value[key]
    return n !== undefined && (!Number.isFinite(n) || n < 0 || n > 1)
  })
  error.value = invalid ? invalid.label + '请填写 0 到 1 之间的数字，或留空使用默认值。' : ''
})
function change(key: string, input?: Display) {
  const updated = {...tools.value}
  if (typeof input === 'number') updated[key] = input
  else delete updated[key]
  value.value = JSON.stringify(updated, null, 2)
}
</script>

<template>
  <div class="stack compact">
    <strong>工具判断阈值</strong>
    <small>判断分数达到阈值才会尝试调用工具，数值越高越谨慎。留空使用默认值。在插件中心分别开关识图和联网搜索。</small>
    <div v-if="'enabled' in tools" class="callout stack compact">
      <span>旧设置{{ tools.enabled ? '开启' : '关闭' }}了工具调用。移除旧开关并保存后，识图和联网搜索将按各自的插件设置生效。</span>
      <button type="button" @click="change('enabled')">移除旧开关，改用插件设置</button>
    </div>
    <fieldset class="field-grid" :disabled="'enabled' in tools">
      <div v-for="field in fields" :key="field.key">
        <FieldInput :field="field" hide-policy :model-value="tools[field.key] ?? ''"
          :placeholder="'默认 ' + field.default" @update:model-value="change(field.key, $event)"/>
        <button v-if="field.key in tools" class="link" type="button"
          :aria-label="field.label + '恢复默认值'" @click="change(field.key)">恢复默认值 · {{ field.default }}</button>
      </div>
    </fieldset>
  </div>
</template>
