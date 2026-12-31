<script setup lang="ts">
import { computed } from 'vue'
import type { Catalog } from './api'
import { partDescription } from './buildProjects'
import { minorText, scaledMinor } from './minorAmounts'
import { materialTotals, type ProjectCost } from './projectCosts'
import { money } from './receiving'

const props = defineProps<{ rows: (ProjectCost & {
  key: string; deliveryId: string; purchaseReference: string; deliveryReference: string; catalog?: Catalog;
  positionId?: string; confirmedLocationCode?: string; basisSlots?: string
})[]; recorded?: boolean; receiptOnly?: boolean }>()
const totals = computed(() => materialTotals(props.rows))
</script>

<template>
  <div class="costs">
    <div v-for="[currency, row] in totals" :key="currency" class="total">
      <strong v-if="row.incomplete || row.untracked || row.unknown">{{ currency }} · {{ receiptOnly ? 'Incomplete receipt cost' : 'Incomplete cost' }}</strong>
      <strong v-else>{{ recorded ? 'Recorded' : 'Estimated' }} {{ receiptOnly ? 'receipt' : 'material' }} cost · {{ money(minorText(row.known + row.adjustments), currency) }}</strong>
      <span v-if="row.units > row.unknown">Known item cost · {{ money(minorText(row.known), currency) }} for {{ row.units - row.unknown }} of {{ row.units }} {{ row.units === 1 ? 'piece' : 'pieces' }}</span>
      <span v-if="row.unknown">Unknown item cost · {{ row.unknown }} of {{ row.units }} {{ row.units === 1 ? 'piece' : 'pieces' }}</span>
      <span v-if="row.adjustments !== 0n">Known supplier adjustments · {{ money(minorText(row.adjustments), currency) }}</span>
      <span v-if="row.incomplete">Some supplier charges await allocation.</span>
      <span v-if="row.untracked">Some repair parts have no recorded purchase cost.</span>
    </div>
    <ul aria-label="Material receipt costs">
      <li v-for="row in rows" :key="row.key">
        <a v-if="recorded" :href="'#inventory/lot/' + row.deliveryId">{{ row.purchaseReference }} · {{ row.deliveryReference }}</a>
        <strong v-else>{{ row.purchaseReference }} · {{ row.deliveryReference }}</strong>
        <template v-if="row.catalog">
          <strong>{{ row.catalog.itemNumber }} · {{ row.catalog.name }}</strong>
          <small>{{ partDescription(row.catalog) }} · Catalog revision {{ row.catalog.revision }}</small>
        </template>
        <span>{{ row.quantity }} {{ row.quantity === 1 ? 'piece' : 'pieces' }}{{ recorded ? ' used' : '' }}
          <template v-if="row.confirmedLocationCode"> · {{ row.confirmedLocationCode }}</template>
        </span>
        <span>{{ row.itemCostMinor === null ? 'Unknown item cost · ' + row.currency : 'Item cost · ' + money(row.itemCostMinor, row.currency) }}</span>
        <span v-if="scaledMinor(row.adjustmentMinor) !== 0n">Supplier adjustments · {{ money(row.adjustmentMinor, row.currency) }}</span>
        <small v-if="!row.adjustmentsComplete">Supplier charge allocation is incomplete for this receipt.</small>
        <small v-if="row.untrackedMaterials">Includes repair parts with unknown cost.</small>
        <details v-if="row.basisSlots && row.positionId">
          <summary>Source evidence</summary>
          <a :href="'#inventory/' + row.positionId">Inspect checked-out position</a>
          <small>Basis slots {{ row.basisSlots }}</small>
        </details>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.costs, ul, li, .total { display: grid; gap: .45rem; min-width: 0 }
.total { padding: .65rem; border-radius: .45rem; background: var(--surface-muted, #f1f5f4) }
ul { list-style: none; margin: 0; padding: 0 }
li { padding: .65rem 0; border-top: 1px solid var(--line) }
small { display: block; color: var(--muted) }
</style>
