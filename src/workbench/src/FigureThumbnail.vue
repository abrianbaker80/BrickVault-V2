<script setup lang="ts">
import { ref, watch } from 'vue'
import type { Catalog } from './api'
import { getReferenceImage } from './catalogVisuals'
import CatalogThumbnail from './CatalogThumbnail.vue'

const props = defineProps<{ workspaceId: string; item: Catalog }>()
const emit = defineEmits<{ failure: [unknown] }>()
const pixels = ref('')
const fallback = ref('')
watch([() => props.workspaceId, () => props.item.id, () => props.item.revision], async (_, __, cleanup) => {
  let current = true
  cleanup(() => { current = false })
  pixels.value = ''
  fallback.value = 'Loading…'
  try {
    const result = await getReferenceImage(props.workspaceId, props.item)
    if (!current) return
    pixels.value = result.pixels ?? ''
    fallback.value = 'No image'
  } catch (reason) {
    if (!current) return
    fallback.value = 'Image unavailable'
    emit('failure', reason)
  }
}, { immediate: true })
</script>

<template>
  <span class="figure-image">
    <CatalogThumbnail v-if="pixels" :pixels="pixels" :label="'Catalog image of ' + item.itemNumber + ' ' + item.name" />
    <span v-else>{{ fallback }}</span>
  </span>
</template>

<style scoped>
.figure-image{display:grid;place-items:center;width:4.5rem;max-width:100%;aspect-ratio:1;flex:none;overflow-wrap:anywhere;
  border:1px solid var(--line);border-radius:.35rem;background:white;color:var(--muted);font-size:.75rem;text-align:center}
</style>
