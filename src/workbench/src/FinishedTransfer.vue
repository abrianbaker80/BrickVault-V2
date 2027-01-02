<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { explain, readFinishedInspections, readFinishedTransfers, type FinishedDispositionCommand,
  type FinishedDispositionStatus, type StockPage, type TransferControls } from './api'
import { sameLabel } from './binLabels'
import { time } from './presentation'
import { contentLabel } from './setContents'
import { useBinRegistry } from './useBinRegistry'
import FinishedInspectionForm from './FinishedInspectionForm.vue'
import FinishedInspectionHistory from './FinishedInspectionHistory.vue'
import FinishedDispositionForm from './FinishedDispositionForm.vue'
import FinishedTransferForm from './FinishedTransferForm.vue'

type FinishedPosition = NonNullable<StockPage['finished']>['rows'][number]
type HistoryPage = Awaited<ReturnType<typeof readFinishedTransfers>>
type InspectionPage = Awaited<ReturnType<typeof readFinishedInspections>>
type DispositionAction = FinishedDispositionCommand['action']
const dispositionLabels = { loss: 'Post finished item loss', recover: 'Recover finished item', release: 'Release finished item from quarantine' }
const dispositionNotices = { loss: 'Finished item loss posted', recover: 'Finished item recovery recorded', release: 'Finished item released from quarantine' }
type Review = {
  action: 'transfer' | 'inspect' | DispositionAction; row: FinishedPosition; revision: number
  inspectionVersion: number; reviewRequired: boolean; referenceId?: string
}
const props = defineProps<{
  row: FinishedPosition; controls: TransferControls; connected: boolean; current: boolean; checking: boolean; allowDraftLoss: boolean
}>()
const emit = defineEmits<{ failure: [reason: unknown]; refresh: []; recovery: []; editing: [active: boolean] }>()
const bins = useBinRegistry()
const history = shallowRef<HistoryPage>()
const starts = ref<(number | undefined)[]>([undefined])
const before = computed(() => starts.value[starts.value.length - 1])
const loading = ref(false), error = ref('')
const inspections = shallowRef<InspectionPage>()
const latestInspection = shallowRef<InspectionPage['rows'][number]>()
const inspectionStarts = ref<(number | undefined)[]>([undefined])
const beforeInspection = computed(() => inspectionStarts.value[inspectionStarts.value.length - 1])
const inspectionLoading = ref(false), inspectionError = ref('')
const opener = ref<HTMLButtonElement>(), heading = ref<HTMLElement>()
const inspectionOpener = ref<HTMLButtonElement>()
const dispositionOpener = ref<HTMLButtonElement>()
const review = shallowRef<Review>()
const saved = shallowRef<{ code: string; revision: number; correlationId: string }>()
const inspectionSaved = shallowRef<{ version: number; correlationId: string }>()
const dispositionSaved = shallowRef<{ action: DispositionAction; correlationId: string }>()
const pendingAction = ref<Review['action']>()
const locationMatches = computed(() => history.value?.locationId === props.row.locationId)
function sameDisposition(a?: FinishedDispositionStatus, b?: FinishedDispositionStatus) {
  return a?.state === b?.state && a?.commandId === b?.commandId && a?.lossId === b?.lossId && a?.revision === b?.revision
}
const matchingInspection = computed(() => !!history.value && !!inspections.value && locationMatches.value &&
  inspections.value.locationId === props.row.locationId && inspections.value.revision === history.value.revision &&
  (history.value.inspectionVersion ?? 0) === inspections.value.inspectionVersion &&
  (props.row.inspection?.version ?? 0) === inspections.value.inspectionVersion &&
  (props.row.inspection?.current ? props.row.inspection.reviewRequired : false) === inspections.value.reviewRequired &&
  sameDisposition(props.row.disposition, history.value.disposition) && sameDisposition(props.row.disposition, inspections.value.disposition))
const source = computed(() => bins.rows.value.get(props.row.locationId)?.location)
const sourceMatches = computed(() => !!source.value && sameLabel(source.value.code, props.row.binCode))
const destinations = computed(() => bins.destinations.value.filter(bin => bin.id !== props.row.locationId))
const ready = computed(() => props.current && !loading.value && !inspectionLoading.value && locationMatches.value &&
  matchingInspection.value && bins.confirmed.value && sourceMatches.value)
