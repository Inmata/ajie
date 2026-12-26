<script setup lang="ts">
import { Check, Undo2 } from '@lucide/vue'
import { useConsole } from '../console'

const props = defineProps<{
  dirty: boolean
  conflict: boolean
  disabled: boolean
  form?: string
  title?: string
  allowClean?: boolean
}>()
const emit = defineEmits<{reset: []}>()
const { discard } = useConsole()
async function reset() {
  if (!props.dirty || await discard()) emit('reset')
}
</script>

<template>
  <div class="savebar row wrap end">
    <span v-if="conflict" class="negative" role="alert">配置已在别处修改，请先保留你的改动，再重新加载。</span>
    <small v-else-if="dirty">有未保存的修改</small>
    <button v-if="dirty || conflict" type="button" @click="reset">
      <Undo2/>{{ conflict ? '重新加载' : '撤销修改' }}
    </button>
    <button class="primary" :form="form" type="submit" :disabled="(!dirty && !allowClean) || conflict || disabled">
      <Check/>{{ title || '保存修改' }}
    </button>
  </div>
</template>
