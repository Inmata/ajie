<script setup lang="ts">
import { computed } from 'vue'
import type { Field } from '../api'
import { useConsole } from '../console'
import { fieldGroups, useDraft } from '../draft'
import FieldInput from './FieldInput.vue'
import SaveBar from './SaveBar.vue'

const props = defineProps<{group: string; bucket?: (field: Field) => string}>()
const emit = defineEmits<{saved: []}>()
const {state, pending, offline} = useConsole()
const {fields, values, saved, revision, dirty, validation, conflict, requiresStop, reset, save} = useDraft(
  () => state.value.fields.filter(field => (field.group || '系统') === props.group),
  () => state.value.config,
)
const sections = computed(() => fieldGroups(fields.value, props.bucket || (() => '')))
async function submit() {
  if (dirty.value && await save()) emit('saved')
}
defineExpose({dirty, conflict, revision, values})
</script>

<template>
  <form v-if="fields.length" class="stack form-area" @submit.prevent="submit">
    <fieldset v-for="{title, items, common, hint} in sections" :key="title" class="stack" :disabled="pending.has('save')">
      <div v-if="title || hint" class="row between">
        <h3 v-if="title">{{ title }}</h3><small v-if="hint">{{ hint }}</small>
      </div>
      <div class="field-grid">
        <FieldInput v-for="field in items" :key="field.key" v-model="values[field.key]"
          :field="field" :hide-policy="common" :saved="saved[field.key]" :error="validation.errors[field.key]"/>
      </div>
    </fieldset>
    <SaveBar :dirty="dirty" :conflict="conflict" :requires-stop="requiresStop"
      :disabled="!validation.valid || pending.has('save') || !!offline"
      @reset="reset"/>
  </form>
  <p v-else class="muted">当前版本没有可编辑的{{ group }}设置。</p>
</template>
