<script setup lang="ts">
import type { FinishedSource } from './fulfillmentOrders'
defineProps<{ source: FinishedSource }>()
</script>

<template>
  <p><a :href="'#inventory/finished/' + source.positionId">Inspect finished item</a> ·
    <a :href="'#locations/' + source.locationId">Bin {{ source.binCode }}</a></p>
  <p v-if="source.reserved">One finished unit is reserved for this buyer. Keep it in the registered bin.</p>
  <p v-else-if="source.review">No finished unit is reserved for this buyer.</p>
  <p v-else>Waiting for this finished unit.</p>
  <p v-if="source.review" class="warning">{{ source.reserved ? 'Buyer reservation under review.' : 'Buyer demand under review.' }}</p>
  <p v-if="source.inspectionRequired" class="warning">Physical inspection required.</p>
</template>
