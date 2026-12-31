<script setup lang="ts">
import OpeningProjectBins from './OpeningProjectBins.vue'
import { buildInBin, reservedInBin, inTransit } from './openingBins'
import { computed, nextTick, onMounted, ref, shallowRef, watch } from 'vue'
import { api, ApiFailure, ContractFailure, explain } from './api'
import type { OpeningCountCommand, OpeningCountEvent, OpeningCountPage, TransferControls } from './api'
import { sameLabel, validLabel } from './binLabels'
import { displayFinancialAmount } from './financialAmounts'
import { time } from './presentation'

const props = defineProps<{ positionId: string; commandId?: string; controls: TransferControls;
  asOf: string; connected: boolean; registerCurrent: boolean }>()
const emit = defineEmits<{ close: []; refresh: []; failure: [reason: unknown] }>()
const dialog = ref<HTMLDialogElement>()
const heading = ref<HTMLElement>()
const historyTitle = ref<HTMLElement>()
const binInput = ref<HTMLInputElement>()
const page = shallowRef<OpeningCountPage>()
const position = computed(() => page.value?.position)
const requested = shallowRef<number[]>([])
const confirmed = shallowRef<number[]>([])
const retry = ref(0)
const loading = ref(false)
const sending = ref(false)
const error = ref('')
const issue = ref('')
const saved = ref('')
const savedRevision = ref(0)
const closing = ref(false)
const code = ref('')
const quantity = ref('')
const reason = ref('')
const difference = computed(() => {
  if (!position.value || closing.value || !/^\d+$/.test(quantity.value) || Number(quantity.value) > 2147483647) return
  return Number(quantity.value) - position.value.binQuantity
})
const writable = computed(() => !!page.value && page.value.revision >= savedRevision.value && !props.commandId && !confirmed.value.length &&
  props.registerCurrent && props.controls.enabled && props.connected && !error.value && !loading.value)
const witness = computed(() => {
  const snapshot = page.value
  const event = snapshot?.events[0]
  if (snapshot?.openShortageId && event?.action === 'observe' && event.revision === snapshot.revision &&
      event.openShortageId === snapshot.openShortageId && event.id !== snapshot.openShortageId &&
      event.countedQuantity === snapshot.position.binQuantity && event.ledgerQuantity === event.countedQuantity &&
      event.locationRevision === snapshot.locationRevision && event.movementVersion === snapshot.movementVersion) return event
})
function outcome(event: OpeningCountEvent) {
  if (event.action === 'close') return 'Shortage closed'
  if (event.countedQuantity === event.ledgerQuantity) return 'Exact count'
  return event.countedQuantity! < event.ledgerQuantity ? 'Shortage' : 'Surplus'
}
function reset(close = false) {
  closing.value = close
  code.value = quantity.value = reason.value = issue.value = saved.value = ''
}
function changeAction(close: boolean) {
  if (sending.value || (close && (!writable.value || !witness.value))) return
  reset(close)
  nextTick(() => binInput.value?.focus())
}
function dismiss() {
  if (sending.value) return
  dialog.value?.close()
  emit('close')
}
onMounted(() => {
  if (props.controls.pending && !props.commandId) return dismiss()
  dialog.value?.showModal()
  heading.value?.focus()
})
watch(writable, ready => {
  if (ready && !sending.value && document.activeElement === heading.value) binInput.value?.focus()
}, { flush: 'post' })

watch([() => props.asOf, () => props.connected, requested, retry], async ([, online, cursors], _, cleanup) => {
  let active = true
  cleanup(() => { active = false })
  loading.value = online
  if (!online) return
  try {
    const data = await api.openingCounts(props.controls.workspaceId, props.positionId,
      props.commandId ? { commandId: props.commandId } : { before: cursors.at(-1) })
    if (!active) return
    if (!data.complete) {
      error.value = 'Partial count read. A complete count is required.'
      return
    }
    if (data.revision < savedRevision.value) throw new ContractFailure()
    const old = page.value
    if (old) {
      if (data.position.runId !== old.position.runId || data.position.locationId !== old.position.locationId ||
          data.position.inventoryId !== old.position.inventoryId || data.position.itemNumber !== old.position.itemNumber ||
          data.position.colorId !== old.position.colorId || data.position.condition !== old.position.condition ||
          (data.revision === old.revision && data.openShortageId !== old.openShortageId) ||
          (data.locationRevision === old.locationRevision && data.position.binCode !== old.position.binCode) ||
          (data.movementVersion === old.movementVersion && data.position.binQuantity !== old.position.binQuantity) ||
          data.revision < old.revision ||
          data.movementVersion < old.movementVersion || data.locationRevision < old.locationRevision)
        throw new ContractFailure()
      if (data.revision !== old.revision || data.movementVersion !== old.movementVersion ||
          data.locationRevision !== old.locationRevision || data.position.binQuantity !== old.position.binQuantity) {
        // A bin label lookup can still be in flight. Do not carry its draft
        // or closure witness across a change in the underlying position.
        if (closing.value || code.value || reason.value || quantity.value) {
          reset()
          issue.value = 'The position changed. Verify the current bin and count again.'
        }
      }
    }
    const moved = cursors.length !== confirmed.value.length
    confirmed.value = cursors
    page.value = data
    error.value = ''
    if (moved) nextTick(() => historyTitle.value?.focus())
  } catch (failure) {
    if (!active) return
    error.value = explain(failure)
    emit('failure', failure)
  } finally {
    if (active) loading.value = false
  }
}, { immediate: true })

