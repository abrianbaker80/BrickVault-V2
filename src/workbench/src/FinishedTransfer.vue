<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { explain, readFinishedTransfers, type StockPage, type TransferControls } from './api'
import { sameLabel } from './binLabels'
import { time } from './presentation'
import { useBinRegistry } from './useBinRegistry'
import FinishedTransferForm from './FinishedTransferForm.vue'

type FinishedPosition = NonNullable<StockPage['finished']>['rows'][number]
type HistoryPage = Awaited<ReturnType<typeof readFinishedTransfers>>
const props = defineProps<{
  row: FinishedPosition; controls: TransferControls; connected: boolean; current: boolean; checking: boolean
}>()
const emit = defineEmits<{ failure: [reason: unknown]; refresh: []; recovery: []; editing: [active: boolean] }>()
const bins = useBinRegistry()
const history = shallowRef<HistoryPage>()
const starts = ref<(number | undefined)[]>([undefined])
const before = computed(() => starts.value[starts.value.length - 1])
const loading = ref(false), error = ref('')
const opener = ref<HTMLButtonElement>(), heading = ref<HTMLElement>()
const review = shallowRef<{ row: FinishedPosition; revision: number }>()
const saved = shallowRef<{ code: string; revision: number; correlationId: string }>()
const pendingTransfer = ref(false)
const locationMatches = computed(() => history.value?.locationId === props.row.locationId)
const source = computed(() => bins.rows.value.get(props.row.locationId)?.location)
const sourceMatches = computed(() => !!source.value && sameLabel(source.value.code, props.row.binCode))
const destinations = computed(() => bins.destinations.value.filter(bin => bin.id !== props.row.locationId))
const ready = computed(() => props.current && !loading.value && !!history.value && locationMatches.value &&
  bins.confirmed.value && sourceMatches.value)
const canOpen = computed(() => ready.value && props.controls.enabled && !props.controls.pending && destinations.value.length > 0)
const reviewedPositionCurrent = computed(() => ready.value && !!review.value &&
  history.value?.revision === review.value.revision && props.row.locationId === review.value.row.locationId &&
  props.row.binCode === review.value.row.binCode)

watch(() => props.current, current => { if (!current) starts.value = [undefined] })
watch([before, () => props.current] as const, async ([cursor, current], _, onCleanup) => {
  let active = true
  onCleanup(() => { active = false })
  history.value = undefined
  error.value = ''
  loading.value = current
  if (!current) return
  try {
    const page = await readFinishedTransfers(props.controls.workspaceId, props.row.positionId, cursor)
    if (active) history.value = page
  } catch (reason) {
    if (active) { error.value = explain(reason); emit('failure', reason) }
  } finally {
    if (active) loading.value = false
  }
}, { immediate: true })

function open() {
  if (!canOpen.value || !history.value) return
  emit('editing', true)
  review.value = { row: props.row, revision: history.value.revision }
}
async function close() {
  review.value = undefined
  emit('editing', false)
  await nextTick()
  if (opener.value && !opener.value.disabled) opener.value.focus()
  else heading.value?.focus()
}
function finished(result: NonNullable<typeof saved.value>) {
  saved.value = result
  pendingTransfer.value = false
  // Dispatch refreshes the workspace. The inspector follows that snapshot independently of the stock filter.
  void close()
}
function pending() {
  saved.value = undefined
  pendingTransfer.value = true
  void close()
}
function pageBack() {
  heading.value?.focus()
  starts.value = starts.value.slice(0, -1)
}
function pageForward() {
  const next = history.value?.nextBefore
  if (next === undefined) return
  heading.value?.focus()
  starts.value.push(next)
}
</script>

