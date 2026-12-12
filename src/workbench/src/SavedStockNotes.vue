<script setup lang="ts">
import { computed } from 'vue'
import { buyerDescription, type StockNotes } from './stockNotes'

const props = defineProps<{ notes?: StockNotes; description?: string; showPrivate?: boolean }>()
const visible = computed(() => props.description ?? buyerDescription(props.notes))
</script>

<template>
  <div v-if="visible || (showPrivate && notes?.privateNote)" class="saved-notes">
    <small v-if="visible"><strong>Buyer description</strong> · {{ visible }}</small>
    <small v-if="showPrivate && notes?.privateNote"><strong>Private note</strong> · {{ notes.privateNote }}</small>
  </div>
</template>

<style scoped>
.saved-notes { display: grid; gap: 4px; min-width: 0; overflow-wrap: anywhere; white-space: pre-wrap }
.saved-notes small { color: var(--muted); font-size: 13px }
</style>
