<script setup lang="ts">
import type { components } from './schema'

defineProps<{ row: components['schemas']['FinancialOpeningPosition'] }>()
</script>

<template>
  <small v-for="bin in row.projectBins" :key="bin.holdId">
    {{ bin.quantity }} checked out to <a :href="'#locations/' + bin.locationId">{{ bin.binCode }}</a>
    · <a :href="'#projects/' + bin.projectId">Review project</a>
  </small>
  <small v-if="row.projectId">
    Checked out · <a :href="'#projects/' + row.projectId">Inspect and return in Projects</a>
  </small>
</template>

<style scoped>
small { display: block; margin-block: 4px }
a { color: #355340; text-decoration: underline; text-underline-offset: 2px }
</style>
