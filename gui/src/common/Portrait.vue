<script setup lang="ts">
import { useConsole } from '../console'
const { state } = useConsole()
</script>

<template>
  <span class="portrait" :class="{photo: state.avatar}">
    <img :src="state.avatar || '/ajie.svg'" :alt="state.avatar ? 'A 姐的微信头像' : 'A 姐'">
  </span>
</template>
