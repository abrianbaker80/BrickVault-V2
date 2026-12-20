<script setup lang="ts">
import type { components } from './schema'
import { displayFinancialAmount } from './financialAmounts'

defineProps<{ row: components['schemas']['FinancialOpeningPosition'] }>()
</script>

<template>
  <tr :data-opening-position="row.positionId">
    <td>
      <strong>{{ row.itemNumber }}</strong> <span class="tag">Opening stock</span>
      <small>{{ row.condition === 'N' ? 'New' : 'Used' }} · Color {{ row.colorId }}</small>
      <small class="compact-bin">Bin {{ row.binCode }}</small>
      <small class="compact-source">Listing {{ row.inventoryId }}</small>
      <details>
        <summary :aria-label="'Opening details for ' + row.itemNumber + ' in ' + row.binCode + ', position ' + row.positionId">Opening details</summary>
        <p>Declared unit cost {{ displayFinancialAmount(row.unitCost, row.currency) }}</p>
        <p>{{ row.openQuantity - row.binQuantity }} in totes or parcels · {{ row.shippedQuantity }} shipped</p>
        <small>Original quantity {{ row.originalQuantity }}</small>
        <small>Position {{ row.positionId }}</small>
        <small>Run {{ row.runId }}</small>
        <a :href="'#locations/' + row.locationId">Inspect bin {{ row.binCode }}</a>
      </details>
    </td>
    <td class="opening-bin">{{ row.binCode }}</td>
    <td class="opening-source">Listing {{ row.inventoryId }}<small>Read only</small></td>
    <td>
      <strong>{{ row.binQuantity }} in bin</strong>
      <small>{{ row.buildQuantity }} on build hold</small>
      <small>{{ row.binQuantity - row.buildQuantity - row.unclaimedQuantity }} reserved in bin</small>
      <small>{{ row.unclaimedQuantity }} unclaimed</small>
    </td>
  </tr>
</template>

<style scoped>
td { vertical-align: top }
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