const canAct = computed(() => ready.value && props.controls.enabled && !props.controls.pending && !review.value)
const state = computed(() => props.row.disposition?.state ?? 'available')
const canInspect = computed(() => canAct.value && !props.row.buyer?.toteCode && state.value !== 'lost')
const canTransfer = computed(() => canAct.value && !props.row.buyer && state.value === 'available' && !inspections.value?.reviewRequired && destinations.value.length > 0)
const missingReference = computed(() => {
  const row = latestInspection.value
  if (row && props.row.inspection?.current && row.version === inspections.value?.inspectionVersion &&
      row.stockRevision === inspections.value.revision && row.locationId === props.row.locationId &&
      row.assessment === 'missing' && row.countedQuantity === 0 && inspections.value.reviewRequired)
    return row.commandId
})
const dispositionAction = computed<DispositionAction | undefined>(() => {
  if (props.row.buyer || props.row.returnOrderId) return
  if (state.value === 'lost') return 'recover'
  if (missingReference.value && props.allowDraftLoss) return 'loss'
  if (state.value === 'quarantined') return 'release'
})
const dispositionReference = computed(() => dispositionAction.value === 'loss' ? missingReference.value : props.row.disposition?.commandId)
const canDispose = computed(() => canAct.value && !!dispositionReference.value &&
  (dispositionAction.value === 'loss' || (dispositionAction.value === 'recover' && bins.destinations.value.length > 0) ||
    (dispositionAction.value === 'release' && !inspections.value?.reviewRequired)))
const reviewedPositionCurrent = computed(() => ready.value && !!review.value &&
  !props.row.buyer?.toteCode && (review.value.action === 'inspect' || !props.row.buyer) &&
  history.value?.revision === review.value.revision && inspections.value?.inspectionVersion === review.value.inspectionVersion &&
  inspections.value?.reviewRequired === review.value.reviewRequired &&
  props.row.locationId === review.value.row.locationId && props.row.binCode === review.value.row.binCode &&
  props.row.draft?.version === review.value.row.draft?.version &&
  sameDisposition(props.row.disposition, review.value.row.disposition) &&
  (!review.value.referenceId || review.value.referenceId === dispositionReference.value))
const checkingRecords = computed(() => props.checking || loading.value || inspectionLoading.value ||
  (!bins.confirmed.value && !bins.error.value))

watch(() => props.current, current => {
  if (!current) {
    starts.value = [undefined]
    inspectionStarts.value = [undefined]
    latestInspection.value = undefined
  }
})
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
watch([beforeInspection, () => props.current] as const, async ([cursor, current], _, onCleanup) => {
  let active = true
  onCleanup(() => { active = false })
  inspections.value = undefined
  inspectionError.value = ''
  inspectionLoading.value = current
  if (!current) return
  try {
    const page = await readFinishedInspections(props.controls.workspaceId, props.row.positionId, cursor)
    if (active) {
      inspections.value = page
      if (cursor === undefined) latestInspection.value = page.rows[0]
    }
  } catch (reason) {
    if (active) { inspectionError.value = explain(reason); emit('failure', reason) }
  } finally { if (active) inspectionLoading.value = false }
}, { immediate: true })

