<script setup lang="ts">
import {capacityPreview,exceedsCapacity} from './binCapacity'
import { useBinRegistry } from './useBinRegistry'
import { useDestinationLock } from './useDestinationLock'
import { useStoragePlacement } from './useStoragePlacement'
import StoragePlacementStatus from './StoragePlacementStatus.vue'
import { computed, onMounted, onScopeDispose, ref, shallowRef, watch } from 'vue'
import { explain, type Location, type TransferControls, type TransferPosition } from './api'
import { checkNextBins, startNextBinSearch, type NextBinResult } from './nextTransferBin'
import { storageFitLabel } from './storageRules'
import { itemLabel, recordedOfferPrice } from './receiving'
import { contentKey, positionContents } from './setContents'
import { buyerDescription } from './stockNotes'
import SavedStockNotes from './SavedStockNotes.vue'

const props = defineProps<{ source: Location; locations: Location[]; original: TransferPosition;
  current?: TransferPosition; reserved: number; buyerReserved: number; ready: boolean; confirmedBin: boolean; controls: TransferControls }>()
const emit = defineEmits<{ close: []; recover: []; failure: [reason: unknown] }>()
const dialog = ref<HTMLDialogElement>()
const destinationId = ref('')
const destination = computed(() => props.locations.find(l => l.id === destinationId.value))
const sourceCode = ref('')
const destinationCode = ref('')
const bins=useBinRegistry(()=>[sourceCode.value,destinationCode.value])
const count = ref<number | ''>('')
const targetRow=computed(()=>bins.rows.value.get(destinationId.value))
const tooFull=computed(()=>exceedsCapacity(targetRow.value,Number(count.value || 0)))
const reason = ref('')
const moveAll = ref(false)
const quantities = ref<Record<string, number | ''>>({})
const issue = ref('')
const sending = ref(false)
const attempted = ref(false)
const line = props.original.layer
const lock = useDestinationLock(() => props.controls.workspaceId, () => props.ready, reason => emit('failure', reason),
  () => destinationId.value, () => line.currentCatalog, () => props.current?.purchaseRevision, () => line.catalogRevision)
const placement = useStoragePlacement(() => props.controls.workspaceId, () => props.ready,
  () => destinationId.value, () => line.catalogId, () => line.catalogRevision, () => count.value || undefined,
  () => [props.current?.purchaseRevision, targetRow.value], reason => emit('failure', reason))
const sourceAtOpen = props.source.code
const restricted = computed(() => props.reserved + props.buyerReserved + (line.quarantinedQuantity ?? 0))
const movable = computed(() => line.quantity - restricted.value)
const movableUnbacked = computed(() => line.unbackedQuantity - restricted.value)
const receiptChanged = ref(false)
const stale = computed(() => receiptChanged.value || !props.current || props.current.purchaseRevision !== props.original.purchaseRevision ||
  props.source.code !== sourceAtOpen || props.current.layer.currentCatalog.revision !== line.currentCatalog.revision ||
  buyerDescription(props.current.layer.stockNotes) !== buyerDescription(line.stockNotes) ||
  contentKey(props.current.layer.setContents) !== contentKey(line.setContents))
