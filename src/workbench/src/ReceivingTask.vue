<script setup lang="ts">
import {capacityPreview,exceedsCapacity} from './binCapacity'
import { useBinRegistry } from './useBinRegistry'
import { useDestinationLock } from './useDestinationLock'
import { useStoragePlacement } from './useStoragePlacement'
import StoragePlacementStatus from './StoragePlacementStatus.vue'
import RankedBinCards from './RankedBinCards.vue'
import { useRankedBins } from './useRankedBins'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { Dispatch, Location, Purchase, ReceivingWorkspace, Workspace } from './api'
import { explain } from './api'
import { fractionDigits, itemLabel, legacyPriceCompatible, parseMoney, receiptCost } from './receiving'
import { parseAllocation } from './minorAmounts'
import { distinguishPositions, purchasePositions } from './pooledOffers'
import SetContentsFields from './SetContentsFields.vue'
import ReceivingIntakeAssist from './ReceivingIntakeAssist.vue'
import IntakeLabelOptions from './IntakeLabelOptions.vue'
import { jobStates, resumeSavedLabel, type IntakeConfirmation, type IntakeLabelIntent, type Station, type StationContext } from './intakeStation'
import { contentKey, contentLabel, recordedContents, type Presence } from './setContents'

const props = defineProps<{
  purchase: Purchase; requestedDelivery?: string; stock: ReceivingWorkspace; workspace: Workspace; workspaceId: string; enabled: boolean; dispatch: Dispatch;
  stations: Station[]; intakeContext: StationContext; intakeReady: boolean
}>()
const emit = defineEmits<{ failure: [unknown]; refreshStations: []; selectDelivery: [id?: string] }>()
type Step = 'receive' | 'putaway' | 'offer'
const pendingLines = computed(() => props.purchase.deliveries.filter(d => d.intakeQuantity > 0 && !d.awaitingParts))
const awaitingCount = computed(() => props.purchase.deliveries.reduce((count, d) => count + (d.awaitingParts ? d.intakeQuantity : 0), 0))
const remaining = computed(() => props.purchase.orderedQuantity - props.purchase.deliveries.reduce((total, delivery) => total + delivery.quantity, 0))
const eligible = computed(() => props.workspace.catalog.filter(c => c.integrationEligible))
const placements = computed(() => purchasePositions(props.purchase))
const step = ref<Step>(props.requestedDelivery || pendingLines.value.length ? 'putaway' : remaining.value ? 'receive' : 'offer')
const baseRevision = ref(props.purchase.revision)
const stale = computed(() => props.purchase.revision !== baseRevision.value || (step.value === 'offer' && catalogChanged.value))
const issue = ref('')
const labelMessage = ref('')
const labelIntent = ref<IntakeLabelIntent | null>(null)
const validLabelIntent = ref(true)
const labelSession = ref(0)
let active = true
onBeforeUnmount(() => { active = false })
const deliveryReference = ref('')
const counted = ref<number>()
const identity = ref('')
const receiptItem = ref('')
const intakeProof = ref<IntakeConfirmation | null>(null)
const intakeScope = computed(() => JSON.stringify([props.purchase.id, props.purchase.revision, deliveryReference.value.trim()]))
const identifiedReceipt = computed(() => identity.value === 'identified' ? receiptItem.value : '')
const minifigureReceipt = computed(() => eligible.value.find(item => item.id === identifiedReceipt.value && item.itemType === 'minifigure'))
const labelScope = computed(() => minifigureReceipt.value ? minifigureReceipt.value.id + ':' + minifigureReceipt.value.revision : '')
const box = ref<Presence>('')
const instructions = ref<Presence>('')
const inspected = computed(() => recordedContents(box.value, instructions.value))
const receivingSet = computed(() => identity.value === 'identified' && props.workspace.catalog.some(c => c.id === receiptItem.value && c.itemType === 'set'))
const basis = ref('')
const amount = ref('')
const deliveryId = ref(props.requestedDelivery ?? pendingLines.value[0]?.id ?? '')
const receipt = computed(() => props.purchase.deliveries.find(d => d.id === deliveryId.value))
const putawayHeading = ref<HTMLElement>()
const line = computed(() => pendingLines.value.find(d => d.id === deliveryId.value))
const identifiedItem = ref('')
const target = ref('')
const scanned = ref('')
const bins=useBinRegistry(()=>[scanned.value])
const moved = ref<number | ''>()
const targetRow=computed(()=>bins.rows.value.get(target.value))
const tooFull=computed(()=>exceedsCapacity(targetRow.value,Number(moved.value || 0)))
const offerItem = ref('')
const offeredRevision = ref<number>()
const offerConfiguration = ref('')
const descriptionChoice = ref<string>()
const sellingCurrency = ref(props.purchase.currency)
const priceCurrency = computed(() => sellingCurrency.value.trim().toUpperCase())
const price = ref('')
const quantities = ref<Record<string, number | ''>>({})
const includeOther = ref(false)
const otherRevisions = ref<Record<string, number>>({})
const otherQuantities = ref<Record<string, number>>({})
const selectedItem = computed(() => line.value?.catalogId || identifiedItem.value)
const currentItem = computed(() => props.workspace.catalog.find(c => c.id === selectedItem.value))
const lock = useDestinationLock(() => props.workspaceId, () => props.enabled && step.value === 'putaway',
  reason => emit('failure', reason), () => target.value, () => currentItem.value, () => props.workspace.asOf)
