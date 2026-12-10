<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ApiFailure, api, type OrderRevisionLine as Line, type OrderRevisionPage } from './api'
import OrderRevisionLine from './OrderRevisionLine.vue'
import { label, requestReasons, time } from './presentation'

const props = defineProps<{ workspaceId: string; orderId: string; revision?: number; refreshKey: number }>()
const emit = defineEmits<{ failure: [unknown] }>()
const result = ref<OrderRevisionPage>()
const loading = ref(false)
const error = ref('')
let generation = 0

watch(() => [props.revision, props.refreshKey] as const, async ([revision], prior) => {
  const current = ++generation
  if (revision !== prior?.[0]) result.value = undefined
  loading.value = true
  error.value = ''
  try {
    const page = await api.orderRevisions(props.workspaceId, props.orderId, revision)
    if (current === generation) result.value = page
  } catch (reason) {
    if (current !== generation) return
    emit('failure', reason)
    if (reason instanceof ApiFailure && reason.status === 404) {
      result.value = undefined
      error.value = revision === undefined ? 'This order could not be found.' : 'This accepted revision could not be found.'
    } else error.value = 'Could not read order revisions. Refresh to try again.'
  } finally {
    if (current === generation) loading.value = false
  }
}, { immediate: true })
onBeforeUnmount(() => { ++generation })

const historyTitle = 'Accepted revision history'
const reviewTitle = 'Open review'
const attemptTitle = 'Latest read attempt'
const emptyTitle = 'Accepted evidence'
const lineTitle = 'Original item batches'
const removedTitle = 'Removed lines'
const href = (revision?: number) => '#order-discovery/' + props.orderId + (revision === undefined ? '' : '/revisions/' + revision)
const latest = computed(() => result.value?.revisions[0]?.revision)
const selected = computed(() => result.value?.selected)
const previous = computed(() => result.value?.previous)
const history = computed(() => {
  const rows = result.value?.revisions ?? []
  const detail = selected.value
  return detail && !rows.some(row => row.revision === detail.revision) ? [...rows, detail] : rows
})
const current = computed(() => selected.value?.revision === latest.value)
const revisionTitle = computed(() => (current.value ? 'Current' : 'Historical') + ' accepted revision ' + selected.value?.revision)
const review = computed(() => result.value?.openReview)
const latestAttempt = computed(() => result.value?.latestAttempt)
const reasons: Record<string, string> = {
  ...requestReasons,
  'http-error': 'The simulator returned an error.',
  unavailable: 'The simulator was unavailable.',
  'invalid-response': 'The response could not be verified.',
  'mismatched-order': 'The returned order ID did not match the requested order.',
  'incoherent-revision': 'The header and items referred to different simulator revisions.',
  'incomplete-batches': 'The returned item batches were incomplete.',
  'count-mismatch': 'The item counts did not match the header.',
  'ambiguous-lot': 'The item evidence could not identify each inventory lot reliably.',
  'shipment-store-unverified': 'Read this order again from the store that received its shipment. The order and items must identify the same store and version.',
  'revision-conflict': 'The same simulator revision contained conflicting evidence.',
  'older-revision': 'The simulator returned an older revision.',
  interrupted: 'The read was interrupted.'
}
const reasonText = (reason: string | null) => reason ? (reasons[reason] ?? label(reason)) : 'Reason unavailable.'
const stages = { header: 'Order header', items: 'Item batches', coherence: 'Revision verification' }

const moneyFields = [
  ['subtotal', 'Subtotal'], ['grandTotal', 'Grand total'], ['shipping', 'Shipping'], ['insurance', 'Insurance'],
  ['etc1', 'Other charge 1'], ['etc2', 'Other charge 2'], ['credit', 'Credit'], ['coupon', 'Coupon']
] as const