async function submit() {
  const snapshot = page.value, proof = witness.value
  if (!writable.value || !snapshot || sending.value || (closing.value && !proof)) return
  const row = snapshot.position, label = code.value.trim()
  const counted = closing.value ? null : Number(quantity.value)
  issue.value = saved.value = ''
  if (!validLabel(label)) {
    issue.value = 'Confirm the physical bin code or a registered label.'
    binInput.value?.focus()
    return
  }
  if (counted !== null && (!/^\d+$/.test(quantity.value) || counted > 2147483647)) {
    issue.value = 'Enter the whole number of pieces you counted, including zero.'
    return
  }
  if (!reason.value.trim()) {
    issue.value = 'Enter a reason for this record.'
    return
  }
  const body: OpeningCountCommand = {
    commandId: crypto.randomUUID(), runId: row.runId, positionId: row.positionId, locationId: row.locationId,
    expectedRevision: snapshot.revision, expectedMovementVersion: snapshot.movementVersion,
    expectedLocationRevision: snapshot.locationRevision, expectedQuantity: row.binQuantity,
    action: closing.value ? 'close' : 'observe', confirmedLocationCode: label, countedQuantity: counted,
    reason: reason.value.trim(), shortageId: closing.value ? snapshot.openShortageId : null,
    witnessId: closing.value ? proof!.id : null
  }
  sending.value = true
  try {
    if (!sameLabel(label, row.binCode)) {
      const match = await api.lookupLabel(label)
      if (!match.complete || match.bin.location.id !== row.locationId || match.bin.location.revision !== snapshot.locationRevision) {
        issue.value = 'This label does not confirm the current bin.'
        return
      }
    }
    if (!dialog.value?.open || !writable.value || snapshot !== page.value) {
      if (!issue.value) issue.value = 'The count was refreshed. Review the position and try again.'
      return
    }
    const receipt = await props.controls.dispatch({ kind: 'opening-count', body, workspaceId: props.controls.workspaceId })
    await nextTick()
    if (!dialog.value?.isConnected) return
    if (!receipt) {
      if (props.controls.pending) {
        dialog.value.close()
        emit('close')
        return
      }
      reset()
      issue.value = props.controls.feedback || 'The count could not be confirmed. Refresh before trying again.'
      retry.value++
      return
    }
    reset()
    savedRevision.value = receipt.revision
    saved.value = (body.action === 'close' ? 'Shortage closed' : 'Observation recorded') + ' · Revision ' + receipt.revision
    if (!loading.value && (page.value?.revision ?? 0) < receipt.revision) retry.value++
    heading.value?.focus()
  } catch (failure) {
    issue.value = failure instanceof ApiFailure && failure.detail?.code === 'unknown_location_label'
      ? 'This label does not confirm the current bin.' : explain(failure)
    emit('failure', failure)
  } finally {
    sending.value = false
  }
}
</script>