const placingSet = computed(() => currentItem.value?.itemType === 'set')
const needsReconfirmation = computed(() => Boolean(line.value?.catalogId && currentItem.value &&
  currentItem.value.revision !== line.value.catalogRevision))
const confirmedRevision = ref<number | null>(null)
const verifiedIdentity = computed(() => currentItem.value?.integrationEligible &&
  ((line.value?.catalogId && !needsReconfirmation.value) || confirmedRevision.value === currentItem.value.revision))
const placement = useStoragePlacement(() => props.workspaceId, () => props.enabled && step.value === 'putaway' && !!verifiedIdentity.value,
  () => target.value, () => currentItem.value?.id, () => currentItem.value?.revision, () => moved.value || undefined,
  () => props.workspace.asOf, reason => emit('failure', reason))
// Preview the remainder before a count is entered. Only a physical count can authorize placement.
const putawayRecommendationCount = computed(() => {
  const units = line.value?.intakeQuantity
  if (!units) return
  if (moved.value === undefined || moved.value === '') return units
  if (Number.isSafeInteger(moved.value) && moved.value > 0 && moved.value <= units) return moved.value
})
const ranking = useRankedBins(() => props.workspaceId, () => verifiedIdentity.value ? currentItem.value : undefined,
  () => putawayRecommendationCount.value, () => props.enabled && step.value === 'putaway' && !stale.value,
  lock, reason => emit('failure', reason))
function refreshSuggestions() {
  ranking.refresh()
  placement.refresh()
}
const available = computed(() => placements.value.filter(p => p.freeToBackQuantity > 0 &&
  eligible.value.some(c => c.id === p.catalogId && c.revision === p.catalogRevision &&
    (c.itemType !== 'set' || (props.stock.setContentsSupported && p.setContents)))))
const repairOnly = computed(() => awaitingCount.value > 0 && !remaining.value && !pendingLines.value.length && !available.value.length)
const itemsToOffer = computed(() => eligible.value.filter(c => available.value.some(p => p.catalogId === c.id)))
const offerIdentity = computed(() => eligible.value.find(c => c.id === offerItem.value))
const catalogChanged = computed(() => !!offerItem.value && offeredRevision.value !== offerIdentity.value?.revision)
const configurations = computed(() => new Map(available.value.filter(p => p.catalogId === offerItem.value && p.setContents)
  .map(p => [contentKey(p.setContents), p.setContents!])))
const promised = computed(() => configurations.value.get(offerConfiguration.value))
const configured = computed(() => available.value.filter(p => p.catalogId === offerItem.value &&
  (offerIdentity.value?.itemType !== 'set' || (promised.value && contentKey(p.setContents) === offerConfiguration.value))))
// No description is a distinct offer choice. Only an unselected radio group is undefined.
const descriptions = computed(() => [...new Set(configured.value.map(p => p.buyerDescription))])
const offeredDescription = computed(() => descriptions.value.length === 1 ? descriptions.value[0] : descriptionChoice.value)
const positions = computed(() => distinguishPositions(configured.value.filter(p => p.buyerDescription === offeredDescription.value)))
const otherCandidates = computed(() => {
  const item = offerIdentity.value
  if (!props.stock.pooledOffersSupported || !item || offeredDescription.value === undefined) return []
  return props.stock.purchases.filter(p => p.id !== props.purchase.id).map(purchase => ({
    purchase, positions: purchasePositions(purchase).filter(p => p.catalogId === item.id &&
      p.catalogRevision === item.revision && p.freeToBackQuantity > 0 &&
      (item.itemType !== 'set' || (promised.value && contentKey(p.setContents) === offerConfiguration.value)))
  }))
})
const otherSources = computed(() => otherCandidates.value.map(({ purchase, positions }) => ({
  purchase, positions: distinguishPositions(positions.filter(p => p.buyerDescription === offeredDescription.value))
})).filter(source => source.positions.length > 0))
const excludedOther = computed(() => otherCandidates.value.some(source =>
  source.positions.some(p => p.buyerDescription !== offeredDescription.value)))
