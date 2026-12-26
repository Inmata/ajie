<script setup lang="ts">
import { CircleAlert, CircleCheck, X } from '@lucide/vue'
import { useConsole } from '../console'
const { notice } = useConsole()
</script>

<template>
  <div v-if="notice" class="notice" :class="{ error: notice.error }" :role="notice.error ? 'alert' : 'status'">
    <CircleAlert v-if="notice.error"/><CircleCheck v-else/>
    <span>{{ notice.text }}</span>
    <button type="button" class="icon" aria-label="关闭提示" @click="notice = undefined"><X/></button>
  </div>
</template>
