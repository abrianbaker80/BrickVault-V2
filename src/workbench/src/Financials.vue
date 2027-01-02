<script setup lang="ts">
import FinishedInspectionSummary from './FinishedInspectionSummary.vue'
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { ContractFailure, explain, read } from './api'
import FinancialInvoiceAllocation from './FinancialInvoiceAllocation.vue'
import FinancialSettlement from './FinancialSettlement.vue'
import OpeningValuation from './OpeningValuation.vue'
import { partDescription } from './buildProjects'
import { money as minorMoney } from './receiving'
import { scaledMinor } from './minorAmounts'
import { addFinancialAmounts, displayFinancialAmount as money } from './financialAmounts'
import type { components } from './schema'
import * as valid from './validators.cjs'

const props = defineProps<{ workspaceId: string; csrf: string; enabled: boolean; refreshKey: number }>()
const emit = defineEmits<{ failure: [unknown] }>()
type Report = components['schemas']['FinancialReport']
const periods = { orders: 'Orders', purchases: 'Purchases', batches: 'Batches', valuation: 'Inventory', evidence: 'Evidence' } as const
const panel = ref<keyof typeof periods>('orders')
const today = new Date().toISOString().slice(0,10)
const start = new Date()
start.setUTCDate(start.getUTCDate()-29)
const from = ref(start.toISOString().slice(0,10))
const through = ref(today)
const range = shallowRef({ from: from.value, through: through.value })
const report = shallowRef<Report>()
const error = ref('')
const loading = ref(false)
const selection = ref('')
const refresh = ref(0)
const exportLink = computed(() => report.value && '/api/v1/financial-exports/orders?' + new URLSearchParams({
  workspaceId: props.workspaceId, from: report.value.from, through: report.value.through
}))
type Fact = Report['facts'][number]
type Layer = Report['purchaseTotals'][number]
type UnassignedGroup = { source: string; currency: string | null; count: number; unknown: number; amount: string | null }
type EvidenceScope =
  | { view: 'orders'; orderId: string; currency: string | null }
  | { view: 'purchases' | 'batches'; purchaseId: string; deliveryId: string | null; currency: string }
  | { view: 'purchases' | 'batches'; group: string; source: string; currency: string | null }
const evidenceScope = shallowRef<EvidenceScope>()
const evidenceHeading = ref<HTMLHeadingElement>()
const resultsHeading = ref<HTMLHeadingElement>()
const currencyLabel = (currency: string | null) => currency ?? 'Currency unknown'
const groupKey = (row: Fact) => (row.orderId === null ? 'Supplier' : 'Order') + '|' + (row.currency ?? '')
const receipts = computed(() => new Map(report.value?.inventory.map(row => [row.deliveryId, row.reference] as const)))
const batchLabel = (id: string) => 'Batch ' + (receipts.value.get(id) || id)
function layerLabel(row: Pick<Layer, 'purchaseId' | 'deliveryId'>) {
  return row.deliveryId ? batchLabel(row.deliveryId) : 'Purchase ' + row.purchaseId
}
const scopeLabel = computed(() => {
  const current = evidenceScope.value
  if (!current) return ''
  const entity = 'orderId' in current ? 'Order ' + current.orderId
    : 'group' in current ? current.source + ' · Unattributed amounts' : layerLabel(current)
  return entity + ' · ' + currencyLabel(current.currency)
})
const selectedTotal = computed(() => {
  const current = evidenceScope.value
  if (!current || 'group' in current) return
  if ('orderId' in current) return report.value?.orderTotals.find(row =>
    row.orderId === current.orderId && row.currency === current.currency)
  const rows = current.view === 'purchases' ? report.value?.purchaseTotals : report.value?.batchTotals
  return rows?.find(row => row.purchaseId === current.purchaseId && row.deliveryId === current.deliveryId &&
    row.currency === current.currency)
})
const settlementOrder = computed(() => {
  const current = evidenceScope.value
  const order = current ? ('orderId' in current ? current.orderId : '') : selection.value
  return order ? report.value?.orders.find(row => row.orderId === order) : undefined
})
const openingBins = computed(() => new Map(report.value?.openingInventory.map(row => [row.positionId, row.binCode] as const)))
function openingLine(row: Fact) {
  return !row.finishedPackId && row.basis === 'realized' && row.orderId !== null && row.purchaseId === null &&
    (row.kind === 'merchandise' || row.kind === 'cost-of-goods')
}
function unassigned(row: Fact, batches: boolean) {
  // Shared order charges already have separate allocation facts. Only add the direct opening lines.
  return openingLine(row) || row.basis === 'unallocated' ||
    (batches && row.basis === 'allocated' && row.deliveryId === null)
}
const isRefundReview = (row: Fact) => row.kind === 'refund' && row.basis === 'coverage' &&
  row.currency === null && row.amount === null
