<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { api, ContractFailure, explain } from './api'
import { sameLabel, validLabel } from './binLabels'
import { suggestAddPartBins, type AddPartBins } from './addPart'
import RankedBinEvidence from './RankedBinEvidence.vue'
import { capacityLabel } from './binCapacity'
import { partDescription } from './buildProjects'
import type { Custody, CustodyCommand, FinishedAction } from './fulfillmentCustody'
import { sameFinishedSources, type FinishedSource } from './fulfillmentOrders'
import { contentKey, contentLabel, recordedContents, type Presence } from './setContents'

const props = defineProps<{ source: FinishedSource; action: FinishedAction; page: Custody; disabled: boolean; workspaceId: string; connected: boolean }>()
const emit = defineEmits<{ confirm: [CustodyCommand]; cancel: [] }>()
const original = props.source, item = original.catalog!, action = props.action
const revision = props.page.orderRevision, version = props.page.version, order = props.page.orderId
const restore = action === 'finished-restore', pack = action === 'finished-pack', unpack = action === 'finished-unpack'
const parcelAction = pack || unpack
const selectable = computed(() => props.page.parcels.filter(p => !p.handoffEventId && p.toteCode === original.toteCode))
const selection = ref(''), label = ref(''), confirmedOrder = ref('')
watch(selection, () => { label.value = '' })
const destination = computed(() => selectable.value.find(p => p.id === selection.value))
const parcelValid = computed(() => {
  if (!parcelAction) return true
  if (confirmedOrder.value !== order || !label.value || label.value !== label.value.trim() || /\p{Cc}/u.test(label.value)) return false
  if (unpack) return label.value === original.parcelLabel
  if (selection.value === 'new') return !props.page.parcels.some(p => p.label.toUpperCase() === label.value.toUpperCase())
  return destination.value?.label === label.value
})
const stale = computed(() => props.page.orderId !== order || props.page.orderRevision !== revision ||
  props.page.version !== version || !sameFinishedSources([original], (props.page.finished ?? []).filter(s => s.inventoryId === original.inventoryId)))
const title = { 'finished-pick': 'Pick finished item', 'finished-restore': 'Inspect and return finished item',
  'finished-pack': 'Pack finished item', 'finished-unpack': 'Unpack finished item' }[action]
const heading = ref<HTMLElement>()
onMounted(() => heading.value?.focus())
const position = ref(''), bin = ref(''), tote = ref(''), number = ref(''), variant = ref(''), color = ref('')
const alternate = ref(false), lookupLabel = ref(''), lookupNotice = ref(''), looking = ref(false)
const returnBin = shallowRef<Awaited<ReturnType<typeof api.lookupLabel>>>()
type SuggestedBin = AddPartBins['bins'][number]
const suggestions = shallowRef<SuggestedBin[]>(), checkingSuggestions = ref(false)
const suggestionNotice = ref(''), selectedSuggestion = shallowRef<SuggestedBin>()
const canFindBin = computed(() => restore && alternate.value && !!props.page.finishedReturnBins &&
  props.connected && !props.disabled && !stale.value)
let lookupVersion = 0
function clearReturnBin() {
  ++lookupVersion
  returnBin.value = selectedSuggestion.value = undefined
  lookupNotice.value = ''
  looking.value = false
  bin.value = ''
}
function clearSearch() {
  clearReturnBin()
  suggestions.value = undefined
  suggestionNotice.value = ''
  checkingSuggestions.value = false
}
watch([alternate, lookupLabel], clearSearch, { flush: 'sync' })
watch([canFindBin, () => props.workspaceId, () => props.page], () => {
  if (alternate.value) clearSearch()
}, { flush: 'sync' })
watch(() => props.page.finishedReturnBins, supported => { if (!supported) alternate.value = false })
onBeforeUnmount(() => ++lookupVersion)

async function rankedAlternatives() {
  const page = await suggestAddPartBins(props.workspaceId, item.id, item.revision, 1, original.locationId)
  const ids = new Set(page.bins.map(row => row.location.id))
  if (ids.size !== page.bins.length || page.bins.some(row => !row.fit?.allowed)) throw new ContractFailure()
  return page.bins.filter(row => row.location.id !== original.locationId)
}

