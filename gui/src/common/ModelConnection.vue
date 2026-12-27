<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ListRestart, LoaderCircle } from '@lucide/vue'
import { useConsole } from '../console'
import type { Display } from '../draft'
import type { Field, Values } from '../api'
import FieldInput from './FieldInput.vue'

const props = defineProps<{fields: Field[]; saved: Values; errors: Record<string,string>; dirty: boolean;
  persist: () => Promise<boolean | undefined>}>()
const values = defineModel<Record<string, Display>>({required: true})
const {run, pending, notify, state, offline} = useConsole()
const presets = [
  {name: 'DeepSeek', address: 'https://api.deepseek.com'},
  {name: 'OpenAI', address: 'https://api.openai.com/v1'},
  {name: '本机 Magpie', address: 'http://127.0.0.1:3425/v1'},
]
const models = ref<string[]>([])
const current = computed(() => presets.find(p => p.address === values.value['llm.base_url'])?.address || '')
const main = computed(() => props.fields.filter(f => ['llm.base_url','llm.api_key','llm.model'].includes(f.key)))
const canFetch = computed(() => values.value['llm.base_url'] && (values.value['llm.api_key'] ||
  (props.saved['llm.api_key'] && values.value['llm.api_key'] !== null && values.value['llm.base_url'] === props.saved['llm.base_url'])))
watch(() => [values.value['llm.base_url'], values.value['llm.api_key'], state.value.chat_scope], () => models.value = [])
function provider(address: string) {
  if (address === current.value) return
  const magpie = address === presets[2]!.address
  values.value['llm.base_url'] = address
  values.value['llm.model'] = magpie ? 'agy-tui/gemini-helium' : ''
  values.value['llm.api_key'] = ''
  values.value['llm.reasoning_effort'] = magpie ? 'low' : '默认'
}
async function discover() {
  if (props.dirty && !await props.persist()) return
  const scope = state.value.chat_scope
  const result = await run('discover_models', {}, '', false)
  if (scope !== state.value.chat_scope || props.dirty) return
  if (result) {
    models.value = result.models
    notify('找到 ' + models.value.length + ' 个模型，请选择支持对话的型号。')
  }
}
</script>

<template>
  <div class="stack link-model">
    <label class="stack compact">服务商
      <select :value="current" @change="provider(($event.target as HTMLSelectElement).value)">
        <option value="">自填兼容接口</option>
        <option v-for="p in presets" :key="p.name" :value="p.address">{{ p.name }}</option>
      </select>
    </label>
    <div v-for="f in main" :key="f.key" class="stack compact">
      <FieldInput v-model="values[f.key]" :field="f" hide-policy :saved="saved[f.key]" :error="errors[f.key]"/>
      <p v-if="f.type === 'secret' && saved[f.key] && values['llm.base_url'] !== saved['llm.base_url'] && !values[f.key]" class="negative">
        接口已变更，请填写新密钥或清除旧密钥。</p>
      <div v-if="f.key === 'llm.model'" class="row wrap">
        <button type="button" class="link" :disabled="!canFetch || !!offline || pending.has('discover_models') || pending.has('save')" @click="discover">
          <LoaderCircle v-if="pending.has('discover_models')" class="spin"/><ListRestart v-else/>
          {{ dirty ? '保存并获取模型列表' : '获取模型列表' }}
        </button>
        <small v-if="!models.length">不支持列表时，可以手填模型 ID。</small>
        <select v-else v-model="values['llm.model']" aria-label="选择服务端模型">
          <option v-if="!models.includes(String(values['llm.model']))" :value="values['llm.model']">{{ values['llm.model'] || '选择对话模型' }}</option>
          <option v-for="id in models" :key="id" :value="id">{{ id }}</option>
        </select>
      </div>
    </div>
  </div>
</template>
<style scoped>
.link-model { gap: 18px; }
.link-model label select { font-weight: 430; }
</style>
