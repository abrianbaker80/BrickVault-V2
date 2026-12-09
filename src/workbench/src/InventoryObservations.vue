<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { api, ApiFailure, ContractFailure, type InventoryObservationPage, type InventoryScopeRead, type InventorySweepDetail, type Workspace } from './api'
import { label, requestReasons, time } from './presentation'
import LotReadback from './LotReadback.vue'

const props = defineProps<{ workspace: Workspace; workspaceId: string; sweepId: string; connected: boolean }>()
const emit = defineEmits<{ failure: [unknown] }>()
const first = ref<InventoryObservationPage>()
const indexError = ref('')
const latest = computed(() => first.value?.attempts[0])
const comparisonSweep = computed(() => props.sweepId || latest.value?.id)
const target = computed(() => props.sweepId || first.value?.latestComplete?.id || latest.value?.id || '')
const detail = ref<InventorySweepDetail>()
const detailError = ref('')
const detailHeading = ref<HTMLElement>()
const cursors = ref<string[]>([])
const older = ref<InventoryObservationPage>()
const olderError = ref('')
const historyHeading = ref<HTMLElement>()
const historyTitle = 'Sweep history'
const cursor = computed(() => cursors.value.at(-1) || '')
const history = computed(() => cursor.value ? older.value : first.value)
const selectedTitle = computed(() => {
  if (props.sweepId) return 'Selected sweep'
  return first.value?.latestComplete ? 'Latest complete sweep' : 'Latest attempt'
})

function readError(reason: unknown, fallback: string) {
  emit('failure', reason)
  if (reason instanceof ApiFailure && reason.status === 404) return 'This sweep could not be found.'
  return fallback
}

watch(() => props.sweepId, async () => {
  await nextTick()
  detailHeading.value?.focus()
})

watch(cursor, async () => {
  await nextTick()
  historyHeading.value?.focus()
})

watch([() => props.workspace, () => props.connected], async (_, __, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  if (!props.connected) return
  try {
    const result = await api.inventoryObservations(props.workspaceId)
    if (current) { first.value = result; indexError.value = '' }
  } catch (reason) {
    if (current) indexError.value = readError(reason, 'Could not verify the sweep history. Refresh to try again.')
  }
}, { immediate: true })

watch([target, first, () => props.connected], async ([id], _, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  if (detail.value?.attempt.id !== id) { detail.value = undefined; detailError.value = '' }
  if (!id || !props.connected) return
  try {
    const result = await api.inventorySweep(props.workspaceId, id)
    if (!current) return
    const known = first.value?.latestComplete?.id === id ? first.value.latestComplete :
      history.value?.attempts.find(attempt => attempt.id === id)
    if (known && known.status !== 'unfinished' && known.status !== result.attempt.status) throw new ContractFailure()
    detail.value = result
    detailError.value = ''
  } catch (reason) {
    if (current) detailError.value = readError(reason, 'Could not verify the observed lots for this sweep. Refresh to try again.')
  }
}, { immediate: true })

watch([cursor, first, () => props.connected], async ([before], previous, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  if (before !== previous?.[0]) { older.value = undefined; olderError.value = '' }
  if (!before || !props.connected) return
  try {
    const result = await api.inventoryObservations(props.workspaceId, before)
    if (current) { older.value = result; olderError.value = '' }
  } catch (reason) {
    if (current) olderError.value = readError(reason, 'Could not verify this page of sweep history. Refresh to try again.')
  }
})

function scopeName(scope: 'Y' | 'S') { return scope === 'Y' ? 'Available' : 'Stockroom A' }
function coverage(scope: InventoryScopeRead) {
  if (scope.status === 'read') return scope.lotCount + (scope.lotCount === 1 ? ' lot read' : ' lots read')
  const states = { failed: 'Read failed', pending: 'Read pending', interrupted: 'Read interrupted', unread: 'Unread' }
  return states[scope.status] + ' · quantity unknown'
}
function reasonText(reason: InventoryScopeRead['reason']) {
  if (reason && Object.hasOwn(requestReasons, reason)) return requestReasons[reason as keyof typeof requestReasons]
  if (reason === 'http-error') return 'The simulator returned an error.'
  if (reason === 'invalid-response') return 'The simulator response could not be verified.'
  if (reason === 'unavailable') return 'The simulator was unavailable.'
  return ''
}
</script>

