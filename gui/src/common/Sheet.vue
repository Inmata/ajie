<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, useId } from 'vue'
import { X } from '@lucide/vue'
import { useConsole } from '../console'
import Notice from './Notice.vue'

defineProps<{title: string; wide?: boolean; confirm?: boolean}>()
const emit = defineEmits<{close: []}>()
const { modalCount, notice } = useConsole()
const element = ref<HTMLDialogElement>()
const heading = useId()
let depth: number
onMounted(() => {
  if (notice.value && !notice.value.error) notice.value = undefined
  depth = ++modalCount.value
  element.value!.showModal()
})
onBeforeUnmount(() => {
  modalCount.value--
  element.value?.close()
})
</script>

<template>
  <Teleport to="body">
    <dialog ref="element" :aria-labelledby="heading" :class="{ sheet: wide }"
      @cancel.prevent="emit('close')">
      <header class="row between">
        <h2 :id="heading">{{ title }}</h2>
        <button class="icon" type="button" aria-label="关闭窗口" @click="emit('close')"><X/></button>
      </header>
      <div class="sheet-content stack">
        <slot/>
      </div>
      <Notice v-if="notice && !confirm && depth === modalCount"/>
      <footer v-if="$slots.actions" class="row wrap end"><slot name="actions"/></footer>
    </dialog>
  </Teleport>
</template>