const backing = computed(() => props.original.backing.map(offer => ({
  offerId: offer.offerId, quantity: Number(quantities.value[offer.offerId] || 0)
})).filter(row => row.quantity > 0))
const movedBacking = computed(() => moveAll.value ? line.backedQuantity : backing.value.reduce((total, row) => total + row.quantity, 0))
const editable = computed(() => movable.value > 0 && props.confirmedBin && props.controls.enabled && !stale.value && !sending.value)
const available = computed(() => editable.value && props.ready && lock.allowed.value && placement.allowed.value && !tooFull.value && bins.confirmed.value && (!destinationId.value || bins.isActive(destinationId.value)) && !bins.pending(sourceCode.value) && !bins.pending(destinationCode.value))
const activeDestinations = computed(() => bins.destinations.value.filter(bin => bin.id !== props.source.id))
const nextBin = shallowRef<NextBinResult>()
const lookingForBin = ref(false), nextError = ref('')
const nextQuantity = computed(() => {
  const units = count.value
  return units && Number.isSafeInteger(units) && units > 0 && units <= Math.min(movable.value, 1_000_000) ? units : 0
})
const canFindNext = computed(() => editable.value && props.ready && lock.ready.value && bins.confirmed.value && !!nextQuantity.value)
const nextAction = computed(() => {
  switch (nextBin.value?.kind) {
    case 'more-receipt': return 'Continue checking receipt positions'
    case 'incomplete-receipt': return 'Retry receipt position check'
    case 'more-fit': return 'Check more nearby bins'
    default: return 'Find next bin'
  }
})
let nextSearch = 0
let search: Awaited<ReturnType<typeof startNextBinSearch>> | undefined
watch([nextQuantity, destinationId, stale, () => props.source.revision, () => props.controls.workspaceId], () => {
  ++nextSearch
  search = nextBin.value = undefined
  lookingForBin.value = false
  nextError.value = ''
}, { flush: 'sync' })
onScopeDispose(() => ++nextSearch)

function possibleNext(bin: Location) {
  const row = bins.rows.value.get(bin.id)
  return row?.archived === false && row.location.revision === bin.revision &&
    lock.lockStatus(bin.id) !== 'conflict' && !exceedsCapacity(row, nextQuantity.value)
}

async function findNext() {
  if (!canFindNext.value || lookingForBin.value) return
  const request = ++nextSearch, workspace = props.controls.workspaceId, quantity = nextQuantity.value
  const current = () => request === nextSearch && workspace === props.controls.workspaceId
  if (nextBin.value?.kind === 'found' || nextBin.value?.kind === 'none') search = nextBin.value = undefined
  nextError.value = ''
  lookingForBin.value = true
  try {
    if (!search) {
      const start = await startNextBinSearch(workspace, props.source, activeDestinations.value)
      if (!current()) return
      search = start
    }
    const result = await checkNextBins(search, workspace, props.original, quantity, possibleNext, current)
    if (!current() || !result) return
    if (result.kind === 'receipt-changed') receiptChanged.value = true
    else nextBin.value = result
  } catch (reason) {
    if (current()) { nextError.value = explain(reason); emit('failure', reason) }
  } finally {
    if (current()) lookingForBin.value = false
  }
}

watch(() => destination.value?.code, () => { destinationCode.value = ''; issue.value = '' })
watch([sourceCode, destinationCode, count, reason, moveAll, movedBacking], () => { issue.value = ''; attempted.value = false })
onMounted(() => dialog.value?.showModal())