<template>
  <div class="observations">
    <nav class="related-inventory" aria-label="Simulator inventory tools">
      <a href="#observations/reconciliation">Reconcile all scopes or check a lot</a>
      <a href="#observations/publication">Listing requests and reconciliation</a>
    </nav>
    <p v-if="indexError" class="warning" role="alert">{{ indexError }} <span v-if="first">Showing the last verified history.</span></p>
    <p v-if="!first && !indexError" class="message" role="status">{{ connected ? 'Loading sweep history…' : 'Sweep history is unavailable.' }}</p>
    <aside v-if="latest && latest.status !== 'complete'" class="warning latest-attempt" aria-label="Latest attempt status">
      <strong>Latest attempt {{ latest.status }}</strong>
      <span>Started <time :datetime="latest.startedAt">{{ time(latest.startedAt) }}</time>.</span>
      <span v-for="scope in latest.scopes.filter(scope => scope.status !== 'read')" :key="scope.scope">
        {{ scopeName(scope.scope) }} · {{ coverage(scope) }}.
      </span>
      <a :href="'#observations/' + latest.id">View latest attempt</a>
    </aside>
    <p v-if="first && !first.latestComplete && latest" class="message" role="status">A complete sweep has yet to be recorded.</p>
    <LotReadback v-if="first && comparisonSweep" :key="comparisonSweep"
      :workspace-id="workspaceId" :sweep-id="comparisonSweep" :refresh-key="first" :selected="!!sweepId"
      :connected="connected" @failure="emit('failure', $event)" />
    <section v-if="first && !latest && !sweepId" class="panel" :aria-label="historyTitle">
      <div class="empty"><strong>No sweeps recorded.</strong><p>Lot observations will appear after the simulator inventory is read.</p></div>
    </section>
    <div v-if="target || latest" class="observation-layout">
      <section class="panel" :aria-label="selectedTitle">
        <header class="panel-head"><h2 ref="detailHeading" tabindex="-1">{{ selectedTitle }}</h2>
          <a v-if="sweepId && first?.latestComplete" href="#observations">View latest complete sweep</a>
        </header>
        <p v-if="detailError" class="warning" role="alert">{{ detailError }} <span v-if="detail">Showing the last verified read of this sweep.</span></p>
        <p v-if="!detail && !detailError" class="empty" role="status">{{ connected ? 'Loading observed lots…' : 'Observed lots are unavailable.' }}</p>
        <template v-if="detail">
          <div class="sweep-overview">
            <strong>{{ label(detail.attempt.status) }}</strong>
            <span>{{ detail.attempt.finishedAt ? 'Finished' : 'Started' }}
              <time :datetime="detail.attempt.finishedAt || detail.attempt.startedAt">{{ time(detail.attempt.finishedAt || detail.attempt.startedAt) }}</time>
            </span>
          </div>
          <dl class="scope-coverage" aria-label="Store coverage">
            <div v-for="scope in detail.attempt.scopes" :key="scope.scope">
              <dt>{{ scopeName(scope.scope) }}</dt>
              <dd>{{ coverage(scope) }}</dd>
              <dd v-if="reasonText(scope.reason)" class="muted">{{ reasonText(scope.reason) }}</dd>
              <dd v-if="scope.observedAt" class="muted"><time :datetime="scope.observedAt">{{ time(scope.observedAt) }}</time></dd>
            </div>
          </dl>
          <h3 class="lot-heading">Observed lots</h3>
          <ul v-if="detail.lots.length" aria-label="Observed lots" class="lots">
            <li v-for="lot in detail.lots" :key="lot.inventoryId">
              <div class="lot-main"><strong>Lot {{ lot.inventoryId }}</strong>
                <span>{{ lot.itemNumber }} · {{ lot.condition === 'N' ? 'New' : 'Used' }} {{ lot.itemType.toLowerCase() }}</span>
              </div>
              <div class="location-qty"><strong>Quantity {{ lot.quantity }}</strong><span>{{ scopeName(lot.scope) }}</span></div>
              <p class="description">{{ lot.description || 'No buyer-visible description recorded.' }}</p>
              <p class="lot-attributes">Observed listing price {{ lot.unitPrice ? 'USD ' + lot.unitPrice : 'unknown' }} · Color ID {{ lot.colorId }}<template v-if="lot.completeness"> · Completeness {{ lot.completeness }}</template></p>
              <a v-if="detail.attempt.status === 'complete' && !detailError"
                :href="'#observations/' + detail.attempt.id + '/lots/' + lot.inventoryId">{{ detail.attempt.id === first?.latestComplete?.id
                  ? 'Compare lot ' + lot.inventoryId + ' with local offers' : 'Review lot ' + lot.inventoryId + ' ownership' }}</a>
            </li>
          </ul>
          <p v-else class="empty">{{ detail.attempt.status === 'complete' ? 'Both scopes were read and contained no lots.' : 'No lots were recorded in this attempt.' }}</p>
        </template>
      </section>
      <section class="panel" :aria-label="historyTitle">
        <header class="panel-head"><h2 ref="historyHeading" tabindex="-1">{{ historyTitle }}</h2></header>
        <p v-if="olderError" class="warning" role="alert">{{ olderError }}</p>
        <ul v-if="history?.attempts.length" class="history">
          <li v-for="attempt in history.attempts" :key="attempt.id">
            <a :href="'#observations/' + attempt.id" :aria-current="attempt.id === target ? 'true' : undefined">
              <strong>{{ label(attempt.status) }}</strong>
              <time :datetime="attempt.startedAt">{{ time(attempt.startedAt) }}</time>
            </a>
          </li>
        </ul>
        <p v-else-if="!indexError && !olderError" class="empty" role="status">{{ history ? 'No attempts on this page.' : 'Loading history…' }}</p>
        <div v-if="cursor || history?.nextBefore" class="history-paging">
          <button v-if="cursor" @click="cursors.pop()">Newer attempts</button>
          <button v-if="history?.nextBefore" :disabled="!connected" @click="cursors.push(history.nextBefore)">Older attempts</button>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.observations { overflow-wrap: anywhere }