const refundReviews = computed(() => {
  const current = evidenceScope.value
  if (!current || !('orderId' in current)) return []
  return report.value?.facts.filter(row => row.orderId === current.orderId && isRefundReview(row)) ?? []
})
const evidence = computed(() => (report.value?.facts ?? []).filter(row => {
  const current = evidenceScope.value
  if (!current) return selection.value === '' || row.orderId === selection.value
  if (row.currency !== current.currency) return false
  if ('group' in current) return unassigned(row, current.view === 'batches') && groupKey(row) === current.group
  // Order totals use direct order facts. Shared allocations are evidence for their purchase totals.
  if ('orderId' in current) return row.orderId === current.orderId && !isRefundReview(row) && row.basis !== 'allocated' && row.basis !== 'unallocated'
  if (row.purchaseId !== current.purchaseId) return false
  // Batch totals use direct realized entries on their exact receipt; purchases also include their allocated shares.
  return current.view === 'batches' ? row.deliveryId === current.deliveryId && row.basis === 'realized'
    : row.basis === 'realized' || row.basis === 'allocated'
}))
function inspect(current: EvidenceScope) {
  evidenceScope.value = current
  selection.value = ''
  panel.value = 'evidence'
  void nextTick(() => evidenceHeading.value?.focus())
}
function inspectGroup(key: string, entry: UnassignedGroup) {
  inspect({ group: key, view: panel.value === 'batches' ? 'batches' : 'purchases', source: entry.source, currency: entry.currency })
}
function inspectLayer(row: Layer) {
  inspect({ view: row.deliveryId ? 'batches' : 'purchases', purchaseId: row.purchaseId, deliveryId: row.deliveryId,
    currency: row.currency })
}
function showAllEvidence() {
  evidenceScope.value = undefined
  selection.value = ''
  void nextTick(() => evidenceHeading.value?.focus())
}
function returnToTotals() {
  if (!evidenceScope.value) return
  panel.value = evidenceScope.value.view
  evidenceScope.value = undefined
  void nextTick(() => resultsHeading.value?.focus())
}
function applyDates() {
  if (range.value.from !== from.value || range.value.through !== through.value) {
    if (evidenceScope.value && panel.value === 'evidence') panel.value = evidenceScope.value.view
    evidenceScope.value = undefined
    selection.value = ''
  }
  range.value = { from: from.value, through: through.value }
}
const residuals = computed(() => {
  const grouped = new Map<string, UnassignedGroup>()
  for (const row of report.value?.facts ?? []) {
    if (!unassigned(row, panel.value === 'batches')) continue
    const key = groupKey(row)
    const group = grouped.get(key) ?? { source: row.orderId === null ? 'Supplier' : 'Order',
      currency: row.currency, count: 0, unknown: 0, amount: null }
    group.count++
    if (row.amount === null) group.unknown++
    else group.amount = addFinancialAmounts(group.amount ?? '0', row.amount)
    grouped.set(key, group)
  }
  return [...grouped.entries()]
})
const layerRows = computed(() => panel.value === 'purchases' ? report.value?.purchaseTotals : report.value?.batchTotals)
const word = (key: string) => key.replaceAll('-', ' ')
const date = (value: string) => new Date(value).toISOString().replace('T',' ').slice(0,16) + ' UTC'
watch(() => props.workspaceId, () => {
  evidenceScope.value = undefined
  selection.value = ''
})

