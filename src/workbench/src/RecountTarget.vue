<script setup lang="ts">
import type { RecountTarget } from './api'
defineProps<{ target: RecountTarget }>()
</script>
<template>
  <strong>{{ target.itemName || 'Unrecognized position' }}</strong>
  <template v-if="target.opening">
    <p>Opening stock · Listing {{ target.opening.inventoryId }} · Bin {{ target.locationCode }}</p>
    <small>{{ target.opening.condition === 'N' ? 'New' : 'Used' }} · Color {{ target.opening.colorId }} · {{ target.quantity }} units at preview</small>
    <small>Count revision {{ target.opening.countRevision }} · Movement {{ target.opening.movementVersion }} · Catalog {{ target.catalogRevision }} · Bin revision {{ target.locationRevision }}</small>
  </template>
  <template v-else-if="target.purchaseId">
    <p>{{ target.locationCode }} · {{ target.purchaseReference }} · {{ target.deliveryReference }}</p>
    <small>{{ target.quantity }} units at preview · Purchase revision {{ target.purchaseRevision }} · Catalog {{ target.catalogRevision }} · Bin {{ target.locationRevision }}</small>
  </template>
  <small>Position {{ target.positionId }}</small>
</template>
<style scoped>
strong, p, small { overflow-wrap: anywhere }
p, small { margin: 3px 0 }
small { display: block; color: var(--muted) }
</style>
