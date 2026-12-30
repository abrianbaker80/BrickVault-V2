<script setup lang="ts">
import { computed, ref } from 'vue'

const props = defineProps<{ workspaceId: string }>()
const stockScopes = {
  offers: ['Sale offers', 'One row per offer with its draft price, backed quantity and latest confirmed simulator price.'],
  'offer-backing': ['Offer backing', 'One row per contributing position. Use the offer ID to trace a pooled offer to each purchase and receipt.'],
  'receipt-layers': ['Receipt layers', 'One row per original or derived receipt, including unplaced stock, custody, net shipments, remaining item cost and assigned freight or discounts.'],
  positions: ['Bin positions', 'Each position counts its recorded units once. Finished items include quarantine and inspection details. Posted losses leave bin stock until recovery. Extra currency rows add no units.'],
} as const
const scope = ref<keyof typeof stockScopes>('offers')
const today = new Date().toISOString().slice(0, 10)
const from = ref(today.slice(0, 8) + '01')
const through = ref(today)
const validRange = computed(() => {
  const days = (Date.parse(through.value) - Date.parse(from.value)) / 86400000
  return from.value >= '1900-01-01' && through.value < '9999-12-31' && days >= 0 && days <= 365
})
function url(selected: string, dates?: {from: string; through: string}) {
  return '/api/v1/financial-exports/' + selected + '?' +
    new URLSearchParams({ workspaceId: props.workspaceId, ...dates }).toString()
}
</script>

<template>
  <div class="exports-grid">
  <section class="panel" aria-label="Stock exports">
    <header class="panel-head"><h2>Stock exports</h2></header>
    <div class="form-body">
      <label>Stock records
        <select v-model="scope">
          <option v-for="(entry, name) in stockScopes" :key="name" :value="name">{{ entry[0] }}</option>
        </select>
      </label>
      <p>{{ stockScopes[scope][1] }}</p>
      <a :href="url(scope)" download>Download {{ stockScopes[scope][0].toLowerCase() }} CSV</a>
    </div>
  </section>
  <section class="panel" aria-label="Order financials">
    <header class="panel-head"><h2>Order financials</h2></header>
    <div class="form-body">
      <p>One row per order and currency for activity in the selected UTC dates. Missing costs and fees stay visible.</p>
      <div class="export-dates">
      <label>From (UTC) <input v-model="from" type="date" min="1900-01-01" required></label>
      <label>Through (UTC) <input v-model="through" type="date" :min="from" required></label>
      </div>
      <p v-if="!validRange" class="warning" role="status">Choose up to 366 consecutive days beginning in 1900 or later.</p>
      <a v-else :href="url('orders', {from, through})" download>Download order financials CSV</a>
    </div>
  </section>
  </div>
  <p class="export-units">Each file includes its snapshot time, currency totals and missing-value counts. Stock values use recorded minor units. Order amounts use whole currency units and decimals.</p>
</template>

<style scoped>
.exports-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 21rem), 1fr)); gap: 1rem; align-items: start }
.form-body p { margin: 0 }
.form-body a { justify-self: start; color: var(--ink); font-weight: 600; text-underline-offset: 3px }
.export-dates { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 9rem), 1fr)); gap: .75rem }
.export-units { margin-top: .75rem; color: var(--muted); font-size: .875rem }
</style>