function sameCandidate(before: SuggestedBin, after?: SuggestedBin) {
  const a = before.fit, b = after?.fit
  return !!after && !!a && !!b && before.location.code === after.location.code &&
    before.location.revision === after.location.revision && before.location.name === after.location.name &&
    before.physicalQuantity === after.physicalQuantity && before.matchingQuantity === after.matchingQuantity &&
    before.pieceLimit === after.pieceLimit && before.remainingQuantity === after.remainingQuantity &&
    a.verified === b.verified && a.score === b.score && a.currentFill === b.currentFill &&
    a.projectedFill === b.projectedFill && a.reasons.length === b.reasons.length &&
    a.reasons.every((reason, index) => b.reasons[index] === reason)
}

async function suggestBins() {
  if (!canFindBin.value || !props.workspaceId || checkingSuggestions.value) return
  lookupLabel.value = ''
  clearSearch()
  const request = lookupVersion
  checkingSuggestions.value = true
  try {
    const rows = await rankedAlternatives()
    if (request !== lookupVersion) return
    suggestions.value = rows
    if (!suggestions.value.length) suggestionNotice.value = 'No other bins were suggested. You can look up a registered bin by label.'
  } catch (error) {
    if (request === lookupVersion) suggestionNotice.value = 'Suggestions unavailable. You can look up a registered bin by label. ' + explain(error)
  } finally { if (request === lookupVersion) checkingSuggestions.value = false }
}

async function findReturnBin(suggestion?: SuggestedBin) {
  const label = suggestion?.location.code ?? lookupLabel.value
  if (!canFindBin.value || !validLabel(label) || looking.value || (suggestion && !suggestions.value?.includes(suggestion))) return
  if (suggestion) clearReturnBin()
  else clearSearch()
  const request = lookupVersion
  looking.value = true
  try {
    // Locks and contents can change without changing a bin's label or total count.
    const [found, refreshed] = await Promise.all([api.lookupLabel(label), suggestion ? rankedAlternatives() : undefined])
    if (request !== lookupVersion) return
    const current = found.bin.location
    const candidate = refreshed?.find(row => row.location.id === current.id)
    if (suggestion && (!sameCandidate(suggestion, candidate) || !found.complete || found.bin.archived || !found.isCanonical ||
        current.id !== suggestion.location.id || current.revision !== suggestion.location.revision ||
        current.name !== suggestion.location.name || found.bin.physicalQuantity !== suggestion.physicalQuantity ||
        found.bin.capacity?.pieceLimit !== suggestion.pieceLimit || found.bin.capacity?.remainingQuantity !== suggestion.remainingQuantity)) {
      suggestions.value = undefined
      suggestionNotice.value = 'This suggested bin changed. Check suggestions again or look up a registered bin by label.'
    } else if (!found.complete || found.bin.archived) lookupNotice.value = 'Choose an active registered bin and look up its label again.'
    else if (current.id === original.locationId) lookupNotice.value = 'This is the original bin. Select Original bin or look up a different bin.'
    else {
      returnBin.value = found
      suggestions.value = refreshed
      selectedSuggestion.value = candidate
    }
  } catch (error) {
    if (request === lookupVersion) {
      if (suggestion) suggestions.value = undefined
      lookupNotice.value = explain(error)
    }
  } finally { if (request === lookupVersion) looking.value = false }
}
const binConfirmed = computed(() => {
  if (!alternate.value) return bin.value === original.binCode
  const found = returnBin.value
  return canFindBin.value && !!found &&
    (sameLabel(bin.value, found.matchedLabel) || sameLabel(bin.value, found.bin.location.code))
})
const condition = ref(''), identity = ref(false), sellable = ref(false), reason = ref(''), evidence = ref('')
const box = ref<Presence>(''), instructions = ref<Presence>('')
const observed = computed(() => recordedContents(box.value, instructions.value))
const decision = ref<'sellable' | 'quarantine'>('sellable')
const held = computed(() => restore && props.page.finishedReturnReview === true && decision.value === 'quarantine')
const holdConfirmed = ref(false)
watch(() => props.page.finishedReturnReview, supported => { if (!supported) decision.value = 'sellable' })
watch(decision, () => {
  identity.value = false
  sellable.value = false
  holdConfirmed.value = false
  if (condition.value === 'damaged') condition.value = ''
}, { flush:'sync' })
watch([position, bin, tote, number, color, variant, identity, condition, box, instructions, reason, evidence], () => {
  holdConfirmed.value = false
}, { flush:'sync' })
const inspectionMatches = computed(() => {
  const expected = item.condition === 'new' ? 'N' : item.condition === 'used' ? 'U' : undefined
  if (original.setContents && !observed.value) return false
  const contentsMatch = contentKey(original.setContents) === contentKey(observed.value)
  if (held.value) return condition.value === 'damaged' || (condition.value === expected && !contentsMatch)
  return condition.value === expected && contentsMatch
})
const correctCustody = computed(() => {
  if (action === 'finished-pick') return !original.pickId
  if (!original.pickId || tote.value !== original.toteCode) return false
  return unpack ? !!original.packId : !original.packId
})
const valid = computed(() => !props.disabled && !stale.value && original.reserved && identity.value && parcelValid.value &&
  correctCustody.value && (!unpack || !!reason.value.trim()) &&
  position.value.trim().toLowerCase() === original.positionId.toLowerCase() && binConfirmed.value &&
  !!tote.value.trim() && tote.value.trim() === tote.value && !/\p{Cc}/u.test(tote.value) &&
  number.value === item.itemNumber && (!item.variant || variant.value === item.variant) &&
  (item.colorId == null || color.value === String(item.colorId)) &&
  inspectionMatches.value &&
  (!restore || ((held.value ? holdConfirmed.value : sellable.value) && !!reason.value.trim() && !!evidence.value.trim())))

