<script setup lang="ts">
import type { FinishedDispositionStatus, StockPage } from './api'

type FinishedPosition = NonNullable<StockPage['finished']>['rows'][number]
defineProps<{ inspection: NonNullable<FinishedPosition['inspection']>; disposition?: FinishedDispositionStatus }>()
</script>

<template>
  <small v-if="!inspection.current && disposition && disposition.revision > inspection.stockRevision">Earlier inspection · {{ inspection.countedQuantity }} observed before the stock action</small>
  <small v-else-if="!inspection.current">Moved since last inspection</small>
  <small v-else :class="{ 'review-flag': inspection.reviewRequired }">
    <strong v-if="inspection.reviewRequired">Review required · </strong>1 recorded · {{ inspection.countedQuantity }} observed
    <span v-if="inspection.assessment === 'contents-differ'"> · Box or instructions differ</span>
    <span v-else-if="inspection.assessment === 'damaged'"> · Damaged</span>
    <span v-else-if="inspection.assessment === 'uncertain'"> · Condition uncertain</span>
    <span v-else-if="inspection.assessment === 'mismatch'"> · Item differs</span>
  </small>
</template>

<style scoped>
small { display: block; margin-top: .25rem; overflow-wrap: anywhere }
.review-flag { color: #80360c; background: #fff0d8; padding: .3rem .45rem; border-radius: 4px }
</style>