async function submit() {
  if (!available.value || !destination.value || !count.value) return
  issue.value = ''
  attempted.value = true
  if (!bins.matches(props.source,sourceCode.value) || !bins.matches(destination.value,destinationCode.value)) {
    issue.value = 'The entered codes must match both physical bin labels.'
    return
  }
  if (moveAll.value && count.value !== line.quantity) {
    issue.value = 'Recount the whole position. The count moved must equal ' + line.quantity + ' units.'
    return
  }
  const unbacked = count.value - movedBacking.value
  if (unbacked < 0 || unbacked > movableUnbacked.value) {
    issue.value = 'Choose backing so the moved count is covered by the selected offer units and available unbacked units.'
    return
  }
  if (!reason.value.trim()) { issue.value = 'Enter a reason for the transfer.'; return }
  sending.value = true
  try {
    const receipt = await props.controls.dispatch({ kind: 'transfer', workspaceId: props.controls.workspaceId, body: {
      commandId: crypto.randomUUID(), expectedRevision: props.original.purchaseRevision, purchaseId: line.purchaseId,
      sourcePlacementId: line.placementId, sourceLocationId: props.source.id, confirmedSourceLocationCode: sourceCode.value,
      destinationLocationId: destination.value.id, confirmedDestinationLocationCode: destinationCode.value,
      quantity: count.value, reason: reason.value.trim(),
      ...(moveAll.value ? { moveAllBacking: true, backing: [] } : { backing: backing.value })
    } })
    if (receipt) emit('close')
    else if (props.controls.pending) emit('recover')
  } finally { sending.value = false }
}
</script>
<template>
  <dialog ref="dialog" aria-labelledby="transfer-title" @cancel.prevent="!sending && emit('close')" @keydown.esc.stop>
    <header class="panel-head"><h2 id="transfer-title">Transfer stock</h2>
      <button class="close" aria-label="Close transfer" :disabled="sending" @click="emit('close')">×</button></header>
    <form class="form-body" @submit.prevent="submit">
      <div><strong>{{ line.purchaseReference }} · {{ line.deliveryReference }}</strong>
        <p class="field-hint">{{ itemLabel([line.currentCatalog], line.catalogId) }}</p>
        <p v-if="positionContents(line)">{{ positionContents(line) }}</p>
        <SavedStockNotes v-if="line.stockNotes" :notes="line.stockNotes" />
        <p>{{ line.quantity }} in {{ sourceAtOpen }} · {{ line.unbackedQuantity }} unbacked</p>
        <p v-if="restricted" class="field-hint">{{ reserved }} reserved for builds · <template v-if="buyerReserved">{{ buyerReserved }} reserved for buyers · </template><template v-if="line.quarantinedQuantity">{{ line.quarantinedQuantity }} quarantined · </template>{{ movable }} can move, including {{ movableUnbacked }} without offer backing.</p></div>
      <p v-if="line.catalogRevision !== line.currentCatalog.revision || !line.currentCatalog.integrationEligible" class="warning">
        The layer keeps its recorded catalog revision {{ line.catalogRevision }}. The current catalog revision is {{ line.currentCatalog.revision }}.
        The selected offer quantities stay backed when they move.
      </p>
      <p v-if="stale" class="warning" role="status">This layer or its source changed. Close this form and review the latest bin stock before starting another transfer.</p>
      <p v-else-if="!ready || !controls.enabled" role="status">{{ sending ? 'Recording transfer…' : 'Waiting for a complete, connected bin and register read.' }}</p>
      <fieldset class="fields" :disabled="!editable">
        <label class="span">Destination bin<select v-model="destinationId" required autofocus>
          <option disabled value="">Choose a different bin</option>
          <option v-for="bin in activeDestinations" :key="bin.id" :value="bin.id">{{ bin.code }} · {{ bin.name }}{{ lock.suffix(bin.id) }}</option>
        </select></label>
        <p v-if="lock.error.value" class="span warning" role="status">Could not check bin locks. {{ lock.error.value }}
          <button type="button" @click="lock.refresh()">Retry bin locks</button></p>
        <p v-if="lock.description.value" class="span" :class="lock.blocked.value ? 'warning' : 'field-hint'" role="status">{{ lock.description.value }}</p>
        <StoragePlacementStatus class="span" :placement="placement" />
        <p v-if="destinationId && bins.confirmed.value" :class="tooFull?'warning':'field-hint'" role="status">{{ capacityPreview(targetRow,Math.max(0,Number(count || 0))) }}</p>
        <p v-if="destinationId && bins.rows.value.get(destinationId)?.archived" class="warning">The selected destination is archived. Choose an active bin.</p>
        <label>Confirm source bin code<input v-model="sourceCode" required maxlength="48" autocomplete="off" spellcheck="false" /></label>
        <label>Confirm destination bin code<input v-model="destinationCode" required maxlength="48" autocomplete="off" spellcheck="false" /></label>
        <label>Count moved<input v-model="count" type="number" inputmode="numeric" min="1" :max="movable" required /></label>
        <div class="span next-bin">
          <button type="button" :disabled="!canFindNext || lookingForBin"
            aria-describedby="next-bin-help" @click="findNext">{{ nextAction }}</button>
          <p id="next-bin-help" class="field-hint">Enter the count moved to check the next bin in this cabinet or code sequence.</p>
          <div role="status">
            <p v-if="lookingForBin">Checking nearby bins…</p>
            <p v-else-if="nextError" class="warning">Could not check the next bin. {{ nextError }}</p>
            <p v-else-if="nextBin?.kind === 'found'">
              <strong>{{ nextBin.suggestion.bin.code }}</strong> · {{ nextBin.suggestion.bin.name }} ·
              {{ nextBin.suggestion.fit.verified ? storageFitLabel(nextBin.suggestion.fit) : 'Physical fit unverified' }}
            </p>
            <p v-else-if="nextBin?.kind === 'more-receipt'">More receipt positions need to be checked before suggesting an unallocated bin.</p>
            <p v-else-if="nextBin?.kind === 'incomplete-receipt'" class="warning">Receipt positions are incomplete. Retry to finish checking allocations.</p>
            <p v-else-if="nextBin?.kind === 'more-fit'">No eligible bin in this group. Continue checking nearby bins.</p>
            <p v-else-if="nextBin?.kind === 'none'">No eligible next bin found.</p>
          </div>
          <button v-if="nextBin?.kind === 'found'" type="button" :disabled="!canFindNext || !possibleNext(nextBin.suggestion.bin)"
            @click="destinationId = nextBin.suggestion.bin.id">Use {{ nextBin.suggestion.bin.code }} as destination</button>
        </div>
        <label class="span">Reason<input v-model="reason" required maxlength="200" /></label>
      </fieldset>
      <label v-if="original.backing.length" class="whole-position">
        <input v-model="moveAll" type="checkbox" :disabled="!editable || restricted > 0" />
        <span>Move the whole position with all offer backing
          <small>{{ line.quantity }} units in this position · {{ line.backedQuantity }} backed across {{ original.backing.length }} {{ original.backing.length === 1 ? 'offer' : 'offers' }}</small>
        </span>
      </label>
      <fieldset v-if="original.backing.length && !moveAll" class="backing-list" :disabled="!editable">
        <legend>Offer backing to move</legend>
        <p class="field-hint">Enter units for each offer that follows this stock. A blank count leaves that offer’s backing in the source bin.</p>
        <label v-for="offer in original.backing" :key="offer.offerId">
          <span>{{ recordedOfferPrice(offer) }} · {{ offer.quantity }} backed<small>Offer {{ offer.offerId }}</small></span>
          <input v-model="quantities[offer.offerId]" :aria-label="'Move backed units for offer ' + offer.offerId"
            type="number" inputmode="numeric" min="0" :max="offer.quantity" />
        </label>
      </fieldset>
      <p v-if="count" class="preview" aria-live="polite">{{ count }} units to move · {{ movedBacking }} backed<small v-if="positionContents(line)">{{ positionContents(line) }}</small></p>
      <p v-if="issue || (attempted && controls.feedback)" role="alert" class="warning">{{ issue || controls.feedback }}</p>
      <div class="actions"><button type="button" :disabled="sending" @click="emit('close')">Cancel</button>
        <button class="primary" :disabled="!available">Confirm transfer</button></div>
    </form>
  </dialog>
</template>
<style scoped>
.form-body .whole-position { display: flex; align-items: flex-start; gap: 8px }
.whole-position input[type=checkbox] { width: 17px; min-height: auto; flex: none; margin-top: 3px }
.whole-position small { display: block; font-weight: normal }
.field-hint, .backing-list span, .next-bin { overflow-wrap: anywhere }
.next-bin { display: grid; justify-items: start; gap: .25rem }
.next-bin p { margin: 0 }
</style>