function confirm() {
  if (!valid.value) return
  emit('confirm', { action, expectedOrderRevision: revision,
    expectedVersion: version, inventoryId: original.inventoryId, positionId: original.positionId,
    binCode: bin.value, toteCode: tote.value, quantity: 1, itemNumber: number.value, condition: condition.value,
    finishedEventId: original.eventId, finishedBindingId: original.bindingId,
    ...(item.colorId != null ? { colorId: item.colorId } : {}),
    ...(original.setContents ? { finishedSetContents: observed.value } : {}),
    ...(original.pickId ? { pickId: original.pickId } : {}),
    ...(parcelAction ? { parcelLabel: label.value, parcelId: unpack ? original.parcelId : destination.value?.id ?? crypto.randomUUID() } : {}),
    ...(restore && alternate.value ? { destinationLocationId: returnBin.value!.bin.location.id } : {}),
    ...(unpack ? { finishedPackId: original.packId, reason: reason.value.trim() } : {}),
    ...(restore ? { inspection: held.value ? 'quarantine' : 'sellable', reason: reason.value.trim(), evidence: evidence.value.trim() } : {})
  })
}
</script>

<template>
  <section class="panel" :aria-label="title">
    <header class="panel-head"><h2 ref="heading" tabindex="-1">{{ title }}</h2></header>
    <form class="body" @submit.prevent="confirm">
      <p><strong>{{ item.name }} · {{ item.itemNumber }}</strong> · {{ partDescription(item) }}</p>
      <p>Order {{ order }} · Lot {{ original.inventoryId }} · Position {{ original.positionId }}</p>
      <p>Source bin {{ original.binCode }}<template v-if="original.pickId"> · Tote {{ original.toteCode }}</template>
        <template v-if="original.setContents"> · {{ contentLabel(original.setContents) }}</template></p>
      <p v-if="stale" role="alert">The order, reservation or custody changed. Close this form and review the current unit.</p>
      <fieldset :disabled="disabled || stale">
        <label>Confirm finished position ID<input v-model="position" required maxlength="36" autocomplete="off"></label>
        <template v-if="restore && page.finishedReturnBins">
          <label>Finished return destination<select v-model="alternate"><option :value="false">Original bin</option>
            <option :value="true">Another registered bin</option></select></label>
          <template v-if="alternate">
            <div role="group" aria-label="Suggested finished return bins" class="ranked">
              <button type="button" :disabled="!canFindBin || checkingSuggestions || looking" @click="suggestBins">Suggest return bins</button>
              <p v-if="checkingSuggestions || suggestionNotice" role="status">{{ suggestionNotice || 'Checking ranked bins…' }}</p>
              <div v-for="row in suggestions" :key="row.location.id" class="candidate">
                <button type="button" :disabled="!canFindBin || looking" @click="findReturnBin(row)">Use {{ row.location.code }} · {{ row.location.name }}</button>
                <RankedBinEvidence :row="row" :locked="false" />
                <small v-if="!row.fit?.verified">Check physical clearance by hand before placing the unit.</small>
              </div>
              <p v-if="selectedSuggestion">Selected {{ selectedSuggestion.location.code }}. Scan the physical return bin label to confirm.</p>
            </div>
            <label>Find finished return bin by label<input v-model="lookupLabel" @keydown.enter.prevent="findReturnBin()" maxlength="48" spellcheck="false" autocomplete="off"></label>
            <button type="button" :disabled="!canFindBin || !validLabel(lookupLabel) || looking" @click="findReturnBin()">Look up finished return bin</button>
            <p v-if="looking || lookupNotice" role="status">{{ lookupNotice || 'Looking up return bin...' }}</p>
            <p v-if="returnBin" role="status">{{ returnBin.bin.location.code }} / {{ returnBin.bin.location.name }} / {{ capacityLabel(returnBin.bin) }}
              <template v-if="!returnBin.isCanonical"> / Matched label {{ returnBin.matchedLabel }}</template></p>
          </template>
        </template>
        <label>{{ alternate ? 'Confirm finished return bin label' : 'Confirm source bin label' }}<input v-model="bin" required maxlength="48" autocomplete="off"></label>
        <label>Tote code<input v-model="tote" required maxlength="64" autocomplete="off"></label>
        <template v-if="parcelAction">
          <label>Confirm order number<input v-model="confirmedOrder" required inputmode="numeric" autocomplete="off"></label>
          <label v-if="pack">Destination parcel<select v-model="selection" required>
            <option value="">Select parcel</option><option value="new">New parcel</option>
            <option v-for="p in selectable" :key="p.id" :value="p.id">{{ p.label }}</option>
          </select></label>
          <p v-if="unpack">Return the unit from parcel {{ original.parcelLabel }} to tote {{ original.toteCode }}.</p>
          <label>Confirm parcel label<input v-model="label" required maxlength="64" autocomplete="off"></label>
          <label v-if="unpack">Unpack reason<input v-model="reason" required maxlength="500"></label>
        </template>
        <label>Confirm item number<input v-model="number" required maxlength="64" autocomplete="off"></label>
        <label v-if="item.variant">Confirm variant<input v-model="variant" required maxlength="64" autocomplete="off"></label>
        <label v-if="item.colorId != null">Confirm color ID<input v-model="color" required inputmode="numeric" autocomplete="off"></label>
        <template v-if="restore && page.finishedReturnReview">
          <label>Finished return decision<select v-model="decision">
            <option value="sellable">Return an exact, sellable match</option>
            <option value="quarantine">Hold an identified item for inspection</option>
          </select></label>
          <p v-if="held">Record the damage or different set contents. Leave any unidentified unit in the tote. The buyer keeps the reservation while the item is under review.</p>
        </template>
        <label>Confirm condition<select v-model="condition" required><option value="">Select condition</option><option value="N">New</option><option value="U">Used</option><option v-if="held" value="damaged">Damaged</option></select></label>
        <template v-if="original.setContents">
          <label>Original box observed<select v-model="box" required><option value="">Select</option><option value="yes">Present</option><option value="no">Absent</option></select></label>
          <label>Printed instructions observed<select v-model="instructions" required><option value="">Select</option><option value="yes">Present</option><option value="no">Absent</option></select></label>
        </template>
        <label class="check"><input v-model="identity" type="checkbox">I checked one physical unit against {{ held ? 'the recorded position, item number, color and' : 'this identity, including completeness, color and' }} {{ item.variant ? 'variant ' + item.variant : 'the absence of a variant' }}.</label>
        <template v-if="restore">
          <label v-if="!held" class="check"><input v-model="sellable" type="checkbox">I inspected the unit and confirmed its condition and contents are sellable.</label>
          <label>Return reason<input v-model="reason" required maxlength="500"></label>
          <label>Inspection evidence<textarea v-model="evidence" required maxlength="500" rows="2"></textarea></label>
          <label v-if="held" class="check"><input v-model="holdConfirmed" type="checkbox">I confirmed the returned unit's identity and observed condition and contents. Keep it under buyer protection for inspection.</label>
        </template>
      </fieldset>
      <div class="buttons"><button type="button" @click="emit('cancel')">Cancel</button>
        <button type="submit" :disabled="!valid">{{ held ? 'Confirm held return' : restore ? 'Confirm inspected return' : pack ? 'Confirm finished pack' : unpack ? 'Confirm finished unpack' : 'Confirm finished pick' }}</button></div>
    </form>
  </section>
</template>

<style scoped>
.body,fieldset,label{display:grid;gap:.45rem}.body{padding:1rem;overflow-wrap:anywhere}.body p{margin:0}
fieldset{border:0;margin:0;padding:.5rem 0;gap:.65rem}label{max-width:34rem}.check,.buttons{display:flex;gap:.55rem;align-items:center}
.ranked,.candidate{display:grid;gap:.4rem;justify-items:start}.candidate{border-inline-start:2px solid var(--muted);padding-inline-start:.65rem}
.check input{width:1.15rem;height:1.15rem;min-height:0;flex:none}
</style>
