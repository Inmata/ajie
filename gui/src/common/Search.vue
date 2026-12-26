<script setup lang="ts">
import { Search, X } from '@lucide/vue'
const text = defineModel<string>({required: true})
defineProps<{label: string}>()
</script>

<template>
  <div class="search">
    <Search/>
    <input v-model="text" :placeholder="label" :aria-label="label" type="search">
    <button v-if="text" type="button" class="icon" aria-label="清空搜索" @click="text = ''"><X/></button>
  </div>
</template>
