<script setup lang="ts">
import { storageFitLabel } from './storageRules'
import type { useStoragePlacement } from './useStoragePlacement'

defineProps<{ placement: ReturnType<typeof useStoragePlacement> }>()
</script>

<template>
  <div v-if="placement.loading.value" class="field-hint" role="status">Checking storage fit…</div>
  <div v-else-if="placement.error.value" class="warning" role="status">
    Could not check storage fit. {{ placement.error.value }}
    <button type="button" @click="placement.refresh()">Retry placement check</button>
  </div>
  <div v-else-if="placement.check.value" :class="placement.allowed.value ? 'field-hint' : 'warning'" role="status">
    <strong>{{ placement.allowed.value ? 'Placement allowed' : 'Choose a different destination' }} · {{ storageFitLabel(placement.check.value) }}</strong>
    <ul v-if="placement.check.value.reasons.length">
      <li v-for="(reason, index) in placement.check.value.reasons" :key="index">{{ reason }}</li>
    </ul>
  </div>
</template>

<style scoped>
div { overflow-wrap: anywhere }
ul { margin: .25rem 0 0; padding-inline-start: 1.15rem }
</style>
