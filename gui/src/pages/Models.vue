<script setup lang="ts">
import { ref, watch } from 'vue'
import { Cable, LoaderCircle, Waypoints } from '@lucide/vue'
import { useConsole } from '../console'
import { duration } from '../format'
import type { Field, ModelCall } from '../api'
import ConfigForm from '../common/ConfigForm.vue'

const {state, run, pending, offline, notify, route} = useConsole()
const last = ref<ModelCall>()
const form = ref<InstanceType<typeof ConfigForm>>()
const bucket = (field: Field) => {
  if (field.key.startsWith('llm.jev.')) return '判断模型'
  if (field.key.startsWith('llm.magpie_tools.')) return '工具服务'
  if (field.key.startsWith('llm.learning.')) return '后台学习'
  if (field.key.endsWith('_seconds') || field.key.endsWith('_tokens')) return '超时与用量'
  return '主要对话'
}
watch(() => state.value.revision, () => last.value = undefined)

async function test() {
  const revision = state.value.revision
  const result = await run('test_model', {})
  if (route.value !== 'models') return
  if (revision !== state.value.revision) {
    notify('配置已变更，请重新测试连接。')
    return
  }
  last.value = result
  if (result) notify(result.message || '模型已响应')
}
</script>

<template>
  <div class="row between wrap">
    <p>连接测试使用已保存的接口和密钥。</p>
    <button :disabled="pending.has('test_model') || !!offline || form?.dirty" @click="test">
      <LoaderCircle v-if="pending.has('test_model')" class="spin"/><Cable v-else/>
      {{ pending.has('test_model') ? '正在测试' : '测试连接' }}
    </button>
  </div>
  <div class="split settings-grid">
    <aside class="panel padded stack pin">
      <Waypoints class="lead-icon"/>
      <h3>当前主模型</h3>
      <strong class="mono">{{ state.config['llm.model'] || '未配置' }}</strong>
      <dl class="facts">
        <dt>推理档位</dt><dd>{{ state.config['llm.reasoning_effort'] || '默认' }}</dd>
        <dt>接口密钥</dt><dd>{{ state.config['llm.api_key'] ? '已配置' : '未配置' }}</dd>
      </dl>
      <small v-if="form?.dirty">保存修改后可测试新配置。</small>
      <div v-if="last" role="status" class="callout stack compact">
        <strong>上次测试 · {{ duration(last.latency_ms) }}</strong>
        <span>{{ last.model }}</span>
      </div>
    </aside>
    <section class="panel padded">
      <ConfigForm ref="form" group="模型" :bucket="bucket"/>
    </section>
  </div>
</template>
