<script setup lang="ts">
import { computed } from 'vue'
import { ArrowRight } from '@lucide/vue'
import { useConsole } from '../console'
import { useDraft } from '../draft'
import FieldInput from '../common/FieldInput.vue'
import SaveBar from '../common/SaveBar.vue'
import Migrate from '../common/Migrate.vue'
import Portrait from '../common/Portrait.vue'

const { state, pending, go, offline } = useConsole()
const groups = [
  {title: '名字和微信账号', keys: ['persona.name', 'wechat.account', 'wechat.owner']},
  {title: '模型连接', keys: ['llm.base_url', 'llm.api_key', 'llm.model', 'llm.reasoning_effort']},
]
const keys = groups.flatMap(group => group.keys)
const half = ['wechat.account', 'wechat.owner', 'llm.model', 'llm.reasoning_effort']
const {fields, values, saved, dirty, validation, conflict, requiresStop, reset, save} = useDraft(
  () => state.value.fields.filter(f => keys.includes(f.key)), () => state.value.config,
)
const steps = computed(() => groups.map(({title, keys}) => ({
  title, fields: fields.value.filter(f => keys.includes(f.key)).sort((a, b) => keys.indexOf(a.key) - keys.indexOf(b.key)),
})).filter(group => group.fields.length))
async function submit() {
  if (await save()) await go('home')
}
</script>

<template>
  <div class="setup-grid">
    <section class="welcome stack">
      <Portrait/>
      <h2>你好，我是 A 姐</h2>
      <p>可以先填模型，和我聊两句。等你选好群、按下启动，再去微信里见。</p>
      <div class="stack compact">
        <Migrate :has-draft="dirty" @done="go('home', '', true)"/>
        <button class="link" @click="go('home')">先看看管理台<ArrowRight/></button>
      </div>
    </section>
    <form class="panel padded stack form-area" @submit.prevent="submit">
      <fieldset v-for="step in steps" :key="step.title" class="stack" :disabled="pending.has('save')">
        <h2>{{ step.title }}</h2>
        <div class="field-grid">
          <FieldInput v-for="field in step.fields" :key="field.key" v-model="values[field.key]"
            hide-policy :class="{half: half.includes(field.key)}" :field="field"
            :saved="saved[field.key]" :error="validation.errors[field.key]"/>
        </div>
      </fieldset>
      <small>这里的设置都能稍后修改。保存后服务保持停止。</small>
      <SaveBar :dirty="dirty" :conflict="conflict" :requires-stop="requiresStop"
        :disabled="!validation.valid || pending.has('save') || !!offline"
        title="保存并进入" allow-clean @reset="reset"/>
    </form>
  </div>
</template>