const priorLines = computed(() => new Map(previous.value?.lines.map(line => [line.inventoryId, line])))
const itemFields = ['itemNumber', 'itemType', 'quantity', 'condition', 'colorId', 'completeness', 'description', 'currencyCode'] as const
function amountValue(amount: string | null) {
  const value = amount?.includes('.') ? amount.replace(/0+$/, '').replace(/\.$/, '') : amount
  return value === '-0' ? '0' : value
}
function change(line: Line) {
  if (!previous.value) return
  const prior = priorLines.value.get(line.inventoryId)
  if (!prior) return 'Added'
  if (itemFields.some(field => line[field] !== prior[field]) || amountValue(line.unitPrice) !== amountValue(prior.unitPrice)) return 'Amended'
}
const batches = computed(() => {
  const groups: Line[][] = []
  for (const line of selected.value?.lines ?? []) (groups[line.batch - 1] ??= []).push(line)
  return groups
})
const removed = computed(() => {
  const selectedIds = new Set(selected.value?.lines.map(line => line.inventoryId))
  return previous.value?.lines.filter(line => !selectedIds.has(line.inventoryId)) ?? []
})
</script>

<template>
  <div class="order-revisions">
    <a class="back" href="#order-discovery">Back to order discovery</a>
    <p v-if="loading" class="message" role="status">Loading order revisions…</p>
    <p v-if="error" class="warning" role="alert">{{ error }} <span v-if="result">Showing the last verified revision view.</span></p>
    <template v-if="result">
      <section v-if="review" class="panel review" :aria-label="reviewTitle">
        <header class="panel-head">
          <h2>{{ reviewTitle }}</h2>
          <time :datetime="review.finishedAt ?? review.startedAt">{{ time(review.finishedAt ?? review.startedAt) }}</time>
        </header>
        <p class="review-message">{{ reasonText(review.reason) }}</p>
        <dl class="review-details">
          <div v-if="review.stage"><dt>Review stage</dt><dd>{{ stages[review.stage] }}</dd></div>
          <div><dt>Header version observed</dt><dd>{{ review.headerSimulatorRevision ?? 'Unknown' }}</dd></div>
          <div><dt>Item version observed</dt><dd>{{ review.itemsSimulatorRevision ?? 'Unknown' }}</dd></div>
          <div><dt>Read attempt reference</dt><dd>{{ review.id }}</dd></div>
        </dl>
        <p class="review-message" v-if="latest !== undefined">Current accepted evidence remains revision {{ latest }}.</p>
        <p class="review-message" v-else>No accepted evidence is available.</p>
      </section>
      <section v-if="latestAttempt && latestAttempt.id !== review?.id" class="panel" :aria-label="attemptTitle">
        <header class="panel-head">
          <h2>{{ attemptTitle }}</h2>
          <time :datetime="latestAttempt.finishedAt ?? latestAttempt.startedAt">{{ time(latestAttempt.finishedAt ?? latestAttempt.startedAt) }}</time>
        </header>
        <p class="review-message">{{ label(latestAttempt.status) }}<template v-if="latestAttempt.reason"> · {{ reasonText(latestAttempt.reason) }}</template></p>
      </section>
      <section v-if="history.length" class="panel" :aria-label="historyTitle">
        <header class="panel-head"><h2>{{ historyTitle }}</h2></header>
        <ul class="history">
          <li v-for="entry in history" :key="entry.revision">
            <a :href="href(entry.revision === latest ? undefined : entry.revision)"
              :aria-current="entry.revision === selected?.revision ? 'true' : undefined">
              <strong>Revision {{ entry.revision }}<template v-if="entry.revision === latest"> · Current</template></strong>
              <time :datetime="entry.observedAt">{{ time(entry.observedAt) }}</time>
            </a>
          </li>
        </ul>
      </section>
      <section v-if="selected" class="panel" :aria-label="revisionTitle">
        <header class="panel-head">
          <h2>{{ revisionTitle }}</h2>
          <time :datetime="selected.observedAt">{{ time(selected.observedAt) }}</time>
        </header>
        <a v-if="current" class="demand-link" :href="href() + '/customer-demand'">Customer demand and reservations</a>
        <dl class="summary">
          <div><dt>Provider status</dt><dd>{{ selected.status }}</dd></div>
          <div><dt>Date ordered</dt><dd><time v-if="selected.dateOrdered" :datetime="selected.dateOrdered">{{ time(selected.dateOrdered) }}</time><template v-else>Unknown</template></dd></div>
          <div><dt>Total quantity</dt><dd>{{ selected.totalCount }}</dd></div>
          <div><dt>Unique lot count</dt><dd>{{ selected.uniqueCount }}</dd></div>
          <div><dt>Original batch count</dt><dd>{{ selected.batchCount }}</dd></div>
          <div><dt>Simulator revision</dt><dd>{{ selected.simulatorRevision }}</dd></div>
          <div class="wide"><dt>Source request reference</dt><dd>{{ selected.requestId }}</dd></div>
        </dl>
        <h3 class="subhead">Order amounts</h3>
        <dl class="summary amounts">
          <div><dt>Order currency</dt><dd>{{ selected.cost.currencyCode ?? 'Unknown' }}</dd></div>
          <div v-for="[key, title] in moneyFields" :key="key"><dt>{{ title }}</dt><dd>{{ selected.cost[key] ?? 'Unknown' }}</dd></div>
        </dl>
      </section>
      <section v-else class="panel" :aria-label="emptyTitle">
        <header class="panel-head"><h2>{{ emptyTitle }}</h2></header>
        <p class="empty">No accepted order revisions have been recorded.</p>
      </section>
      <section v-if="selected" class="panel" :aria-label="lineTitle">
        <header class="panel-head"><h2>{{ lineTitle }}</h2></header>
        <p v-if="previous" class="comparison">Changes since <a :href="href(previous.revision)">revision {{ previous.revision }}</a></p>
        <p v-if="!batches.length" class="empty">This accepted revision contains no item batches.</p>
        <div v-for="(batch, index) in batches" :key="index" class="batch">
          <h3>Batch {{ index + 1 }}</h3>
          <ol>
            <li v-for="line in batch" :key="line.inventoryId">
              <OrderRevisionLine :line="line" :change="change(line)" />
              <a class="lot-evidence" :href="href(selected.revision) + '/lots/' + line.inventoryId">Review lot {{ line.inventoryId }} ownership</a>
            </li>
          </ol>
        </div>
      </section>
      <section v-if="removed.length" class="panel" :aria-label="removedTitle">
        <header class="panel-head"><h2>{{ removedTitle }}</h2></header>
        <p class="comparison">Evidence from <a :href="href(previous?.revision)">revision {{ previous?.revision }}</a></p>
        <ul class="removed">
          <li v-for="line in removed" :key="line.inventoryId"><OrderRevisionLine :line="line" change="Removed" /></li>
        </ul>
      </section>
    </template>
  </div>
