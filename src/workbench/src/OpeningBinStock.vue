<script setup lang="ts">
import OpeningProjectBins from './OpeningProjectBins.vue'
import { buildInBin, reservedInBin, inTransit } from './openingBins'
import { computed } from 'vue'
import type { components } from './schema'
import { displayFinancialAmount } from './financialAmounts'

type Position = components['schemas']['FinancialOpeningPosition']
const props = defineProps<{ positions: Position[]; physical: number; finishedUnits?: number }>()
const units = computed(() => props.positions.reduce((total, row) => total + row.binQuantity, 0))
</script>

<template>
  <section class="opening-bin" aria-label="Opening stock">
    <dl class="details">
      <dt>Total in bin</dt><dd>{{ physical }}</dd>
      <dt>Opening units</dt><dd>{{ units }}</dd>
      <dt>Receipt units</dt><dd>{{ physical - units - (finishedUnits ?? 0) }}</dd>
      <template v-if="finishedUnits"><dt>Finished units</dt><dd>{{ finishedUnits }}</dd></template>
    </dl>
    <header><h4>Opening stock</h4><span class="tag">Read only</span></header>
    <p class="note">Opening pieces cannot back new offers here. Pieces in totes or parcels stay reserved outside the bin.</p>
    <ul class="receipt-lines" aria-label="Opening positions in this bin">
      <li v-for="row in positions" :key="row.positionId">
        <div class="receipt-line-head">
          <strong>{{ row.itemNumber }}</strong>
          <span>{{ row.binQuantity }} in bin</span>
        </div>
        <p>Listing {{ row.inventoryId }} · {{ row.condition === 'N' ? 'New' : 'Used' }} · Color {{ row.colorId }}</p>
        <p v-if="row.countShortageOpen"><span class="tag held">Count shortage</span> New picks paused for this position.</p>
        <p>{{ buildInBin(row) }} on build hold · {{ reservedInBin(row) }} reserved in bin · {{ row.unclaimedQuantity }} unclaimed</p>
        <small>{{ inTransit(row) }} in totes or parcels · {{ row.shippedQuantity }} shipped</small>
        <small v-if="row.consumedQuantity">{{ row.consumedQuantity }} used in personal builds</small>
        <OpeningProjectBins :row="row" />
        <small>Declared unit cost {{ displayFinancialAmount(row.unitCost, row.currency) }}</small>
        <details>
          <summary>Opening position details</summary>
          <small>Position {{ row.positionId }}</small>
          <small>Run {{ row.runId }}</small>
          <small v-if="row.sourcePositionId">Source position {{ row.sourcePositionId }}</small>
        <small v-else>Original quantity {{ row.originalQuantity }} · Declared cost {{ displayFinancialAmount(row.originalItemCost, row.currency) }}</small>
        </details>
      </li>
    </ul>
  </section>
</template>

<style scoped>
header, .receipt-line-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px 12px; justify-content: space-between }
header { padding: 0 16px }
h4 { margin: 0; font-size: 14px }
.note { margin: 8px 16px 12px; color: var(--muted); font-size: 13px }
li p, li small { margin-top: 4px }
details { margin-top: 8px }
summary { cursor: pointer }
</style>
