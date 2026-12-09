<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { api, type OrderContentsFilter, type OrderDiscoveryPage, type OrderDiscoverySweepSummary } from './api'
import { label, requestReasons, time } from './presentation'
import MarketplaceAdmission from './MarketplaceAdmission.vue'

const props = defineProps<{ workspaceId: string; refreshKey: number }>()
const emit = defineEmits<{ failure: [unknown] }>()
const result = ref<OrderDiscoveryPage>()
const cursors = ref<string[]>([])
const contentsFilter = ref<OrderContentsFilter>('all')
const displayedFilter = ref<OrderContentsFilter>()
const currentList = computed(() => displayedFilter.value === contentsFilter.value)
const emptyContents = {
  all: 'No order IDs have been recorded.',
  awaiting: 'No orders are awaiting first accepted contents.',
  review: 'No orders need contents review.'
}
const loading = ref(false)
const error = ref('')
const ordersHeading = ref<HTMLElement>()
const ordersTitle = 'Discovered order IDs'
let generation = 0

const sweeps = computed(() => [
  { title: 'Latest complete sweep', summary: result.value?.latestComplete, empty: 'No complete sweep recorded.' },
  { title: 'Latest attempt', summary: result.value?.latestAttempt, empty: 'No attempts recorded.' }
])

async function load(target: string[], paging = false) {
  const current = ++generation
  loading.value = true
  error.value = ''
  try {
    const page = await api.orderDiscovery(props.workspaceId, target.at(-1), contentsFilter.value)
    if (current !== generation) return
    result.value = page
    displayedFilter.value = contentsFilter.value
    cursors.value = target
    if (paging) {
      await nextTick()
      if (current === generation) ordersHeading.value?.focus()
    }
  } catch (reason) {
    if (current !== generation) return
    emit('failure', reason)
    error.value = 'Could not read order discovery. Refresh to try again.'
  } finally {
    if (current === generation) loading.value = false
  }
}

function previous() {
  if (!loading.value && cursors.value.length) void load(cursors.value.slice(0, -1), true)
}

function next() {
  const before = result.value?.nextBefore
  if (!loading.value && before) void load([...cursors.value, before], true)
}

watch([() => props.refreshKey, contentsFilter], () => { void load([]) }, { immediate: true })
onBeforeUnmount(() => { ++generation })

const unknownCoverage = {
  failed: 'Read failed', interrupted: 'Read interrupted', pending: 'Read pending'
}
const failureReasons = {
  ...requestReasons,
  'http-error': 'The simulator returned an error.',
  'invalid-response': 'The response could not be verified.',
  simulator_identity_unverified: 'The responding simulator could not confirm the commissioned store identity.',
  unavailable: 'The simulator was unavailable.'
}

function coverage(scope: OrderDiscoverySweepSummary['scopes'][number]) {
  if (scope.status !== 'read') return unknownCoverage[scope.status] + ' · Order count unknown'
  return scope.orderCount + (scope.orderCount === 1 ? ' order read' : ' orders read')
}
</script>