<template>
  <dialog ref="dialog" aria-labelledby="opening-count-title" @cancel.prevent="dismiss">
    <header class="panel-head">
      <h2 id="opening-count-title" ref="heading" tabindex="-1">{{ commandId ? 'Opening count receipt' : 'Count opening stock' }}</h2>
      <button type="button" class="close" aria-label="Close opening count" :disabled="sending" @click="dismiss">×</button>
    </header>
    <div class="body">
      <p v-if="error || !connected" class="warning" role="status">
        {{ !connected ? 'The workspace is disconnected.' : error }} {{ page ? 'Showing the last count read.' : '' }}
        <button v-if="connected" type="button" :disabled="loading" @click="retry++">Retry count read</button>
      </p>
      <p v-else-if="loading" role="status">Reading opening count…</p>
      <template v-if="page && position">
        <div class="identity">
          <strong>{{ position.itemNumber }} · {{ position.condition === 'N' ? 'New' : 'Used' }} · Color {{ position.colorId }}</strong>
          <span class="tag">Bin {{ position.binCode }}</span>
        </div>
        <p>Listing {{ position.inventoryId }} · <strong>{{ position.binQuantity }} in bin</strong></p>
        <small>Position {{ position.positionId }}</small>
        <small>{{ buildInBin(position) }} on build hold · {{ reservedInBin(position) }} reserved in bin · {{ position.unclaimedQuantity }} unclaimed</small>
        <small>{{ inTransit(position) }} in totes or parcels · {{ position.shippedQuantity }} shipped · {{ displayFinancialAmount(position.unitCost, position.currency) }} per unit</small>
        <small v-if="position.consumedQuantity">{{ position.consumedQuantity }} used in personal builds</small>
        <OpeningProjectBins :row="position" />
        <small>Count read {{ time(page.asOf) }} · Revision {{ page.revision }}</small>
        <p v-if="saved" class="success" role="status">{{ saved }}</p>
        <p v-if="page.openShortageId" class="warning">
          <strong>Count shortage</strong> · New picks from this position are paused. Pieces already in totes or parcels can continue.
          <template v-if="!witness && !commandId && !confirmed.length"> Record a fresh exact count before reviewing closure.</template>
        </p>
        <template v-if="!commandId && !confirmed.length">
          <p class="scope">Count only pieces you can identify for this listing and position in this bin. Leave mixed stock unassigned if you cannot tell it apart. Counts and closures keep quantities, costs and holds unchanged.</p>
          <p v-if="!registerCurrent && connected && !loading" role="status">
            A current inventory read is required. <button type="button" @click="emit('refresh')">Refresh inventory</button>
          </p>
          <p v-if="closing && witness" class="review">Close the shortage using the exact count of {{ witness.countedQuantity }} at revision {{ witness.revision }}. This clears the count block on new picks.</p>
          <form class="form-body" autocomplete="off" @submit.prevent="submit" @input="issue = ''; saved = ''">
            <fieldset class="fields" :disabled="sending || !connected || !!error || !!controls.pending">
              <label>Confirm bin code<input ref="binInput" v-model="code" required maxlength="48" spellcheck="false"></label>
              <label v-if="!closing">Witnessed quantity<input v-model="quantity" required inputmode="numeric" pattern="[0-9]+" maxlength="10"></label>
              <label class="span">{{ closing ? 'Reason for closure' : 'Reason for count' }}<input v-model="reason" required maxlength="200"></label>
            </fieldset>
            <p v-if="difference !== undefined" role="status">
              <template v-if="difference < 0">Shortage of {{ -difference }}. Saving pauses new picks from this position.</template>
              <template v-else-if="difference > 0">Surplus of {{ difference }}. The extra pieces remain unassigned.</template>
              <template v-else>Exact count.<template v-if="page.openShortageId"> Review closure separately after saving.</template></template>
            </p>
            <p v-if="issue" class="warning" role="alert">{{ issue }}</p>
            <div class="actions">
              <button v-if="closing" type="button" :disabled="sending" @click="changeAction(false)">Cancel closure</button>
              <button v-else-if="witness" type="button" :disabled="!writable || sending" @click="changeAction(true)">Review closure</button>
              <button type="submit" class="primary" :disabled="!writable || sending || (closing && !witness)">{{ closing ? 'Close shortage' : 'Record observation' }}</button>
            </div>
          </form>
        </template>
        <h3 ref="historyTitle" tabindex="-1">{{ commandId ? 'Saved event' : 'Count history' }}</h3>
        <p v-if="!page.events.length">No opening counts recorded.</p>
        <ol v-else class="receipt-lines" aria-label="Opening count history">
          <li v-for="event in page.events" :key="event.id">
            <div class="identity">
              <strong>{{ outcome(event) }} · Revision {{ event.revision }}</strong>
              <time :datetime="event.observedAt">{{ time(event.observedAt) }}</time>
            </div>
            <p>Bin {{ event.locationCode }} · <template v-if="event.countedQuantity !== null">{{ event.countedQuantity }} counted · </template>{{ event.ledgerQuantity }} recorded</p>
            <p>{{ event.reason }}</p>
            <details :open="!!commandId"><summary>Record details</summary>
              <small>Event {{ event.id }}</small>
              <small>Command {{ event.commandId }}</small>
              <small>Correlation ID {{ event.correlationId }}</small>
              <small v-if="event.shortageId">Shortage {{ event.shortageId }}</small>
              <small v-if="event.witnessId">Exact count {{ event.witnessId }}</small>
            </details>
          </li>
        </ol>
        <nav v-if="page.nextBefore || confirmed.length" aria-label="Opening count pages">
          <button type="button" :disabled="loading || !connected || !confirmed.length" @click="requested = confirmed.slice(0,-1)">Newer counts</button>
          <button type="button" :disabled="loading || !connected || !page.nextBefore" @click="page.nextBefore && (requested = [...confirmed, page.nextBefore])">Older counts</button>
        </nav>
      </template>
    </div>
  </dialog>
</template>

<style scoped>
.body { padding: 0 16px 16px; font-size: 14px; overflow-wrap: anywhere }
.identity, nav { display: flex; align-items: baseline; justify-content: space-between; gap: 6px; flex-wrap: wrap }
small, time { display: block; color: var(--muted); font-size: 12px }
p, small { margin: 5px 0 }
.scope, .review { margin-top: 12px; font-size: 13px }
.review { font-weight: 600 }
.warning, .success { margin: 10px 0 }
.form-body { gap: 10px; padding: 12px 0; margin-top: 12px }
h3 { margin: 8px 0; font-size: 15px }
.receipt-lines > li { padding: 10px 0 }
summary { cursor: pointer; color: #355340 }
nav { border-top: 1px solid var(--line); padding-top: 10px }
@media (max-width: 480px) {
  .fields { grid-template-columns: minmax(0,1fr) }
}
</style>
