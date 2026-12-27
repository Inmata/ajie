<script setup lang="ts">
import { ref } from 'vue'
import { LoaderCircle, Monitor } from '@lucide/vue'
import { useConsole } from '../console'
import type { Field } from '../api'
import type { Display } from '../draft'
import FieldInput from './FieldInput.vue'

defineProps<{field: Field; hidePolicy?: boolean; busy: boolean}>()
const value = defineModel<Display>()
const {run, pending, offline} = useConsole()
const accountResult = ref<{accounts: string[]; message: string}>()

async function detect() {
  accountResult.value = await run('inspect_accounts', {}, '', false)
}
</script>

<template>
  <div class="account-entry stack">
    <div class="stack compact">
      <div class="row wrap">
        <button :disabled="busy || !!offline || pending.has('inspect_accounts')" @click="detect">
          <LoaderCircle v-if="pending.has('inspect_accounts')" class="spin"/><Monitor v-else/>检测已登录账号
        </button>
        <button v-for="id in accountResult?.accounts" :key="id" :aria-pressed="value === id"
          @click="value = id">{{ id }}</button>
      </div>
      <small v-if="accountResult" role="status">{{ accountResult.message }}</small>
    </div>
    <FieldInput v-model="value" :field="field" :hide-policy="hidePolicy"/>
  </div>
</template>

<style scoped>
.account-entry { grid-column: 1 / -1; gap: 12px; }
.account-entry button { white-space: normal; overflow-wrap: anywhere; }
.account-entry button[aria-pressed=true] { color: var(--brand); border-color: currentColor; background: var(--wash); }
</style>
