<script setup lang="ts">
import { Inbox } from '@lucide/vue'
defineProps<{title: string; hint?: string}>()
</script>

<template>
  <div class="empty">
    <Inbox/>
    <strong>{{ title }}</strong>
    <p v-if="hint">{{ hint }}</p>
    <slot/>
  </div>
</template>