watch([() => props.workspaceId, () => props.refreshKey, range, refresh], async (_, __, cleanup) => {
  let active = true
  cleanup(() => { active = false })
  error.value = ''; loading.value = true
  const requested = range.value
  try {
    const next = await read('financials?' + new URLSearchParams(requested), valid.FinancialReport,
      { headers: { 'X-Workspace-Id': props.workspaceId } })
    if (next.from !== requested.from || next.through !== requested.through) throw new ContractFailure()
    for (const item of next.finishedInventory ?? []) {
      if (item.parcelLabel && !item.toteCode) throw new ContractFailure()
      if (item.costs.some(cost => cost.openingItemMinor !== undefined &&
          (cost.currency !== 'USD' || cost.knownItemMinor === null ||
            scaledMinor(cost.openingItemMinor) > scaledMinor(cost.knownItemMinor)))) throw new ContractFailure()
    }
    if (active) {
      report.value = next
      if (selection.value && !next.orders.some(item => item.orderId === selection.value)) selection.value = ''
    }
  } catch (reason) {
    if (active) { report.value = undefined; error.value = explain(reason); emit('failure',reason) }
  } finally { if (active) loading.value = false }
}, { immediate: true })
</script>

<template>
  <div class="financials">
    <section class="panel">
      <header class="panel-head"><h2>Profit and cost basis</h2><a v-if="exportLink && !loading" :href="exportLink">Export period CSV</a></header>
      <form class="finance-controls" aria-label="Financial reporting period" @submit.prevent="applyDates">
        <label>From <input v-model="from" type="date" required></label>
        <label>Through <input v-model="through" type="date" :min="from" required></label>
        <button type="submit" :disabled="loading">Apply dates</button>
      </form>
      <p v-if="loading" class="finance-note" role="status">Reading financial evidence…</p>
      <p v-if="error" class="finance-note warning" role="alert">{{ error }} <button @click="++refresh">Retry</button></p>
      <p v-if="report" class="finance-note">Inclusive UTC event dates · {{ report.from }} to {{ report.through }}. Inventory is current at {{ date(report.asOf) }}.</p>
    </section>

    <template v-if="report && !loading">
      <nav class="finance-tabs" aria-label="Financial views">
        <button v-for="(label,key) in periods" :key="key" :aria-pressed="panel === key" @click="panel = key">{{ label }}</button>
      </nav>
      <section v-if="panel === 'orders'" class="panel">
        <header class="panel-head"><h2 ref="resultsHeading" tabindex="-1">Realized order results</h2></header>
        <div v-if="report.totals.length" class="finance-cards">
          <div v-for="total in report.totals" :key="total.currency || 'unknown'">
            <small>{{ total.currency || 'Currency unknown' }} · Known contribution</small>
            <strong>{{ money(total.knownContribution,total.currency) }}</strong>
            <span>{{ total.incompleteOrderCount }} order rows with missing evidence</span>
          </div>
        </div>
        <div class="finance-table" v-if="report.orderTotals.length">
          <table>
            <caption class="sr-only">Realized financial totals by order and currency</caption>
            <thead><tr><th scope="col">Order</th><th scope="col">Seller revenue</th><th scope="col">Discount</th><th scope="col">Fees</th>
              <th scope="col">Postage</th><th scope="col">Refund</th><th scope="col">COGS</th><th scope="col">Pass-through</th><th scope="col">Known contribution</th><th scope="col">Coverage</th></tr></thead>
            <tbody>
              <tr v-for="row in report.orderTotals" :key="row.orderId + ':' + row.currency">
                <th scope="row"><button type="button" @click="inspect({ view: 'orders', orderId: row.orderId, currency: row.currency })"
                    :aria-describedby="'order-currency-' + row.orderId + '-' + row.currency">Order {{ row.orderId }}</button>
                  <small :id="'order-currency-' + row.orderId + '-' + row.currency">{{ currencyLabel(row.currency) }}</small></th>
                <td>{{ money(row.knownSellerRevenue,row.currency) }}</td><td>{{ money(row.knownDiscount,row.currency) }}</td>
                <td>{{ money(row.knownFees,row.currency) }}</td><td>{{ money(row.knownPostage,row.currency) }}</td>
                <td>{{ money(row.knownRefund,row.currency) }}</td><td>{{ money(row.knownCostOfGoods,row.currency) }}</td>
                <td>{{ money(row.knownPassThrough,row.currency) }}</td><td>{{ money(row.knownContribution,row.currency) }}</td>
                <td>{{ row.knownBasisQuantity }}/{{ row.shippedQuantity }} handed units with item basis
                  <small v-if="row.returnedQuantity">{{ row.returnedQuantity }} returned</small>
                  <small v-if="row.missing.length">{{ row.missing.map(word).join(', ') }}</small></td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="finance-note">No realized order evidence in this period.</p>
      </section>

      <section v-if="panel === 'purchases' || panel === 'batches'" class="panel">
        <header class="panel-head"><h2 ref="resultsHeading" tabindex="-1">Realized {{ panel === 'purchases' ? 'purchase' : 'batch' }} results</h2></header>
        <div v-if="residuals.length" class="finance-note">
          <h3>Unattributed amounts</h3>
          <p v-if="report.facts.some(openingLine)">Opening stock sales and costs have no linked purchase. These totals also include unmatched order charges.</p>
          <p v-for="[key,entry] in residuals" :key="key">
            <button type="button" @click="inspectGroup(key, entry)">{{ entry.source }} · {{ entry.currency || 'Currency unknown' }}</button>
            Known amount {{ money(entry.amount,entry.currency) }} · {{ entry.count }} entries · {{ entry.unknown }} with unknown amounts
          </p>
        </div>
        <div v-if="layerRows?.length" class="finance-table">
          <table>
            <caption class="sr-only">Realized financial totals by {{ panel === 'purchases' ? 'purchase' : 'receipt batch' }} and currency</caption>
            <thead><tr><th scope="col">{{ panel === 'purchases' ? 'Purchase' : 'Receipt batch' }}</th>
              <th scope="col">Merchandise</th><th scope="col">Discount</th><th scope="col">Fees</th>
              <th scope="col">COGS</th><th scope="col">Known contribution</th><th scope="col">Coverage</th></tr></thead>
            <tbody><tr v-for="row in layerRows" :key="row.purchaseId + ':' + row.deliveryId + ':' + row.currency">
              <th scope="row"><button type="button" class="evidence-button" @click="inspectLayer(row)"
                  :aria-describedby="'layer-currency-' + (row.deliveryId ?? row.purchaseId) + '-' + row.currency">{{ layerLabel(row) }}</button>
                <small :id="'layer-currency-' + (row.deliveryId ?? row.purchaseId) + '-' + row.currency">{{ currencyLabel(row.currency) }}</small>
                <small v-if="row.deliveryId && receipts.has(row.deliveryId)">{{ row.deliveryId }}</small></th>
              <td>{{ money(row.knownMerchandise,row.currency) }}</td><td>{{ money(row.knownDiscount,row.currency) }}</td>
              <td>{{ money(row.knownFees,row.currency) }}</td><td>{{ money(row.knownCostOfGoods,row.currency) }}</td>
              <td>{{ money(row.knownContribution,row.currency) }}</td>
              <td>{{ row.knownBasisQuantity }}/{{ row.shippedQuantity }} handed units with item basis
                <small v-if="row.missing.length">{{ row.missing.map(word).join(', ') }}</small></td>
            </tr></tbody>
          </table>
        </div>
        <p v-else class="finance-note">No attributable activity in this period.</p>
      </section>

      <FinancialInvoiceAllocation v-if="panel === 'purchases'"
        :workspace-id="workspaceId" :csrf="csrf" :enabled="enabled" :invoices="report.invoiceCandidates"
        @saved="++refresh" @failure="emit('failure',$event)" />

      <OpeningValuation v-if="panel === 'valuation' && report.openingInventory.length" :positions="report.openingInventory" />
      <section v-if="panel === 'valuation' && report.finishedInventory?.length" class="panel" aria-label="Finished resale inventory">
        <header class="panel-head"><h2>Finished resale inventory</h2></header>
        <div class="finance-table">
          <table>
            <thead><tr><th scope="col">Finished item</th><th scope="col">Build project</th>
              <th scope="col">Location</th><th scope="col">Material basis</th></tr></thead>
            <tbody><tr v-for="row in report.finishedInventory" :key="row.positionId">
              <th scope="row"><a :href="'#inventory/finished/' + row.positionId">{{ row.catalog.itemNumber }} · {{ row.catalog.name }}</a>
                <small>{{ partDescription(row.catalog) }}</small></th>
              <td><a :href="'#projects/' + row.projectId">{{ row.projectName }}</a></td>
              <td><template v-if="row.toteCode"><template v-if="row.parcelLabel">Parcel {{ row.parcelLabel }} / source tote </template><template v-else>Tote </template>{{ row.toteCode }} · Source bin {{ row.binCode }}</template><template v-else>{{ row.binCode }}</template>
                <strong v-if="row.disposition?.state === 'quarantined' || (row.returnOrderId && row.inspection?.reviewRequired)"> · In quarantine</strong>
                <small v-else-if="row.disposition && !row.returnOrderId">Recovered</small>
                <small v-if="row.returnOrderId">Returned from <a :href="'#fulfillment/' + row.returnOrderId + '/custody'">order {{ row.returnOrderId }}</a></small>
                <FinishedInspectionSummary v-if="row.inspection" :inspection="row.inspection" :disposition="row.disposition" />
              </td>
              <td><div v-for="cost in row.costs" :key="cost.currency" class="finished-cost">
                <strong v-if="cost.complete && cost.knownItemMinor !== null && cost.adjustmentMinor !== null">
                  {{ minorMoney(addFinancialAmounts(cost.knownItemMinor, cost.adjustmentMinor), cost.currency) }}
                </strong>
                <strong v-else>{{ cost.currency }} · Incomplete cost</strong>
                <small>Known item cost · {{ minorMoney(cost.knownItemMinor, cost.currency) }}</small>
                <small v-if="cost.openingItemMinor != null">Includes owner-declared opening basis · {{ minorMoney(cost.openingItemMinor, cost.currency) }}</small>
                <small>Known adjustments · {{ minorMoney(cost.adjustmentMinor, cost.currency) }}</small>
                <small v-if="cost.complete">Complete cost coverage</small>
              </div></td>
            </tr></tbody>
          </table>
        </div>
      </section>
      <section v-if="panel === 'valuation'" class="panel">
        <header class="panel-head"><h2>Inventory basis and asking value</h2></header>
        <p v-if="report.openingInventory.length" class="finance-note">Asking values cover backed V2 offers only. Opening stock is valued separately at its declared cost.</p>
        <div class="finance-cards" v-if="report.estimates.length">
          <div v-for="row in report.estimates" :key="row.currency">
            <small>{{ row.currency }} · Backed asking value estimate</small>
            <strong>{{ money(row.askingValue,row.currency) }}</strong>
            <span>{{ row.quantity }} backed units · {{ row.unverifiedQuantity }} with unverified price precision</span>
          </div>
        </div>
        <div v-if="report.inventory.length" class="finance-table">
          <table>
            <thead><tr><th scope="col">Receipt batch</th><th scope="col">Open units</th><th scope="col">Original item cost</th>
              <th scope="col">Remaining item cost</th><th scope="col">Landed adjustment</th><th scope="col">Basis review</th></tr></thead>
            <tbody><tr v-for="row in report.inventory" :key="row.deliveryId">
              <th scope="row">{{ row.reference }}<small>{{ row.deliveryId }}</small></th>
              <td>{{ row.openQuantity }} of {{ row.originalQuantity }}</td><td>{{ money(row.originalItemCost,row.currency) }}
                <small v-if="row.itemCostPrecision === 'precision-unknown'">{{ row.recordedItemCostMinor }} recorded units · precision unknown</small></td>
              <td>{{ money(row.remainingItemCost,row.currency) }}</td><td>{{ money(row.remainingLandedAdjustment,row.currency) }}</td>
              <td>
                <span>{{ row.knownBasisQuantity }}/{{ row.openQuantity }} open units with item basis</span>
                <small v-if="!row.landedCoverageComplete">Landed coverage incomplete</small>
                <small v-if="row.knownLostAdjustment !== null">Assigned to lost units · {{ money(row.knownLostAdjustment,row.currency) }}</small>
                <small v-if="row.unallocatedTransformAdjustment !== null">Transformation allocation pending · {{ money(row.unallocatedTransformAdjustment,row.currency) }}</small>
                <small v-if="row.sourceDeliveryId">Source {{ row.sourceDeliveryId }}</small>
              </td>
            </tr></tbody>
          </table>
        </div>
        <p v-else class="finance-note">No V2 inventory receipts recorded.</p>
      </section>

      <section v-if="panel === 'evidence'" class="panel" aria-labelledby="financial-evidence-heading">
        <header class="panel-head"><h2 ref="evidenceHeading" id="financial-evidence-heading" tabindex="-1">Financial evidence</h2>
          <label v-if="!evidenceScope">Order <select v-model="selection"><option value="">All records</option>
            <option v-for="row in report.orders" :key="row.orderId" :value="row.orderId">{{ row.orderId }}</option></select></label>
        </header>
        <div v-if="evidenceScope" class="finance-note evidence-scope">
          <h3>{{ scopeLabel }}</h3>
          <p>{{ report.from }} to {{ report.through }} · Inclusive UTC dates</p>
          <p v-if="'deliveryId' in evidenceScope && evidenceScope.deliveryId">Receipt ID {{ evidenceScope.deliveryId }}</p>
          <p v-if="selectedTotal?.missing.length">Missing evidence · {{ selectedTotal.missing.map(word).join(', ') }}</p>
          <div class="evidence-actions">
            <button type="button" @click="returnToTotals">Back to {{ periods[evidenceScope.view] }}</button>
            <button type="button" @click="showAllEvidence">Show all evidence</button>
          </div>
        </div>
        <section v-if="refundReviews.length" class="finance-note" aria-label="Order refund reviews">
          <h3>Order refund reviews</h3>
          <p>These reviews apply to the whole order across currencies. They do not add a monetary entry.</p>
          <ul>
            <li v-for="row in refundReviews" :key="row.evidenceId">
              <strong>No refund recorded at {{ date(row.occurredAt) }}</strong> · Order {{ row.orderId }} · Revision {{ row.orderRevision }}
              <div>{{ row.evidence }}</div><small>{{ row.evidenceId }}</small>
            </li>
          </ul>
        </section>
        <details v-if="settlementOrder" class="finance-note">
          <summary>Record observed settlement for order {{ settlementOrder.orderId }}</summary>
          <FinancialSettlement :key="workspaceId + settlementOrder.orderId" :workspace-id="workspaceId" :csrf="csrf"
            :enabled="enabled" :order-id="settlementOrder.orderId" :revision="settlementOrder.revision" :date="today"
            @saved="++refresh" @failure="emit('failure',$event)" />
        </details>
        <div v-if="evidence.length" class="finance-table">
          <table>
            <caption class="sr-only">{{ evidenceScope ? 'Evidence for ' + scopeLabel : 'Financial evidence records' }}</caption>
            <thead><tr><th scope="col">Date and basis</th><th scope="col">Entry</th><th scope="col">Amount</th>
              <th scope="col">Source evidence</th><th scope="col">Related records</th></tr></thead>
            <tbody><tr v-for="(row,index) in evidence" :key="row.evidenceId + row.kind + index">
              <td>{{ date(row.occurredAt) }}<small>{{ word(row.dateBasis) }}</small></td>
              <th scope="row">{{ word(row.kind) }}<small>{{ word(row.basis) }}</small></th>
              <td>{{ money(row.amount,row.currency) }}
                <small v-if="row.amountPrecision === 'precision-unknown'">{{ row.recordedMinor }} recorded units · precision unknown</small></td>
              <td><template v-if="openingLine(row) || row.kind === 'finished-opening-material' || row.kind === 'personal-opening-material'">
                  <strong>Opening stock</strong><span v-if="row.positionId && openingBins.has(row.positionId)"> · {{ openingBins.get(row.positionId) }}</span><br>
                </template>
                <small v-if="row.finishedPackId">Finished build · pack {{ row.finishedPackId }}</small>
                <small v-if="row.amountPrecision === 'opening-declaration'">Owner-declared opening basis</small>
                {{ row.evidence }}<small>{{ row.externalReference }}</small><small>{{ row.evidenceId }}</small></td>
              <td><a v-if="row.orderId" :href="'#fulfillment/' + row.orderId">Order {{ row.orderId }}</a>
                <small v-if="row.orderRevision">Revision {{ row.orderRevision }}</small>
                <small v-if="row.purchaseId"><a :href="'#receiving/' + row.purchaseId">Purchase {{ row.purchaseId }}</a></small>
                <small v-if="row.deliveryId">{{ batchLabel(row.deliveryId) }}</small>
                <a v-if="row.positionId && ['finished-loss', 'finished-recovery', 'finished-loss-adjustment'].includes(row.kind)"
                  :href="'#inventory/finished/' + row.positionId">View finished item</a>
                <a v-if="row.kind === 'personal-opening-material' && row.externalReference"
                  :href="'#projects/' + row.externalReference">View personal build</a>
                <template v-if="row.kind === 'finished-opening-material'">
                  <a :href="'#inventory/finished/' + row.evidenceId">View finished item</a>
                  <a v-if="row.externalReference" :href="'#projects/' + row.externalReference">View resale build</a>
                  <a v-if="row.positionId" :href="'#inventory/opening-count/' + row.positionId">Inspect original opening position</a>
                </template>
                <small v-if="row.parcelId">Parcel {{ row.parcelId }}</small>
                <small v-if="row.inventoryId">Lot {{ row.inventoryId }}</small>
                <small v-if="row.quantity !== null">{{ row.quantity }} units</small><small v-if="row.slots">Slots {{ row.slots }}</small></td>
            </tr></tbody>
          </table>
        </div>
        <p v-else class="finance-note">{{ evidenceScope ? 'No matching financial evidence in this period.' :
          'No financial evidence in this period.' }}</p>
      </section>
    </template>
  </div>
