<script setup lang="ts">
import OpeningProjectBins from './OpeningProjectBins.vue'
import { buildInBin, reservedInBin, inTransit } from './openingBins'
import type { components } from './schema'
import { displayFinancialAmount } from './financialAmounts'

defineProps<{
  row: components['schemas']['FinancialOpeningPosition']
  countDisabled: boolean
  checked: boolean
  selectionDisabled: boolean
}>()
defineEmits<{ count: []; select: [] }>()
</script>

<template>
  <tr :data-opening-position="row.positionId">
    <td>
      <label v-if="!row.projectId" class="recount-check"><input type="checkbox" :checked="checked" :disabled="selectionDisabled"
        :aria-label="'Select position ' + row.positionId + ' for recount · Opening stock · Listing ' + row.inventoryId + ' · ' + row.itemNumber + ' in ' + row.binCode"
        @change="$emit('select')" /></label>
      <strong>{{ row.itemNumber }}</strong> <span class="tag">Opening stock</span>
      <small>{{ row.condition === 'N' ? 'New' : 'Used' }} · Color {{ row.colorId }}</small>
      <small class="compact-bin">Bin {{ row.binCode }}</small>
      <small class="compact-source">Listing {{ row.inventoryId }}</small>
      <details>
        <summary :aria-label="'Opening details for ' + row.itemNumber + ' in ' + row.binCode + ', position ' + row.positionId">Opening details</summary>
        <p>Declared unit cost {{ displayFinancialAmount(row.unitCost, row.currency) }}</p>
        <p>{{ inTransit(row) }} in totes or parcels · {{ row.shippedQuantity }} shipped</p>
        <small v-if="row.sourcePositionId">Source position {{ row.sourcePositionId }}</small>
        <small v-else>Original quantity {{ row.originalQuantity }}</small>
        <small v-if="row.consumedQuantity">{{ row.consumedQuantity }} used in personal builds</small>
        <small>Position {{ row.positionId }}</small>
        <small>Run {{ row.runId }}</small>
        <a :href="'#locations/' + row.locationId">Inspect bin {{ row.binCode }}</a>
      </details>
      <button v-if="!row.projectId" type="button" :disabled="countDisabled" @click="$emit('count')">Count opening stock</button>
    </td>
    <td class="opening-bin">{{ row.binCode }}</td>
    <td class="opening-source">Listing {{ row.inventoryId }}</td>
    <td>
      <strong>{{ row.binQuantity }} in bin</strong>
      <span v-if="row.countShortageOpen" class="tag held">Count shortage</span>
      <small>{{ buildInBin(row) }} on build hold</small>
      <small>{{ reservedInBin(row) }} reserved in bin</small>
      <OpeningProjectBins :row="row" />
      <small>{{ row.unclaimedQuantity }} unclaimed</small>
    </td>
  </tr>
</template>

<style scoped>
td { vertical-align: top }
button { max-width: 100%; margin-top: 6px; white-space: normal }
small { display: block; color: var(--muted); font-size: 12px }
.compact-bin, .compact-source { display: none }
summary, a { color: #355340; text-decoration: underline; text-underline-offset: 2px }
summary { margin-top: 3px; cursor: pointer }
details p { margin: 5px 0 }
details a { display: inline-block; padding: 5px 0 }
@container (max-width: 600px) {
  td { padding: 8px }
  .opening-source { display: none }
  .compact-source { display: block }
}
@container (max-width: 420px) {
  .opening-bin { display: none }
  .compact-bin { display: block }
}
</style>
