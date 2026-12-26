<script setup lang="ts">
import { ref } from 'vue'
import { ImagePlus, Trash2 } from '@lucide/vue'
import { useConsole } from '../console'
import Portrait from './Portrait.vue'

const { state, ask, run, pending, notify } = useConsole()
const fileInput = ref<HTMLInputElement>()
async function upload() {
  const field = fileInput.value!
  const file = field.files?.[0]
  field.value = ''
  if (!file) return
  if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type) || file.size > 4 * 1024 * 1024) {
    notify('请使用 4 MiB 以内的 PNG、JPEG 或 WebP 图片。', true)
    return
  }
  const read = new FileReader()
  read.onerror = () => notify('读取头像失败，请检查图片文件。', true)
  read.onload = () => {
    const image = new Image()
    image.onerror = () => notify('这张图片无法打开，请重新选择。', true)
    image.onload = () => {
      if (image.width > 4096 || image.height > 4096) {
        notify('头像的长宽各自需要在 4096 像素以内。', true)
        return
      }
      void run('avatar', {data: image.src}, '本机头像已更新')
    }
    image.src = String(read.result)
  }
  read.readAsDataURL(file)
}
async function clear() {
  if (await ask({title: '移除当前头像？', body: '本机管理台会恢复 A 姐字标。', ok: '移除头像', danger: true})) {
    await run('avatar', {data: ''}, '已恢复默认字标')
  }
}
</script>

<template>
  <div class="avatar-editor row">
    <Portrait/>
    <div class="stack compact">
      <div class="row wrap">
        <button type="button" :disabled="pending.has('avatar')" @click="fileInput?.click()">
          <ImagePlus/>{{ state.avatar ? '更换头像' : '设置头像' }}
        </button>
        <button v-if="state.avatar" type="button" class="icon negative" aria-label="移除头像"
          :disabled="pending.has('avatar')" @click="clear"><Trash2/></button>
        <input ref="fileInput" type="file" hidden accept="image/png,image/jpeg,image/webp" @change="upload">
      </div>
      <small>仅在管理台显示。PNG、JPEG 或 WebP，最大 4 MiB。</small>
    </div>
  </div>
</template>