</template>

<style scoped>
.financials {display:grid;gap:16px;min-width:0}
.finance-controls,.finance-tabs {display:flex;flex-wrap:wrap;align-items:end;gap:8px}
.finance-controls,.finance-note {padding:12px 16px;margin:0}
.finance-tabs button[aria-pressed=true] {border-color:#225737;color:#17422a;background:#e7f1ea}
.finance-cards {display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;padding:12px 16px}
.finance-cards div {display:grid;gap:4px;border:1px solid var(--line);padding:12px}
.finance-cards strong {font-size:1.35rem}
.financials .panel-head a {color:var(--ink);font-size:.875rem;font-weight:600;text-underline-offset:3px}
.finance-table {max-width:100%;overflow-x:auto}
.finance-table th:first-child {width:auto}
.finance-table thead th {overflow-wrap:normal}
.finance-table tbody th {background:transparent;color:var(--ink);text-transform:none;letter-spacing:normal;font-size:inherit}
.finance-table th[scope=row] {min-width:8rem}
.finance-table :is(td,th) {word-break:normal}
.finance-table td {min-width:5rem;overflow-wrap:break-word}
.finance-table td:last-child {min-width:9rem}
.finance-table th[scope=row] small {color:var(--muted)}
.finance-table table {width:100%;table-layout:auto;border-collapse:collapse;text-align:start;font-size:.88rem}
.finance-table td,.finance-table th {padding:10px 12px;vertical-align:top;border-top:1px solid var(--line);text-align:start}
.finance-table td {font-variant-numeric:tabular-nums}
.finished-cost + .finished-cost {margin-top:.65rem}
.finance-table small {display:block;overflow-wrap:anywhere;font-weight:400}
.finance-note summary {cursor:pointer}
.evidence-scope :is(h3,p) {margin:0 0 6px;overflow-wrap:anywhere}
.evidence-actions {display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
.evidence-button {max-width:15rem;overflow-wrap:anywhere;text-align:start}
.sr-only {position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
</style>