function open(action: Review['action']) {
  const allowed = action === 'transfer' ? canTransfer.value : action === 'inspect' ? canInspect.value :
    canDispose.value && action === dispositionAction.value
  if (!allowed || !history.value || !inspections.value) return
  emit('editing', true)
  review.value = { action, row: props.row, revision: history.value.revision,
    inspectionVersion: inspections.value.inspectionVersion, reviewRequired: inspections.value.reviewRequired,
    referenceId: action === 'inspect' || action === 'transfer' ? undefined : dispositionReference.value }
}
async function close() {
  const button = review.value?.action === 'inspect' ? inspectionOpener : review.value?.action === 'transfer' ? opener : dispositionOpener
  review.value = undefined
  emit('editing', false)
  await nextTick()
  if (button.value && !button.value.disabled) button.value.focus()
  else heading.value?.focus()
}
function finished(result: NonNullable<typeof saved.value>) {
  saved.value = result
  inspectionSaved.value = undefined
  dispositionSaved.value = undefined
  pendingAction.value = undefined
  // Dispatch refreshes the workspace. The inspector follows that snapshot independently of the stock filter.
  void close()
}
function inspected(result: NonNullable<typeof inspectionSaved.value>) {
  inspectionSaved.value = result
  saved.value = undefined
  dispositionSaved.value = undefined
  pendingAction.value = undefined
  void close()
}
function disposed(correlationId: string) {
  const action = review.value?.action
  if (action === 'loss' || action === 'recover' || action === 'release') dispositionSaved.value = { action, correlationId }
  saved.value = undefined
  inspectionSaved.value = undefined
  pendingAction.value = undefined
  void close()
}
function pending() {
  saved.value = undefined
  inspectionSaved.value = undefined
  dispositionSaved.value = undefined
  pendingAction.value = review.value?.action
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
function pageInspections(direction: 'newer' | 'older') {
  if (direction === 'newer' && inspectionStarts.value.length > 1) {
    inspectionStarts.value = inspectionStarts.value.slice(0, -1)
  } else if (direction === 'older' && inspections.value?.nextBefore !== undefined) {
    inspectionStarts.value.push(inspections.value.nextBefore)
  }
}
function movementLabel(event: NonNullable<HistoryPage['rows'][number]['disposition']>) {
  if (event.action === 'loss') return 'Finished item loss posted'
  if (event.action === 'release') return 'Released from quarantine'
  return event.state === 'quarantined' ? 'Recovered into quarantine' : 'Recovered to available stock'
}
</script>

<template>
  <p v-if="saved" class="transfer-notice" role="status">
    Finished item transferred to {{ saved.code }} · Position revision {{ saved.revision }}.
    <small>Receipt reference {{ saved.correlationId }}</small>
  </p>
  <p v-if="inspectionSaved" class="transfer-notice" role="status">
    Finished item inspection recorded · Inspection version {{ inspectionSaved.version }}.
    <small>Receipt reference {{ inspectionSaved.correlationId }}</small>
  </p>
  <p v-if="dispositionSaved" class="transfer-notice" role="status">
    {{ dispositionNotices[dispositionSaved.action] }}.
    <small>Receipt reference {{ dispositionSaved.correlationId }}</small>
  </p>
  <div class="transfer-actions">
    <button ref="opener" type="button" :disabled="!canTransfer" @click="open('transfer')">Transfer finished item</button>
    <button ref="inspectionOpener" type="button" :disabled="!canInspect" @click="open('inspect')">Count and inspect finished item</button>
    <button v-if="dispositionAction" ref="dispositionOpener" type="button" :disabled="!canDispose" @click="open(dispositionAction)">
      {{ dispositionLabels[dispositionAction] }}
    </button>
    <span v-if="history && locationMatches" class="count">Position revision {{ history.revision }}</span>
  </div>
  <p v-if="pendingAction && controls.pending" class="warning" role="status">
    This {{ pendingAction === 'transfer' ? 'transfer' : pendingAction === 'inspect' ? 'inspection' : 'stock action' }} is pending confirmation. Use Pending confirmations to retry the original command.
  </p>
  <p v-else-if="controls.pending" role="status">Resolve Pending confirmations before moving this item.</p>
  <p v-else-if="!connected" role="status">Connect to move or inspect this finished item.</p>
  <p v-else-if="bins.error.value" class="warning" role="status">
    {{ bins.error.value }} <button type="button" @click="bins.attempt.value++">Retry bin registry</button>
  </p>
  <p v-else-if="current && !bins.confirmed.value" role="status">Verifying registered bins…</p>
  <p v-else-if="current && bins.confirmed.value && !sourceMatches" class="warning" role="status">
    Refresh the position and verify its current bin label before moving it.
  </p>
  <p v-else-if="inspections && history && !matchingInspection" class="warning" role="status">
    The position and inspection records changed. Refresh to verify the current bin and revision.
    <button type="button" :disabled="!current" @click="emit('refresh')">Refresh position and histories</button>
  </p>
  <p v-else-if="row.buyer?.toteCode" role="status">For an inspected return, open <a :href="'#fulfillment/' + row.buyer.orderId + '/custody'">order custody</a>.</p>
  <p v-else-if="ready && row.buyer" role="status">Keep the reserved unit in this bin. You can still record a physical inspection.</p>
  <p v-else-if="ready && state === 'available' && !inspections?.reviewRequired && !destinations.length" role="status">No other active bin is available.</p>
  <div v-if="controls.pending">
    <button type="button" @click="emit('recovery')">Close inspector to review pending confirmations</button>
  </div>

  <section class="transfer-history" aria-label="Finished item transfer history">
    <div class="history-actions">
      <h3 ref="heading" tabindex="-1">Transfer and stock action history</h3>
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
          <strong v-if="entry.disposition">{{ movementLabel(entry.disposition) }}</strong>
          <strong v-else>{{ entry.sourceLocationCode }} → {{ entry.destinationLocationCode }}</strong>
          <span v-if="entry.disposition">
            {{ entry.sourceLocationCode }}<template v-if="entry.sourceLocationId !== entry.destinationLocationId"> → {{ entry.destinationLocationCode }}</template>
            · {{ entry.disposition.assessment === 'match'
              ? entry.disposition.state === 'quarantined' ? 'Box or instructions differ' : 'Inspection passed'
              : entry.disposition.assessment }}
          </span>
          <span>Revision {{ entry.revision }} · <time :datetime="entry.recordedAt">{{ time(entry.recordedAt) }}</time></span>
          <span v-if="entry.inspectionVersion">Latest inspection on record at {{ entry.disposition ? 'stock action' : 'transfer' }} · Version {{ entry.inspectionVersion }}</span>
          <span v-if="entry.disposition?.observedContents">Observed contents · {{ contentLabel(entry.disposition.observedContents) }}</span>
          <p>{{ entry.reason }}</p>
          <details><summary>{{ entry.disposition ? 'Stock action receipt' : 'Transfer receipt' }}</summary>
            <span>Command ID {{ entry.commandId }}</span>
            <span>Receipt reference {{ entry.correlationId }}</span>
            <template v-if="entry.disposition">
              <span>Loss ID {{ entry.disposition.lossId }}</span>
              <span v-if="entry.disposition.reducedOfferId">Reduced draft {{ entry.disposition.reducedOfferId }} · Version {{ entry.disposition.reducedDraftVersion }}</span>
              <span>Supporting record {{ entry.disposition.referenceId }}</span>
            </template>
          </details>
        </li>
      </ul>
      <div v-if="starts.length > 1 || history.nextBefore !== undefined" class="history-actions">
        <button type="button" :disabled="starts.length === 1" @click="pageBack">Newer transfers</button>
        <button type="button" :disabled="history.nextBefore === undefined" @click="pageForward">Older transfers</button>
      </div>
    </template>
  </section>
  <FinishedInspectionHistory :page="inspections" :recorded-contents="row.setContents"
    :page-number="inspectionStarts.length" :verified="matchingInspection"
    :loading="checking || inspectionLoading" :error="inspectionError" :connected="connected" :current="current"
    @refresh="emit('refresh')" @page="pageInspections" />
  <FinishedTransferForm v-if="review?.action === 'transfer'" :position="review.row" :revision="review.revision"
    :inspection-version="review.inspectionVersion" :controls="controls" :connected="connected"
    :current="reviewedPositionCurrent && !review.reviewRequired" :checking="checkingRecords"
    @close="close" @saved="finished" @pending="pending" />
  <FinishedInspectionForm v-else-if="review?.action === 'inspect'" :position="review.row" :revision="review.revision"
    :inspection-version="review.inspectionVersion" :review-required="review.reviewRequired" :controls="controls"
    :connected="connected" :current="reviewedPositionCurrent" :checking="checkingRecords"
    @close="close" @saved="inspected" @pending="pending" />
  <FinishedDispositionForm v-else-if="review?.referenceId"
    :action="review.action" :position="review.row" :revision="review.revision" :inspection-version="review.inspectionVersion"
    :reference-id="review.referenceId" :controls="controls" :connected="connected" :current="reviewedPositionCurrent"
    :checking="checkingRecords" @close="close" @saved="disposed" @pending="pending" />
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
