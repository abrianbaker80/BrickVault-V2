<script setup lang="ts">
import FinishedInspectionSummary from './FinishedInspectionSummary.vue'
import type { StockPage } from './api'
import { partDescription } from './buildProjects'
import { contentLabel } from './setContents'

type FinishedPosition = NonNullable<StockPage['finished']>['rows'][number]
defineProps<{ row: FinishedPosition; linkToPosition?: boolean }>()
</script>

<template>
  <div class="finished-stock">
    <strong>{{ row.catalog.name }} · {{ row.catalog.itemNumber }}</strong>
    <p>{{ partDescription(row.catalog) }} · Catalog revision {{ row.catalog.revision }}</p>
    <p v-if="row.setContents">{{ contentLabel(row.setContents) }}</p>
    <p v-if="row.disposition?.state === 'lost'"><strong>Lost · 0 on hand</strong> · Last recorded bin {{ row.binCode }}</p>
    <p v-else-if="row.disposition?.state === 'quarantined'"><strong>Quarantined</strong> · 1 unlisted unit in {{ row.binCode }}</p>
    <p v-else-if="row.returnOrderId">
      <strong>{{ row.inspection?.current && row.inspection.reviewRequired ? 'In quarantine' : 'Unlisted' }}</strong>
      · 1 unit in {{ row.binCode }} · Returned from
      <a :href="'#fulfillment/' + row.returnOrderId + '/custody'">order {{ row.returnOrderId }}</a>
    </p>
    <p v-else-if="row.buyer">1 unit reserved for <a :href="'#order-discovery/' + row.buyer.orderId + '/customer-demand'">order {{ row.buyer.orderId }}</a>
      · Lot {{ row.buyer.inventoryId }} · Order revision {{ row.buyer.revision }}
      <template v-if="row.buyer.parcelLabel"> / Parcel {{ row.buyer.parcelLabel }}</template><template v-if="row.buyer.toteCode"> · Tote {{ row.buyer.toteCode }}</template>
      · <a :href="'#locations/' + row.locationId">{{ row.buyer.toteCode ? 'Source bin' : 'Bin' }} {{ row.binCode }}</a>
      <strong v-if="row.buyer.review"> · Buyer reservation under review</strong></p>
    <p v-else-if="row.draft?.action === 'create'">1 unit in {{ row.binCode }} · {{ row.inspection?.current && row.inspection.reviewRequired ? 'Draft backing suspended for review' : 'Backs one draft offer' }}</p>
    <p v-else>1 unlisted unit · {{ row.binCode }}</p>
    <FinishedInspectionSummary v-if="row.inspection" :inspection="row.inspection" :disposition="row.disposition" />
    <small v-if="!linkToPosition">Position ID {{ row.positionId }}</small>
    <nav aria-label="Finished item records">
      <a v-if="linkToPosition" :href="'#inventory/finished/' + row.positionId">Inspect finished item</a>
      <a :href="'#projects/' + row.projectId">Posted costs for {{ row.projectName }}</a>
    </nav>
    <slot />
  </div>
</template>

<style scoped>
.finished-stock { display: grid; gap: .35rem; min-width: 0; overflow-wrap: anywhere }
p { margin: 0 }
nav { display: flex; flex-wrap: wrap; gap: .35rem .8rem }
a { color: #355340; text-underline-offset: 2px }
</style>
