<script setup lang="ts">
import type { FinishedSource } from './fulfillmentOrders'
import { partDescription } from './buildProjects'
import { contentLabel } from './setContents'
defineProps<{ source: FinishedSource }>()
</script>

<template>
  <p><a :href="'#inventory/finished/' + source.positionId">Inspect finished item</a> ·
    <a :href="'#locations/' + source.locationId">{{ source.pickId ? 'Source bin' : 'Bin' }} {{ source.binCode }}</a></p>
  <p v-if="source.packId">One finished unit is packed in parcel <strong>{{ source.parcelLabel }}</strong>. Source tote {{ source.toteCode }}.</p>
  <p v-else-if="source.pickId">One finished unit is reserved in tote <strong>{{ source.toteCode }}</strong>.</p>
  <p v-else-if="source.reserved">One finished unit is reserved for this buyer.</p>
  <p v-else-if="source.review">No finished unit is reserved for this buyer.</p>
  <p v-else>Waiting for this finished unit.</p>
  <p v-if="source.review" class="warning">{{ source.reserved ? 'Buyer reservation under review.' : 'Buyer demand under review.' }}</p>
  <p v-if="source.inspectionRequired" class="warning">Physical inspection required.</p>
  <p v-if="source.catalog">{{ source.catalog.name }} · {{ source.catalog.itemNumber }} · {{ partDescription(source.catalog) }}
    <template v-if="source.setContents"> · {{ contentLabel(source.setContents) }}</template></p>
</template>