const otherStale = computed(() => Object.entries(otherRevisions.value).some(([id, revision]) =>
  !props.stock.pooledOffersSupported || otherSources.value.find(source => source.purchase.id === id)?.purchase.revision !== revision))
const extraBacking = computed(() => otherSources.value.map(source => ({
  purchaseId: source.purchase.id, expectedRevision: otherRevisions.value[source.purchase.id],
  backing: source.positions.filter(p => otherQuantities.value[p.id] > 0)
    .map(p => ({ placementId:p.id, quantity:otherQuantities.value[p.id] }))
})).filter(source => source.backing.length > 0))
const extraUnits = computed(() => Object.values(otherQuantities.value).reduce((sum, quantity) => sum + quantity, 0))
const backed = computed(() => positions.value.reduce((total, p) => total + Number(quantities.value[p.id] || 0), 0))
const canBack = computed(() => positions.value.reduce((sum, p) => sum + p.freeToBackQuantity, 0))
const withheld = computed(() => Math.max(0, canBack.value - backed.value))
const location = computed(() => props.workspace.locations.find(l => l.id === target.value))
const label = (id: string) => itemLabel(props.workspace.catalog, id)
function clearBin() { scanned.value = ''; moved.value = undefined; issue.value = '' }
function clearPlacement() { identifiedItem.value = ''; confirmedRevision.value = null; target.value = ''; clearBin() }
function selectDelivery(id: string) {
  deliveryId.value = id
  clearPlacement()
  box.value = ''; instructions.value = ''
  emit('selectDelivery', id || undefined)
}
onMounted(() => {
  if (step.value === 'putaway' && !props.requestedDelivery && deliveryId.value)
    emit('selectDelivery', deliveryId.value)
})
watch(() => props.requestedDelivery, id => {
  if (!id && step.value === 'putaway' && deliveryId.value) {
    // Browser Back can return to the purchase without requesting a delivery.
    selectDelivery('')
  } else if (id && (id !== deliveryId.value || step.value !== 'putaway')) {
    change('putaway', id)
    void nextTick(() => putawayHeading.value?.focus())
  }
})
watch([identifiedReceipt, intakeScope, labelScope], () => { labelIntent.value = null; validLabelIntent.value = true })
watch(() => props.intakeContext.csrf, () => { ++labelSession.value; labelIntent.value = null; validLabelIntent.value = true })
watch([deliveryId,receiptItem,identity,selectedItem,step], () => { box.value = ''; instructions.value = '' })
function identifyMixed(id: string) {
  identifiedItem.value = id
  confirmedRevision.value = currentItem.value?.revision ?? null
  clearBin()
}
watch(() => currentItem.value?.revision, revision => {
  if (confirmedRevision.value !== null && revision !== confirmedRevision.value) {
    confirmedRevision.value = null
    if (!line.value?.catalogId) { identifiedItem.value = ''; clearBin() }
  }
})
function chooseManualBin(id: string) {
  target.value = id
  clearBin()
}
function chooseSuggestedBin(bin: Location) {
  if (!bins.isActive(bin.id) || lock.lockStatus(bin.id) === 'conflict') return
  target.value = bin.id
  scanned.value = ''
  issue.value = ''
}
function resetOther() {
  includeOther.value = false
  otherRevisions.value = {}
  otherQuantities.value = {}
}
function setOther(purchase: Purchase, positionId: string, value: string) {
  if (otherStale.value) return
  if (value && Number(value) > 0) {
    otherQuantities.value[positionId] = Number(value)
    otherRevisions.value[purchase.id] ??= purchase.revision
  } else {
    delete otherQuantities.value[positionId]
    if (!purchasePositions(purchase).some(position => otherQuantities.value[position.id] > 0)) delete otherRevisions.value[purchase.id]
  }
}
watch(offerItem, () => { offeredRevision.value = offerIdentity.value?.revision; offerConfiguration.value = '' }, {flush:'sync'})
watch([offerItem, offerConfiguration], ([item, contents], [previousItem, previousContents]) => {
  if ((previousItem && previousItem !== item) || (previousContents && previousContents !== contents)) price.value = ''
  descriptionChoice.value = undefined
  clearBacking()
}, {flush:'sync'})
watch(descriptionChoice, (choice, previous) => {
  if (choice !== undefined && previous !== undefined) price.value = ''
  clearBacking()
})
function clearBacking() { quantities.value = {}; resetOther(); issue.value = '' }
watch(priceCurrency, () => { price.value = ''; issue.value = '' })
function change(next: Step, id = deliveryId.value || pendingLines.value[0]?.id || '') {
  step.value = next
  baseRevision.value = props.purchase.revision
  issue.value = ''
  if (next === 'putaway') selectDelivery(id)
  else {
    clearPlacement()
    emit('selectDelivery')
  }
  deliveryReference.value = ''; counted.value = undefined; identity.value = ''; receiptItem.value = ''; basis.value = ''; amount.value = ''
  intakeProof.value = null
  labelIntent.value = null
  validLabelIntent.value = true
  offerItem.value = ''; sellingCurrency.value = props.purchase.currency; price.value = ''; quantities.value = {}; resetOther()
}
async function save() {
  if (!props.enabled || stale.value) return
  issue.value = ''
  const common = { commandId: crypto.randomUUID(), purchaseId: props.purchase.id, expectedRevision: baseRevision.value }
  const workspaceId = props.workspaceId
  if (step.value === 'receive') {
    if (!counted.value || !identity.value || !basis.value || !validLabelIntent.value) return
    if (receivingSet.value && (!props.stock.setContentsSupported || !inspected.value)) return
    let itemCostMinor: number | null = null
    if (basis.value === 'known') {
      try {
        itemCostMinor = props.stock.receiptPrecisionSupported
          ? parseAllocation(amount.value, fractionDigits(props.purchase.currency))
          : parseMoney(amount.value, props.purchase.currency)
      } catch (error) { issue.value = (error as Error).message; return }
    }
    const proof = intakeProof.value
    const label = labelIntent.value
    const context = props.intakeContext
    labelMessage.value = ''
    if (proof && (!props.intakeReady || proof.catalogId !== identifiedReceipt.value ||
        !eligible.value.some(item => item.id === proof.catalogId && item.revision === proof.catalogRevision))) {
      issue.value = 'Review the current intake evidence before saving this delivery.'
      return
    }
    const result = await props.dispatch({ kind: 'delivery', workspaceId, body: { ...common,
      reference: deliveryReference.value.trim(), quantity: counted.value,
      catalogId: identity.value === 'identified' ? receiptItem.value : null, itemCostMinor,
      ...(itemCostMinor !== null && props.stock.receiptPrecisionSupported ? { amountScaleVersion: 2 as const } : {}),
      ...(proof ? { intakeConfirmation: proof } : {}),
      ...(label ? { intakeLabel: label } : {}),
      ...(receivingSet.value ? {setContents:inspected.value} : {}) } })
    if (result && active) {
      if (step.value === 'receive') change('putaway', result.entityId)
      if (label && active && context.workspaceId === props.intakeContext.workspaceId && context.csrf === props.intakeContext.csrf) {
        try {
          const job = await resumeSavedLabel(context, result.entityId, label.confirmedMedia ?? undefined)
          if (active) labelMessage.value = jobStates[job.state]
        } catch (error) {
          if (active) {
            labelMessage.value = 'Delivery saved. Read its saved label request to continue. ' + explain(error)
            emit('failure', error)
          }
        }
      }
    }
  } else if (step.value === 'putaway') {
    if (!line.value || !moved.value || !putawayRecommendationCount.value || !location.value || !verifiedIdentity.value || tooFull.value || !lock.allowed.value || !placement.allowed.value) return
    if (placingSet.value && (!props.stock.setContentsSupported || (!line.value.setContents && !inspected.value))) return
    if (!bins.isActive(location.value.id) || !bins.matches(location.value,scanned.value)) {
      issue.value = 'Bin code does not match the selected destination. Check the physical label before confirming.'
      return
    }
    const placing = line.value.id
    const result = await props.dispatch({ kind: 'putaway', workspaceId, body: { ...common,
      deliveryId: placing, catalogId: selectedItem.value, locationId: target.value,
      ...(confirmedRevision.value !== null ? { confirmedCatalogRevision: confirmedRevision.value } : {}),
      confirmedLocationCode: scanned.value, quantity: moved.value,
      ...(placingSet.value ? {setContents:line.value.setContents ?? inspected.value} : {}) } })
    if (!active || step.value !== 'putaway' || deliveryId.value !== placing) return
    if (result) {
      // Follow the receipt after refresh, even when another box arrived earlier.
      // A missing read or another pending delivery must never redirect this placement.
      if (!props.stock.complete || !receipt.value || receipt.value.intakeQuantity || pendingLines.value.length) {
        change('putaway', placing)
        await nextTick()
        putawayHeading.value?.focus()
      } else change(remaining.value ? 'receive' : 'offer')
    }
  } else {
    if (!offerItem.value || !backed.value) { issue.value = 'Enter the quantity to back from at least one position.'; return }
    let unitPriceMinor: number
    try { unitPriceMinor = parseMoney(price.value, priceCurrency.value) }
    catch (error) { issue.value = (error as Error).message; return }
    if (unitPriceMinor <= 0) { issue.value = 'Enter a positive manual price.'; return }
    const backing = positions.value.filter(p => Number(quantities.value[p.id]) > 0)
      .map(p => ({ placementId: p.id, quantity: Number(quantities.value[p.id]) }))
    if (otherStale.value || !offerIdentity.value || (offerIdentity.value.itemType === 'set' && !promised.value)) return
    const sources = extraBacking.value
    if (backing.length + sources.reduce((sum, source) => sum + source.backing.length, 0) > 64) {
      issue.value = 'Choose up to 64 positions for one offer.'
      return
    }
    const result = sources.length ? await props.dispatch({ kind:'pooled-offer', workspaceId, body:{
      ...common, catalogId:offerItem.value, expectedCatalogRevision:offerIdentity.value.revision, unitPriceMinor,
      currency:priceCurrency.value, backing, additionalSources:sources, ...(promised.value ? {setContents:promised.value} : {})
    } }) : await props.dispatch({ kind: 'offer', workspaceId, body: {
      ...common, catalogId: offerItem.value, unitPriceMinor, backing, ...(promised.value ? {setContents:promised.value} : {}),
      ...(priceCurrency.value === props.purchase.currency && legacyPriceCompatible(priceCurrency.value)
        ? {} : { currency: priceCurrency.value })
    } })
    if (result) change('offer')
  }
}
</script>
<template>
  <section class="panel receiving-task" aria-label="Purchase workflow">
    <header class="panel-head"><div><h2>{{ purchase.reference }}</h2><small>{{ purchase.source }}</small></div>
      <span class="tag" :class="{held: pendingLines.length || awaitingCount}">{{ pendingLines.length ? 'Awaiting putaway' : remaining ? 'Open purchase' : awaitingCount ? 'Awaiting Parts' : 'Stored' }}</span></header>
    <p v-if="awaitingCount" class="repairs">
      <span>{{ awaitingCount }} {{ awaitingCount === 1 ? 'figure' : 'figures' }} awaiting inspection or repair.</span>
      <a :href="'#add-part/awaiting-parts/' + purchase.id">Review Awaiting Parts</a>
    </p>
    <div v-if="!repairOnly" class="receiving-steps" role="group" aria-label="Receiving actions">
      <button type="button" :aria-pressed="step === 'receive'" @click="change('receive')">Receive</button>
      <button type="button" :aria-pressed="step === 'putaway'" @click="change('putaway')">Put away</button>
      <button type="button" :aria-pressed="step === 'offer'" @click="change('offer')">Prepare offer</button>
    </div>
    <p v-if="labelMessage" role="status">{{ labelMessage }}</p>
    <div v-if="stale" class="warning revision" role="status">{{ catalogChanged && step === 'offer' ? 'The selected catalog identity changed. Review the current item and stock.' : 'The purchase changed. Review its current balances before recording another action.' }}
      <button @click="change(step)">Review current balance</button></div>
    <p v-if="step === 'putaway' && deliveryId && !line" class="field-hint receipt-status" role="status">
      <template v-if="!receipt">This delivery is unavailable for this purchase.</template>
      <template v-else-if="receipt.awaitingParts">{{ receipt.reference }} is in Awaiting Parts. Inspect the figure before placement.</template>
      <template v-else><strong>{{ receipt.reference }}</strong> · <span>No units remain for this delivery.</span></template>
      <template v-if="pendingLines.length"> Choose another delivery to continue.</template>
    </p>
    <form v-if="!repairOnly" class="form-body" @submit.prevent="save">
      <template v-if="step === 'receive'">
        <h3>Receive a delivery</h3>
        <p class="field-hint">{{ remaining }} of {{ purchase.orderedQuantity }} ordered units still to receive.</p>
        <fieldset v-if="remaining" class="fields" :disabled="!enabled || stale">
          <label>Delivery reference<input v-model="deliveryReference" required maxlength="64" /></label>
          <label>Units received<input v-model="counted" type="number" inputmode="numeric" min="1" :max="remaining" required /></label>
          <label>Item identification<select v-model="identity" required><option disabled value="">Choose identification</option>
            <option value="identified">Identified catalog item</option><option value="mixed">Unidentified · quarantine</option></select></label>
          <label v-if="identity === 'identified'">Received catalog item<select v-model="receiptItem" required><option disabled value="">Choose item</option>
            <option v-for="c in workspace.catalog" :key="c.id" :value="c.id">{{ label(c.id) }}</option></select></label>
          <ReceivingIntakeAssist :context="intakeContext" :scope-key="intakeScope" :enabled="enabled && intakeReady && !stale"
            :stations="stations" :catalog="eligible" :catalog-id="identifiedReceipt" :quantity="counted" :remaining="remaining"
            @identify="item => { identity = 'identified'; receiptItem = item }" @count="counted = $event"
            @evidence="intakeProof = $event" @failure="emit('failure',$event)" @refresh-stations="emit('refreshStations')" />
          <IntakeLabelOptions v-if="minifigureReceipt" :key="intakeScope + labelScope + ':' + labelSession"
            :stations="stations" :catalog-id="minifigureReceipt.id" :catalog-revision="minifigureReceipt.revision"
            @change="(intent, valid) => { labelIntent = intent; validLabelIntent = valid }" />
          <template v-if="receivingSet">
            <SetContentsFields v-model:box="box" v-model:instructions="instructions" />
            <p class="span field-hint">Record sets with different box or instruction contents as separate deliveries.</p>
          </template>
          <label>Item cost basis<select v-model="basis" required><option disabled value="">Choose basis</option><option value="known">Documented</option><option value="unknown">Unknown</option></select></label>
          <label v-if="basis === 'known'">Total item cost ({{ purchase.currency }})<input v-model="amount" inputmode="decimal" required /></label>
        </fieldset>
        <p v-if="remaining" class="field-hint">Received units stay unavailable until their destination and count are confirmed.</p>
        <p v-if="receivingSet && !stock.setContentsSupported" class="warning">Update the server to record this set’s box and instructions.</p>
        <button v-if="remaining" class="primary" :disabled="!enabled || stale || !validLabelIntent || (receivingSet && !stock.setContentsSupported)">Receive delivery</button>
      </template>
      <template v-else-if="step === 'putaway'">
        <h3 id="putaway-heading" ref="putawayHeading" tabindex="-1">Confirm putaway</h3>
        <p v-if="line" class="receipt-progress" role="status">
          <strong>{{ line.reference }}</strong> · {{ line.intakeQuantity }} of {{ line.quantity }} left to put away
        </p>
        <p v-else-if="!deliveryId && !pendingLines.length" class="field-hint">No units are waiting for putaway.</p>
        <label v-if="pendingLines.length">Delivery to put away
          <select :value="line?.id || ''" :disabled="!enabled || stale" required
            @change="selectDelivery(($event.target as HTMLSelectElement).value)">
            <option disabled value="">Choose delivery</option>
            <option v-for="d in pendingLines" :key="d.id" :value="d.id">{{ d.reference }} · {{ d.intakeQuantity }} {{ d.catalogId ? 'in intake' : 'in quarantine' }}</option>
          </select>
        </label>
        <template v-if="line">
          <fieldset class="fields" :disabled="!enabled || stale">
            <label v-if="line && !line.catalogId" class="span">Identified catalog item<select :value="identifiedItem" @change="identifyMixed(($event.target as HTMLSelectElement).value)" required><option disabled value="">Choose the verified variant and condition</option>
              <option v-for="c in eligible" :key="c.id" :value="c.id">{{ label(c.id) }}</option></select></label>
            <p v-else-if="line?.catalogId" class="span field-hint">{{ label(line.catalogId) }}</p>
            <template v-if="placingSet && line">
              <p v-if="line.setContents" class="span field-hint">{{ contentLabel(line.setContents) }}</p>
              <template v-else><SetContentsFields v-model:box="box" v-model:instructions="instructions" />
                <p class="span field-hint">Count only sets with these contents into this position.</p></template>
              <p v-if="!stock.setContentsSupported" class="span warning">Update the server to record this set’s box and instructions.</p>
            </template>
            <div v-if="needsReconfirmation && currentItem" class="span reconfirmation">
              <p>Received at catalog revision {{ line?.catalogRevision }}. Current revision {{ currentItem.revision }} · {{ label(currentItem.id) }}.</p>
              <label v-if="currentItem.integrationEligible"><input type="checkbox" :checked="confirmedRevision === currentItem.revision"
                @change="confirmedRevision = ($event.target as HTMLInputElement).checked ? currentItem.revision : null" />
                I checked the physical item against catalog revision {{ currentItem.revision }}.</label>
            </div>
            <label class="span">Destination bin<select :value="target" required @change="chooseManualBin(($event.target as HTMLSelectElement).value)"><option disabled value="">Choose bin</option>
              <option v-for="l in bins.destinations.value" :key="l.id" :value="l.id">{{ l.code }} · {{ l.name }}{{ lock.suffix(l.id) }}</option></select></label>
            <label>Confirm bin code<input v-model="scanned" required autocomplete="off" spellcheck="false" maxlength="48" /></label>
            <label>Count placed<input v-model="moved" type="number" inputmode="numeric" min="1" :max="line?.intakeQuantity" required /></label>
            <div class="span ranked-putaway">
              <p v-if="putawayRecommendationCount && verifiedIdentity" class="field-hint">
                Suggestions for {{ putawayRecommendationCount }} {{ putawayRecommendationCount === 1 ? 'unit' : 'units' }}.
                <template v-if="!moved && putawayRecommendationCount > 1">Enter a smaller count to split this delivery.</template>
              </p>
              <button v-if="putawayRecommendationCount && verifiedIdentity" type="button" :disabled="!enabled || stale || ranking.busy.value"
                @click="refreshSuggestions">Refresh suggestions</button>
              <p v-if="ranking.busy.value" role="status" class="field-hint">Checking active bins…</p>
              <p v-if="ranking.error.value" role="status" class="warning">{{ ranking.error.value }}</p>
              <RankedBinCards :rows="ranking.rows.value" :selected="target" :scope="[workspaceId, deliveryId, currentItem?.id, currentItem?.revision, moved].join('/')"
                :disabled="!bins.confirmed.value"
                :lock-status="lock.lockStatus" @choose="chooseSuggestedBin" />
              <p v-if="ranking.page.value && !ranking.rows.value.length" class="field-hint">No available bins match this item and quantity.</p>
            </div>
          </fieldset>
          <p class="field-hint">Read the physical bin label and count the units placed. Unconfirmed units stay in {{ line?.catalogId ? 'intake' : 'quarantine' }}.</p>
          <StoragePlacementStatus :placement="placement" />
          <p v-if="target && bins.confirmed.value" :class="tooFull?'warning':'field-hint'" role="status">{{ capacityPreview(targetRow,Math.max(0,Number(moved || 0))) }}</p>
          <p v-if="lock.error.value" class="warning" role="status">Could not check bin locks. {{ lock.error.value }}
            <button type="button" @click="lock.refresh()">Retry bin locks</button></p>
          <p v-if="lock.description.value" :class="lock.blocked.value ? 'warning' : 'field-hint'" role="status">{{ lock.description.value }}</p>
          <p v-if="target && bins.rows.value.get(target)?.archived" class="warning">The selected destination is archived. Choose an active bin.</p>
          <p v-if="bins.confirmed.value && !bins.destinations.value.length" class="field-hint">Register a bin in <a href="#locations">Locations</a> first.</p>
          <p v-if="!eligible.length || (line?.catalogId && !currentItem?.integrationEligible)" class="field-hint">Putaway needs an eligible item with verified identity, condition and source rights. Check the <a href="#catalog">Catalog</a>.</p>
          <button class="primary" :disabled="!enabled || stale || !moved || !putawayRecommendationCount || tooFull || !lock.allowed.value || !placement.allowed.value || !scanned.trim() || !verifiedIdentity || (placingSet && !stock.setContentsSupported) || (!bins.confirmed.value || !bins.destinations.value.length || (!!target && !bins.isActive(target)) || bins.pending(scanned))">Confirm putaway</button>
        </template>
      </template>
      <template v-else>
        <h3>Prepare an unpublished offer</h3>
        <p v-if="!itemsToOffer.length" class="field-hint">No eligible unbacked stock is available from this purchase.</p>
        <template v-else>
          <fieldset class="fields" :disabled="!enabled || stale">
            <label class="span">Offer item<select v-model="offerItem" required><option disabled value="">Choose eligible stock</option>
              <option v-for="c in itemsToOffer" :key="c.id" :value="c.id">{{ label(c.id) }}</option></select></label>
            <label v-if="offerIdentity?.itemType === 'set'" class="span">Set contents for this offer<select v-model="offerConfiguration" required>
              <option disabled value="">Choose the contents offered to the buyer</option>
              <option v-for="[key, contents] in configurations" :key="key" :value="key">{{ contentLabel(contents) }}</option>
            </select></label>
            <fieldset v-if="descriptions.length > 1" class="span buyer-choices">
              <legend>Buyer description for this offer</legend>
              <label v-for="description in descriptions" :key="description">
                <input type="radio" name="buyer-description" :value="description" required
                  :checked="descriptionChoice === description" @change="descriptionChoice = description" />
                <span v-if="description">{{ description }}</span><em v-else>No buyer description</em>
              </label>
            </fieldset>
            <p v-else-if="offeredDescription" class="span buyer-description"><strong>Buyer description</strong> · {{ offeredDescription }}</p>
            <p v-if="excludedOther" class="span field-hint">Other purchases with different buyer descriptions are excluded.</p>
            <label>Selling currency<input v-model="sellingCurrency" pattern="[A-Za-z]{3}" maxlength="3" required
              aria-describedby="selling-currency-hint" autocapitalize="characters" spellcheck="false" @change="sellingCurrency = priceCurrency" /></label>
            <label>Manual unit price{{ priceCurrency ? ' (' + priceCurrency + ')' : '' }}<input v-model="price" required inputmode="decimal" /></label>
            <p id="selling-currency-hint" class="span field-hint">Use a three-letter currency code. Changing the currency clears the price.</p>
          </fieldset>
          <fieldset v-if="positions.length" class="backing-list" :disabled="!enabled || stale"><legend>Back from these positions</legend>
            <label v-for="p in positions" :key="p.id"><span><strong>{{ p.locationCode }}</strong> · {{ p.delivery }}<small>{{ p.freeToBackQuantity }} units available to back</small>
              <small v-if="includeOther">Whole delivery cost {{ receiptCost(p.itemCostMinor,purchase.currency,p.itemCostPrecision) }}{{ p.itemCostMinor === null ? ' ('+purchase.currency+')' : '' }}</small>
              <small v-if="p.duplicateLabel">Position {{ p.id }}</small></span>
              <input v-model="quantities[p.id]" type="number" inputmode="numeric" min="0" :max="p.freeToBackQuantity" :aria-label="'Back units from ' + p.locationCode + ' · ' + p.delivery + (p.duplicateLabel ? ' · Position ' + p.id : '')" /></label>
          </fieldset>
          <template v-if="offerItem && (otherSources.length || includeOther)">
            <button type="button" :aria-expanded="includeOther" :disabled="!enabled || stale"
              @click="includeOther ? resetOther() : includeOther = true">{{ includeOther ? 'Remove other purchases' : 'Include stock from other purchases' }}</button>
            <template v-if="includeOther">
              <p v-if="otherStale" role="status" class="warning">A contributing purchase changed. Review its current stock before using it.
                <button type="button" @click="resetOther()">Review contributing purchases</button></p>
              <fieldset v-for="source in otherSources" :key="source.purchase.id" class="backing-list" :disabled="!enabled || stale || otherStale">
                <legend>{{ source.purchase.reference }}</legend>
                <label v-for="p in source.positions" :key="p.id"><span><strong>{{ p.locationCode }}</strong> · {{ p.delivery }}
                  <small>{{ p.freeToBackQuantity }} units available to back</small>
                  <small>Whole delivery cost {{ receiptCost(p.itemCostMinor,source.purchase.currency,p.itemCostPrecision) }}{{ p.itemCostMinor === null ? ' ('+source.purchase.currency+')' : '' }}</small>
                  <small v-if="p.duplicateLabel">Position {{ p.id }}</small></span>
                  <input type="number" inputmode="numeric" min="0" :max="p.freeToBackQuantity" :value="otherQuantities[p.id] ?? ''"
                    :aria-label="'Back units from ' + source.purchase.reference + ' · ' + p.locationCode + ' · ' + p.delivery + (p.duplicateLabel ? ' · Position ' + p.id : '')"
                    @input="setOther(source.purchase,p.id,($event.target as HTMLInputElement).value)" /></label>
              </fieldset>
            </template>
          </template>
          <p v-if="offerItem && !extraUnits" class="preview" aria-live="polite">{{ backed }} {{ backed === 1 ? 'unit' : 'units' }} of backing · {{ withheld }} eligible {{ withheld === 1 ? 'unit' : 'units' }} withheld</p>
          <p v-if="extraUnits" class="preview" aria-live="polite">{{ backed + extraUnits }} units across {{ extraBacking.length + 1 }} purchases · {{ backed }} from {{ purchase.reference }}</p>
          <p class="field-hint">This internal offer keeps the physical stock in its bins. Published quantity is zero.</p>
          <button class="primary" :disabled="!enabled || stale || otherStale || !backed || backed > canBack">Save unpublished offer</button>
        </template>
      </template>
      <p v-if="issue" role="alert" class="warning">{{ issue }}</p>
    </form>
  </section>
</template>
<style scoped>
.repairs { display: flex; flex-wrap: wrap; gap: 6px 12px; margin: 0; padding: 0 17px 14px }
.repairs a { color: #355340; text-underline-offset: 2px }
.buyer-choices { min-width: 0; margin: 0; padding: 0; border: 0 }
.buyer-choices label { grid-template-columns: auto minmax(0,1fr); gap: 8px; padding-block: 6px; color: var(--ink) }
.buyer-choices input[type=radio] { width: 16px; min-height: 16px; margin: 2px 0 }
.buyer-choices span, .buyer-description { white-space: pre-wrap; overflow-wrap: anywhere }
.buyer-description { margin: 0; font-size: 13px }
.receipt-status { padding: 0 17px 14px; overflow-wrap: anywhere }
.receipt-progress { margin: 0; overflow-wrap: anywhere; font-size: .95rem }
.ranked-putaway { display: grid; gap: .45rem; min-width: 0 }
.ranked-putaway:empty { display: none }
.ranked-putaway > button { justify-self: start }
</style>