</template>

<style scoped>
.order-revisions { display: grid; gap: 16px; overflow-wrap: anywhere }
.order-revisions a { color: #225737 }
.back { justify-self: start; padding-block: 4px; font-size: 13px; font-weight: 620 }
.panel-head time { color: var(--muted); font-size: 13px }
.review { background: #fcf3db; border-color: #dbc081 }
.review-message, .comparison { padding: 0 16px 12px; font-size: 13px }
.review-details, .summary { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(120px, 100%), 1fr)); gap: 10px 14px; padding: 12px 16px; font-size: 13px }
.summary { border-top: 1px solid var(--line) }
.review-details dt, .summary dt { color: var(--muted); font-size: 12px }
.summary dd { font-variant-numeric: tabular-nums }
.wide { grid-column: 1 / -1 }
.subhead, .batch h3 { margin: 0; padding: 10px 16px; font-size: 15px; background: var(--soft); border-top: 1px solid var(--line) }
.history, ol, .removed { list-style: none; margin: 0; padding: 0 }
.history li { border-top: 1px solid var(--line) }
.history a { display: flex; gap: 4px 18px; align-items: baseline; flex-wrap: wrap; padding: 8px 16px; font-size: 13px }
.history a:hover, .history a[aria-current] { background: var(--soft) }
.history a:focus-visible { outline-offset: -3px }
.history time { color: var(--muted) }
.comparison a { display: inline-block; min-height: 24px }
.lot-evidence { display: inline-block; margin: 0 16px 14px; min-height: 24px; font-size: 13px }
.demand-link { display: inline-block; margin: 3px 16px 10px; min-height: 24px; font-size: 14px; font-weight: 620 }
</style>
