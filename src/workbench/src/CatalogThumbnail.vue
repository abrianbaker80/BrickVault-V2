<script setup lang="ts">
import { ref, watch } from 'vue'
import { thumbnailSize } from './catalogRaster'

const props = defineProps<{ pixels: string; label: string }>()
const canvas = ref<HTMLCanvasElement>()
const failed = ref(false)

watch([canvas, () => props.pixels], ([element, pixels]) => {
  if (!element) return
  const size = thumbnailSize
  const ctx = element.getContext('2d', { colorSpace: 'srgb' })
  ctx?.clearRect(0, 0, size, size)
  failed.value = true
  if (!ctx || typeof pixels !== 'string' || pixels.length !== size * size * 4) return
  let rgb: string
  try { rgb = atob(pixels) } catch { return }
  if (rgb.length !== size * size * 3) return
  const image = ctx.createImageData(size, size)
  for (let i = 0, j = 0; i < rgb.length; i += 3, j += 4) {
    image.data[j] = rgb.charCodeAt(i)
    image.data[j + 1] = rgb.charCodeAt(i + 1)
    image.data[j + 2] = rgb.charCodeAt(i + 2)
    image.data[j + 3] = 255
  }
  ctx.putImageData(image, 0, 0)
  failed.value = false
}, { flush: 'post' })
</script>

<template>
  <canvas ref="canvas" :width="thumbnailSize" :height="thumbnailSize" :hidden="failed" role="img" :aria-label="label" />
  <span v-if="failed" role="status">Reference image unavailable.</span>
</template>

<style scoped>
canvas:not([hidden]){display:block;width:100%;max-width:160px;height:auto;aspect-ratio:1;border-radius:.35rem}
</style>
