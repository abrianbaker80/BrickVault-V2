<script setup lang="ts">
import type { Requirement } from './buildProjects'
import { putawayLink } from './receiving'

defineProps<{ receipts: Requirement['awaitingPutaway'] }>()
</script>

<template>
  <section v-if="receipts?.length" class="putaway" aria-label="Received pieces awaiting putaway">
    <strong>{{ receipts.reduce((sum, row) => sum + row.intakeQuantity, 0) }} awaiting putaway</strong>
    <p>Check these deliveries before ordering more. Coverage updates after you confirm a bin.</p>
    <a v-for="row in receipts" :key="row.deliveryId" :href="putawayLink(row.purchaseId, row.deliveryId)">
      Put away {{ row.intakeQuantity }} · {{ row.purchaseReference }} · {{ row.deliveryReference }}
    </a>
  </section>
</template>

<style scoped>
.putaway { background: #fff7e6; color: #523711; display: grid; padding: .75rem; gap: .4rem; margin-block: .55rem; overflow-wrap: anywhere }
p { margin: 0 }
a { color: #195636; padding-block: .25rem; justify-self: start }
</style>