.related-inventory { display: flex; flex-wrap: wrap; gap: 8px 20px; margin: 0 0 14px }
.observation-layout { display: grid; grid-template-columns: minmax(0, 2fr) minmax(220px, 1fr); align-items: start; gap: 16px }
.latest-attempt { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 9px }
.observations a { color: #295844; text-underline-offset: 2px }
.sweep-overview, .history-paging { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 14px; padding: 12px 17px; border-top: 1px solid var(--line) }
.sweep-overview span, .muted, .lot-attributes { color: var(--muted); font-size: 13px }
.scope-coverage { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin: 0 17px 16px }
.scope-coverage div { padding: 10px 12px; border-left: 3px solid var(--line); background: var(--soft) }
.scope-coverage dt { font-weight: 650 }
.scope-coverage dd { margin: 3px 0 0; font-size: 13px }
.lot-heading { border-top: 1px solid var(--line); margin: 0; padding: 12px 17px 8px; font-size: 15px }
.lots, .history { list-style: none; padding: 0 }
.lots li { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 6px 16px; padding: 12px 17px; border-top: 1px solid var(--line) }
.lot-main, .location-qty { display: grid; align-content: start; font-size: 14px }
.location-qty { text-align: right }
.description, .lot-attributes { grid-column: 1 / -1 }
.description { white-space: pre-wrap }
.history a { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 2px 12px; padding: 12px 17px; border-top: 1px solid var(--line) }
.history a[aria-current] { background: var(--soft); box-shadow: inset 3px 0 #45634e }
.history time { color: var(--muted); font-size: 13px }
@media (max-width: 980px) { .observation-layout { grid-template-columns: minmax(0, 1fr) } }
@media (max-width: 500px) { .scope-coverage { grid-template-columns: 1fr } }
</style>