<template>
  <div class="order-discovery">
    <p v-if="loading" class="message" role="status">Loading order discovery…</p>
    <p v-if="error" class="warning" role="alert">{{ error }} <span v-if="result && currentList">Showing the last verified page.</span></p>
    <template v-if="result">
      <div class="sweeps">
        <section v-for="sweep in sweeps" :key="sweep.title" class="panel" :aria-label="sweep.title">
          <header class="panel-head">
            <h2>{{ sweep.title }}</h2>
            <span v-if="sweep.summary" class="tag" :class="{ held: sweep.summary.status !== 'complete' }">{{ label(sweep.summary.status) }}</span>
          </header>
          <template v-if="sweep.summary">
            <div class="sweep-times">
              <span>Started <time :datetime="sweep.summary.startedAt">{{ time(sweep.summary.startedAt) }}</time></span>
              <span v-if="sweep.summary.finishedAt">Finished <time :datetime="sweep.summary.finishedAt">{{ time(sweep.summary.finishedAt) }}</time></span>
            </div>
            <dl class="scope-coverage">
              <div v-for="scope in sweep.summary.scopes" :key="String(scope.filed)">
                <dt>{{ scope.filed ? 'Filed' : 'Unfiled' }}</dt>
                <dd>{{ coverage(scope) }}</dd>
                <dd v-if="scope.reason && scope.reason !== 'interrupted'" class="muted">{{ failureReasons[scope.reason] }}</dd>
                <dd v-if="scope.observedAt" class="muted"><time :datetime="scope.observedAt">{{ time(scope.observedAt) }}</time></dd>
              </div>
            </dl>
          </template>
          <p v-else class="empty">{{ sweep.empty }}</p>
        </section>
      </div>
      <MarketplaceAdmission :workspace-id="workspaceId" :refresh-key="refreshKey" @failure="emit('failure', $event)" />
      <section class="panel" :aria-label="ordersTitle">
        <header class="panel-head"><h2 ref="ordersHeading" tabindex="-1">{{ ordersTitle }}</h2></header>
        <label class="contents-filter">Order contents
          <select v-model="contentsFilter">
            <option value="all">All discovered orders</option>
            <option value="awaiting">Awaiting first accepted contents</option>
            <option value="review">Needs review</option>
          </select>
        </label>
        <p class="order-note">Filing reflects the last sighting of each order ID.</p>
        <div v-if="currentList && result.orders.length" class="table-wrap">
          <table :aria-label="ordersTitle">
            <thead><tr><th scope="col">Order ID</th><th scope="col">Last seen</th><th scope="col">Filing at last sighting</th><th scope="col">Order contents</th></tr></thead>
            <tbody>
              <tr v-for="order in result.orders" :key="order.orderId">
                <th scope="row"><a :href="'#order-discovery/' + order.orderId">{{ order.orderId }}</a></th>
                <td><span class="mobile-label" aria-hidden="true">Last seen</span><time :datetime="order.lastSeenAt">{{ time(order.lastSeenAt) }}</time></td>
                <td><span class="mobile-label" aria-hidden="true">Filing at last sighting</span>{{ order.filed ? 'Filed' : 'Unfiled' }}</td>
                <td v-if="order.contents">
                  <span class="mobile-label" aria-hidden="true">Order contents</span>
                  {{ order.contents.acceptedRevision === null ? 'Awaiting first accepted contents' : 'Accepted revision ' + order.contents.acceptedRevision }}
                  <strong v-if="order.contents.openReview" class="review-state">Needs review</strong>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else-if="currentList" class="empty">{{ cursors.length ? 'No order IDs on this page.' : emptyContents[contentsFilter] }}</p>
        <div v-if="currentList && (cursors.length || result.nextBefore)" class="paging">
          <button v-if="cursors.length" :aria-disabled="loading" @click="previous">Previous page</button>
          <button v-if="result.nextBefore" :aria-disabled="loading" @click="next">Next page</button>
        </div>
      </section>
    </template>
  </div>
</template>

<style scoped>
.order-discovery { overflow-wrap: anywhere }
.contents-filter { display: grid; gap: 6px; max-width: 22rem; margin: 12px 17px }
.contents-filter select { max-width: 100% }
.review-state { display: block; color: #81420d }
.mobile-label { display: none }
.sweeps { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; margin-bottom: 16px }
.sweep-times, .paging { display: flex; flex-wrap: wrap; gap: 6px 14px; border-top: 1px solid var(--line); padding: 12px 17px }
.sweep-times, .order-note, .muted { color: var(--muted); font-size: 13px }
.scope-coverage { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin: 0 17px 16px }
.scope-coverage div { border-left: 3px solid var(--line); padding: 9px 12px; background: var(--soft) }
.scope-coverage dt { font-weight: 650 }
.scope-coverage dd { margin-top: 3px; font-size: 13px }
.order-note { padding: 0 17px 12px }
.paging button { min-height: 36px }
.paging button[aria-disabled=true] { opacity: .55; cursor: default }
thead th:first-child { width: 28% }
tbody th { color: var(--ink); background: none; font-size: 13px; letter-spacing: normal; font-variant-numeric: tabular-nums }
tbody a { color: var(--ink); display: inline-block; min-height: 24px; padding-block: 3px }
@media (max-width: 900px) { .sweeps { grid-template-columns: minmax(0, 1fr) } }
@media (max-width: 600px) {
  .table-wrap table, .table-wrap tbody { display: block }
  .table-wrap thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%) }
  tbody tr { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 12px; padding: 12px 17px; border-top: 1px solid var(--line) }
  tbody th, tbody td { padding: 0; border: 0 }
  tbody th, tbody td:last-child { grid-column: 1 / -1 }
  .mobile-label { display: block; margin-bottom: 2px; font-size: 12px; font-weight: 600; color: var(--muted) }
  .scope-coverage div { padding-inline: 8px }
}
</style>
