<script setup lang="ts">
import OpeningProjectBins from './OpeningProjectBins.vue'
import { inTransit } from './openingBins'
import { computed, ref, watch } from 'vue'
import { addFinancialAmounts, displayFinancialAmount as money } from './financialAmounts'
import type { components } from './schema'

type Position = components['schemas']['FinancialOpeningPosition']
const props = defineProps<{ positions: Position[] }>()
const measures = [
  { label: 'On hand', units: 'openQuantity', cost: 'remainingItemCost' },
  { label: 'Shipped', units: 'shippedQuantity', cost: 'shippedItemCost' },
  { label: 'Original', units: 'originalQuantity', cost: 'originalItemCost' }
] as const
type Total = { consumedQuantity: number; consumedItemCost: string } & Pick<Position, 'currency' | 'buildQuantity' | 'customerQuantity' | 'unclaimedQuantity' |
  (typeof measures)[number]['units' | 'cost']>
const totals = computed(() => {
  const groups = new Map<string, Total>()
  for (const row of props.positions) {
    const total = groups.get(row.currency) ?? {
      currency: row.currency, buildQuantity: 0, customerQuantity: 0, unclaimedQuantity: 0,
      openQuantity: 0, shippedQuantity: 0, originalQuantity: 0, consumedQuantity: 0, consumedItemCost: '0',
      remainingItemCost: '0', shippedItemCost: '0', originalItemCost: '0'
    }
    for (const { units, cost } of measures) {
      total[units] += row[units]
      total[cost] = addFinancialAmounts(total[cost], row[cost])
    }
    total.consumedQuantity += row.consumedQuantity ?? 0
    total.consumedItemCost = addFinancialAmounts(total.consumedItemCost, row.consumedItemCost ?? '0')
    total.buildQuantity += row.buildQuantity
    total.customerQuantity += row.customerQuantity
    total.unclaimedQuantity += row.unclaimedQuantity
    groups.set(row.currency, total)
  }
  return [...groups.values()]
})

const query = ref('')
const page = ref(1)
const pageSize = 25
watch([query, () => props.positions], () => { page.value = 1 })
const matches = computed(() => {
  const term = query.value.trim().toLowerCase()
  if (!term) return props.positions
  const exact: Position[] = []
  const partial: Position[] = []
  for (const row of props.positions) {
    const keys = [row.binCode, row.inventoryId, row.itemNumber, ...(row.projectBins ?? []).map(bin => bin.binCode)].map(key => key.toLowerCase())
    if (keys.includes(term)) exact.push(row)
    else if (keys.some(key => key.includes(term))) partial.push(row)
  }
  return exact.concat(partial)
})
const pageCount = computed(() => Math.ceil(matches.value.length / pageSize))
const offset = computed(() => (page.value - 1) * pageSize)
const rows = computed(() => matches.value.slice(offset.value, offset.value + pageSize))
const count = new Intl.NumberFormat('en-US').format
</script>

<template>
  <section class="panel opening" aria-label="Opening stock valuation">
    <header class="panel-head">
      <h2>Opening stock valuation</h2>
      <span class="tag">{{ count(positions.length) }} reviewed {{ positions.length === 1 ? 'position' : 'positions' }}</span>
    </header>
    <p class="note">Totals cover all reviewed opening positions at declared item cost. On hand includes holds and reservations, even after picking or packing.</p>
    <div v-for="total in totals" :key="total.currency" class="total" role="group" :aria-label="total.currency + ' opening totals'">
      <dl>
        <div v-for="m in measures" :key="m.units">
          <dt>{{ m.label }} · {{ count(total[m.units]) }}</dt>
          <dd>{{ money(total[m.cost], total.currency) }}</dd>
        </div>
      </dl>
      <p v-if="total.consumedQuantity">Used in personal builds · {{ count(total.consumedQuantity) }} · {{ money(total.consumedItemCost, total.currency) }}</p>
      <p><span class="balance">Build holds {{ count(total.buildQuantity) }}</span> · <span class="balance">Customer reservations {{ count(total.customerQuantity) }}</span> · <span class="balance">Unclaimed {{ count(total.unclaimedQuantity) }}</span></p>
    </div>
    <div class="tools">
      <label class="search">Find a position
        <input v-model="query" type="search" placeholder="Bin, lot or item number" autocomplete="off">
      </label>
      <span role="status">
        <template v-if="matches.length">{{ count(offset + 1) }}–{{ count(offset + rows.length) }} of {{ count(matches.length) }}</template>
        <template v-else>No matching positions</template>
      </span>
      <nav v-if="pageCount > 1" aria-label="Opening stock pages">
        <button type="button" :disabled="page === 1" @click="--page">Previous</button>
        <label>Page
          <select v-model.number="page">
            <option v-for="n in pageCount" :key="n" :value="n">{{ n }} of {{ pageCount }}</option>
          </select>
        </label>
        <button type="button" :disabled="page === pageCount" @click="++page">Next</button>
      </nav>
    </div>
    <ul v-if="rows.length" aria-label="Opening positions">
      <li v-for="row in rows" :key="row.runId + row.positionId">
        <div>
          <strong>{{ row.binCode }} · {{ row.itemNumber }}</strong>
          <p>Lot {{ row.inventoryId }} · {{ row.condition === 'N' ? 'New' : 'Used' }} · Color {{ row.colorId }}</p>
          <p>{{ money(row.unitCost, row.currency) }} per unit</p>
        </div>
        <div>
          <dl>
            <div v-for="m in measures" :key="m.units">
              <dt>{{ m.label }} · {{ count(row[m.units]) }}</dt>
              <dd>{{ money(row[m.cost], row.currency) }}</dd>
            </div>
          </dl>
          <p v-if="row.binQuantity !== row.openQuantity">In bin {{ count(row.binQuantity) }} · In totes or parcels {{ count(inTransit(row)) }}</p>
          <p v-if="row.consumedQuantity && row.consumedItemCost">Used in personal builds · {{ count(row.consumedQuantity) }} · {{ money(row.consumedItemCost, row.currency) }}</p>
          <OpeningProjectBins :row="row" />
          <p><span class="balance">Build holds {{ count(row.buildQuantity) }}</span> · <span class="balance">Customer reservations {{ count(row.customerQuantity) }}</span> · <span class="balance">Unclaimed {{ count(row.unclaimedQuantity) }}</span></p>
        </div>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.opening { overflow-wrap: anywhere; font-variant-numeric: tabular-nums }
p, dt, .tools { color: var(--muted); font-size: 13px }
.note { padding: 0 16px 12px }
.balance { display: inline-block }
.total { background: var(--soft); margin: 0 16px 8px; border-radius: 7px; padding: 12px }
dl { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; margin-bottom: 6px }
dd { font-weight: 620 }
.total dd { font-size: clamp(1rem, 1.6vw, 1.35rem) }
.tools, nav, label { display: flex; align-items: center; gap: 8px }
.tools, nav { flex-wrap: wrap }
.tools { padding: 10px 16px 14px; justify-content: space-between }
.search { min-width: 0; flex: 1 1 300px; max-width: 390px; font-weight: 600; color: var(--ink) }
.search input { font-weight: 400 }
nav select { width: auto }
ul { padding: 0; list-style: none }
li { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 2fr); gap: 12px; border-top: 1px solid var(--line); padding: 12px 16px }
@media (max-width: 900px) {
  li { grid-template-columns: minmax(0, 1fr); gap: 8px }
  .total { margin-inline: 10px }
  .tools, li { padding-inline: 12px }
  dd { font-size: .9rem }
}
</style>