<template>
  <p v-if="saved" class="transfer-notice" role="status">
    Finished item transferred to {{ saved.code }} · Position revision {{ saved.revision }}.
    <small>Receipt reference {{ saved.correlationId }}</small>
  </p>
  <div class="transfer-actions">
    <button ref="opener" type="button" :disabled="!canOpen" @click="open">Transfer finished item</button>
    <span v-if="history && locationMatches" class="count">Position revision {{ history.revision }}</span>
  </div>
  <p v-if="pendingTransfer && controls.pending" class="warning" role="status">
    This transfer is pending confirmation. Use Pending confirmations to retry the original transfer.
  </p>
  <p v-else-if="controls.pending" role="status">Resolve Pending confirmations before moving this item.</p>
  <p v-else-if="!connected" role="status">Connect to move this finished item.</p>
  <p v-else-if="bins.error.value" class="warning" role="status">
    {{ bins.error.value }} <button type="button" @click="bins.attempt.value++">Retry bin registry</button>
  </p>
  <p v-else-if="current && !bins.confirmed.value" role="status">Verifying registered bins…</p>
  <p v-else-if="current && bins.confirmed.value && !sourceMatches" class="warning" role="status">
    Refresh the position and verify its current bin label before moving it.
  </p>
  <p v-else-if="ready && !destinations.length" role="status">No other active bin is available.</p>
  <div v-if="controls.pending">
    <button type="button" @click="emit('recovery')">Close inspector to review pending confirmations</button>
  </div>

  <section class="transfer-history" aria-label="Finished item transfer history">
    <div class="history-actions">
      <h3 ref="heading" tabindex="-1">Transfer history</h3>
      <button type="button" :disabled="!connected || !current || loading" @click="emit('refresh')">Refresh transfer history</button>
    </div>
    <p v-if="error" role="status" class="warning">{{ error }}</p>
    <p v-else-if="!connected" role="status">Connect to read transfer history.</p>
    <p v-else-if="checking || loading" role="status">Reading transfer history…</p>
    <p v-else-if="!current" role="status">Verify the position to read its transfer history.</p>
    <template v-else-if="history">
      <p v-if="!locationMatches" role="alert" class="warning">
        The current bin changed. Refresh transfer history and review the new source bin before moving the item.
      </p>
      <p v-if="!history.rows.length">No transfers recorded.</p>
      <ul v-else role="list">
        <li v-for="entry in history.rows" :key="entry.commandId">
          <strong>{{ entry.sourceLocationCode }} → {{ entry.destinationLocationCode }}</strong>
          <span>Revision {{ entry.revision }} · <time :datetime="entry.recordedAt">{{ time(entry.recordedAt) }}</time></span>
          <p>{{ entry.reason }}</p>
          <details><summary>Transfer receipt</summary>
            <span>Command ID {{ entry.commandId }}</span>
            <span>Receipt reference {{ entry.correlationId }}</span>
          </details>
        </li>
      </ul>
      <div v-if="starts.length > 1 || history.nextBefore !== undefined" class="history-actions">
        <button type="button" :disabled="starts.length === 1" @click="pageBack">Newer transfers</button>
        <button type="button" :disabled="history.nextBefore === undefined" @click="pageForward">Older transfers</button>
      </div>
    </template>
  </section>
  <FinishedTransferForm v-if="review" :position="review.row" :revision="review.revision" :controls="controls"
    :connected="connected" :current="reviewedPositionCurrent" :checking="checking || loading || (!bins.confirmed.value && !bins.error.value)"
    @close="close" @saved="finished" @pending="pending" />
</template>

<style scoped>
p { margin: 0 }
.transfer-actions, .history-actions { display: flex; align-items: center; flex-wrap: wrap; gap: .5rem }
.transfer-actions { margin-top: .45rem }
.transfer-notice, .transfer-history { padding: .65rem; border: 1px solid var(--line); border-radius: 6px }
.transfer-notice { background: var(--soft) }
.transfer-notice small, details span { display: block }
.transfer-history { display: grid; gap: .6rem; margin-top: .45rem }
h3 { margin: 0; margin-right: auto; font-size: 1rem }
ul { display: grid; gap: .5rem; padding: 0; margin: 0; list-style: none }
li { display: grid; gap: .25rem; border-top: 1px solid var(--line); padding-top: .5rem }
li p { white-space: pre-wrap }
</style>
