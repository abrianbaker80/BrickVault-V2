<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { explain } from './api'
import { time } from './presentation'
import { money } from './receiving'
import { actionLabels, readOrder, sameFinishedSources, type FinishedSource, type OrderDetail } from './fulfillmentOrders'
import { balanceStates, custodyActions, custodyPath, finishedInParcel, handoffHold, matchesFinishedSources, readCustody,
  type Custody, type CustodyCommand, type CustodyTarget, type FinishedAction, type Parcel } from './fulfillmentCustody'
import FulfillmentPending from './FulfillmentPending.vue'
import FulfillmentCustodyForm from './FulfillmentCustodyForm.vue'
import OpeningPicks from './OpeningPicks.vue'
import FinishedFulfillmentSource from './FinishedFulfillmentSource.vue'
import FinishedOrderShares from './FinishedOrderShares.vue'
import FinishedPickForm from './FinishedPickForm.vue'
import FinishedShipmentReturn from './FinishedShipmentReturn.vue'
import { contentLabel } from './setContents'
import { ownershipReason } from './lotOwnership'
import type { components } from './schema'
import { useFulfillmentCommand } from './useFulfillmentCommand'

const props = defineProps<{ orderId: string; workspaceId: string; csrf: string; connected: boolean; enabled: boolean; refreshKey: number }>()
const emit = defineEmits<{ failure: [unknown] }>()
const page = shallowRef<Custody>(), detail = shallowRef<OrderDetail>(), selected = shallowRef<CustodyTarget>()
const shippedBuilds = computed(() => page.value?.parcels.some(p => p.shippedBuilds?.length))
const finishedSelection = shallowRef<{source: FinishedSource; action: FinishedAction}>()
const loading = ref(false), error = ref(''), message = ref(''), refresh = ref(0)
const conditionNames: Record<string,string> = { N:'New', U:'Used', damaged:'Damaged', unverified:'Unable to verify' }
const restockStates: Record<string, string> = {
  'awaiting-read': 'Awaiting marketplace check', 'read-unverified': 'Check unverified',
  missing: 'Listing missing', 'review-listing': 'Review listing', 'observed-zero': 'Zero observed'
}
const journal = useFulfillmentCommand(props)
const { submit, pending, busy, storageError } = journal
const canWrite = computed(() => props.connected && props.enabled && !error.value && !loading.value && !busy.value && !storageError.value && !pending.value)
const canPickPack = computed(() => page.value?.current && !page.value.missingOpeningClaim && !page.value.protectedOpening && !page.value.opening && !detail.value?.order.pickup &&
  ['PENDING','UPDATED','PROCESSING','READY','PAID'].includes(page.value.providerStatus))
const route = computed(() => '#fulfillment/' + props.orderId)
// A concurrent scan can change custody without changing the order revision.
const custodyAction = computed(() => {
  const opening = page.value?.opening
  if (!opening?.sources.length) return detail.value?.order.nextAction ?? ''
  const { sources, parcels } = opening
  if (opening.shipmentAction === 'opening-dispatch-review') return opening.shipmentAction
  if (sources.every(s => s.shipped > 0 && !s.reserved))
    return opening.shipmentAction ?? 'opening-reconcile'
  if (sources.every(s => s.status === 'ready')) {
    if (sources.some(s => !s.countShortageOpen && s.pickable)) return 'opening-pick'
    if (sources.some(s => s.inTote)) return 'opening-pack'
    if (!sources.some(s => s.packed) && sources.some(s => s.reserved && s.countShortageOpen)) return 'opening-count-review'
    return parcels.some(p => !p.handoffId && p.quantity && p.documentId && p.trackingNumber)
      ? 'opening-handoff' : 'opening-packed'
  }
  if (sources.some(s => s.packed)) return 'opening-unpack'
  return sources.some(s => s.inTote) ? 'opening-inspect' : 'opening-review'
})
const totalRemaining = computed(() => page.value?.sources.reduce((total, row) => total+row.quantity,0) ?? 0)
const finishedLines = computed(() => detail.value?.lines.filter(line => line.finished) ?? [])
const sharesPack = ref<string>()
const returnPack = ref<string>()
const selecting = computed(() => !!selected.value || !!finishedSelection.value || !!returnPack.value)
watch([page, detail, selecting, loading, busy, pending, () => props.connected, () => props.refreshKey,
  () => props.orderId, () => props.workspaceId], () => { sharesPack.value = undefined }, { flush: 'sync' })
function canAdvanceFinished(source: FinishedSource) {
  return !!source.catalog && source.reserved && !source.review && !source.inspectionRequired && canPickPack.value
}

function openHandoff(parcel: Parcel) {
  if (!page.value || !canWrite.value || !canPickPack.value || selecting.value || handoffHold(page.value, parcel)) return
  selected.value = { action: 'handoff', parcel, finished: finishedInParcel(page.value, parcel) }
}

watch([() => props.workspaceId, () => props.orderId], () => {
  page.value = undefined
  detail.value = undefined
  selected.value = undefined
  finishedSelection.value = undefined
  returnPack.value = undefined
  message.value = ''
}, { immediate:true })
watch([() => props.workspaceId, () => props.orderId, () => props.connected, () => props.refreshKey, refresh], async (_, __, clean) => {
  // A return proof and its physical scan belong to a single custody snapshot.
  if (returnPack.value) {
    returnPack.value = undefined
    message.value = 'Custody refreshed. Review the parcel before receiving a return.'
  }
  if (!props.connected) { loading.value = false; return }
  let active = true
  clean(() => { active = false })
  loading.value = true
  error.value = ''
  try {
    const [result, order] = await Promise.all([readCustody(props.workspaceId, props.orderId),readOrder(props.workspaceId, props.orderId)])
    if (!active) return
    if (order.order.revision !== result.orderRevision || !!order.protection !== !!result.protectedOpening ||
        !matchesFinishedSources(order, result)) {
      page.value = undefined
      detail.value = undefined
      selected.value = undefined
      finishedSelection.value = undefined
      error.value = 'The order and custody records disagree. Refresh custody to verify the current reservations.'
      return
    }
    const target = selected.value
    if (target && 'source' in target && result.finished?.some(row => row.inventoryId === target.source.inventoryId))
      selected.value = undefined
    if (target?.action === 'handoff') {
      const parcel = result.parcels.find(row => row.id === target.parcel.id)
      if (!parcel || parcel.handoffEventId || handoffHold(result, parcel) ||
          !sameFinishedSources(target.finished, finishedInParcel(result, parcel))) {
        selected.value = undefined
        message.value = 'Parcel details changed. Review current custody before recording carrier handoff.'
      }
    }
    page.value = result
    detail.value = order
  } catch (e) {
    if (active) {
      page.value = undefined
      detail.value = undefined
      selected.value = undefined
      finishedSelection.value = undefined
      error.value = explain(e)
      emit('failure',e)
    }
  } finally { if (active) loading.value = false }
}, { immediate:true })

async function save(command: CustodyCommand) {
  if (!canWrite.value) return
  if (command.action === 'finished-return') {
    const current = page.value
    const parcel = current?.parcels.find(row => row.id === command.parcelId)
    const unit = parcel?.shippedBuilds?.find(row => row.packId === returnPack.value)
    if (!current?.finishedReturns || !parcel || !unit || unit.returned ||
        command.expectedOrderRevision !== current.orderRevision || command.expectedVersion !== current.version ||
        command.finishedPackId !== unit.packId || command.finishedEventId !== unit.handoffId ||
        command.parcelLabel !== parcel.label || command.inventoryId !== unit.inventoryId ||
        command.positionId !== unit.positionId || command.itemNumber !== unit.itemNumber ||
        command.colorId !== unit.colorId || command.trackingNumber !== unit.trackingNumber) return
  }
  if (command.action === 'handoff') {
    const target = selected.value
    const current = page.value
    const parcel = current?.parcels.find(row => row.id === command.parcelId)
    if (!current || !parcel || target?.action !== 'handoff' || target.parcel.id !== parcel.id || parcel.handoffEventId ||
        !canPickPack.value || handoffHold(current, parcel) || command.expectedOrderRevision !== current.orderRevision ||
        command.expectedVersion !== current.version || command.expectedPackVersion !== parcel.packVersion ||
        !parcel.handoffLabels?.some(label => label.documentId === command.postageDocumentId) ||
        !sameFinishedSources(target.finished, finishedInParcel(current, parcel))) return
  }
  try {
    const saved = await submit(custodyPath(props.orderId)+'/commands','fulfillment-custody',command)
    message.value = (command.action === 'finished-return' ? 'Received into quarantine. Receipt ' : 'Custody recorded. Receipt ') + saved.commandId
    selected.value = undefined
    finishedSelection.value = undefined
  } catch (e) {
    if (command.action === 'handoff') selected.value = undefined
    finishedSelection.value = undefined
    message.value=explain(e)
    emit('failure',e)
  }
  finally { returnPack.value = undefined; ++refresh.value }
}
async function saveOpening(command: Omit<components['schemas']['OpeningPickCommand'], 'commandId'>) {
  if (!canWrite.value || !page.value?.opening) return
  try {
    const saved = await submit('fulfillment/opening-picks', 'fulfillment-opening-pick', command)
    message.value = command.action === 'pick' ? 'Pick recorded. The pieces remain reserved.' : 'Return inspected. The pieces remain reserved.'
    message.value += ' Receipt ' + saved.commandId
  } catch (e) { message.value = explain(e); emit('failure', e) }
  finally { ++refresh.value }
}

async function saveParcel(command: Omit<components['schemas']['OpeningPackCommand'], 'commandId'>) {
  if (!canWrite.value || !page.value?.opening) return
  try {
    const saved = await submit('fulfillment/opening-packs', 'fulfillment-opening-pack', command)
    message.value = command.action === 'pack' ? 'Packed and still reserved.' : 'Returned to the tote and still reserved.'
    message.value += ' Receipt ' + saved.commandId
  } catch (e) { message.value = explain(e); emit('failure', e) }
  finally { ++refresh.value }
}

function confirmed(id: string) {
  message.value = 'Saved receipt confirmed. ' + id
  returnPack.value = undefined
  selected.value = undefined
  finishedSelection.value = undefined
  ++refresh.value
}
</script>

<template>
  <div class="custody">
    <div class="links"><a :href="route">Order {{ orderId }}</a><a :href="route+'/shipping'">Documents and shipping</a></div>
    <p v-if="loading" role="status">Reading custody…</p>
    <p v-if="error" role="alert" class="warning">{{ error }} <button @click="++refresh">Refresh custody</button></p>
    <p v-if="message" role="status" class="message">{{ message }}</p>
    <FulfillmentPending :journal="journal" :enabled="enabled && !loading" @confirmed="confirmed" @failure="emit('failure',$event)" />
    <template v-if="page && detail">
      <section class="panel" aria-label="Order custody">
        <header class="panel-head"><h2>Order {{ orderId }} custody</h2><span>{{ page.providerStatus }}</span></header>
        <div class="body">
          <strong>{{ actionLabels[custodyAction] ?? custodyAction }}</strong>
          <p v-if="page.opening">Order revision {{ page.orderRevision }} · Opening custody version {{ page.opening.version }}</p>
          <p v-else-if="detail.protection">{{ detail.protection.quantity }} reserved in bin {{ detail.protection.binCode }} · Order revision {{ page.orderRevision }}</p>
          <p v-else-if="page.finished">Order revision {{ page.orderRevision }} · Custody version {{ page.version }}
            <span v-if="page.sources.length"> · {{ totalRemaining }} reserved in receipt bins</span></p>
          <p v-else>{{ totalRemaining }} reserved in bins · Order revision {{ page.orderRevision }} · Custody version {{ page.version }}</p>
          <p v-if="detail.order.pickup" class="warning">Local pickup requires operator review.</p>
          <p v-if="page.protectedOpening" class="warning" role="status">Opening stock is reserved. Keep the pieces in their bin. Picking, packing and carrier handoff are on hold.</p>
          <p v-else-if="page.missingOpeningClaim" class="warning" role="status">Picking, packing and carrier handoff are on hold. This order includes an opening lot without a matching reservation. Review the order before moving any pieces.</p>
          <p v-else-if="!page.current" class="warning">Review the current order contents and buyer reservations before picking or packing.</p>
        </div>
      </section>
      <section v-if="page.finished" class="panel" aria-label="Finished item reservations">
        <header class="panel-head"><h2>Finished item reservations</h2>
          <a :href="'#order-discovery/' + orderId + '/customer-demand'">Review buyer demand</a></header>
        <article v-for="line in finishedLines" :key="line.inventoryId" class="body">
          <h3>{{ line.finished?.catalog?.itemNumber || line.itemNumber || 'Historical lot' }} · Lot {{ line.inventoryId }}</h3>
          <p>{{ line.quantity }} ordered · {{ line.shortfall }} unbacked</p>
          <FinishedFulfillmentSource v-if="line.finished" :source="line.finished" />
          <p v-if="['finished_pack_required', 'finished_handoff_required', 'finished_restore_required'].includes(line.reason ?? '')">{{ ownershipReason(line.reason ?? '') }}</p>
          <div v-if="!selecting && canWrite && connected && line.finished?.packId && canAdvanceFinished(line.finished) &&
              line.currencyCode && line.unitPrice != null">
            <button type="button" :aria-expanded="sharesPack === line.finished.packId"
              @click="sharesPack = sharesPack === line.finished.packId ? undefined : line.finished.packId">
              {{ sharesPack === line.finished.packId ? 'Hide sale by purchase' : 'Review sale by purchase' }}
            </button>
            <FinishedOrderShares v-if="sharesPack === line.finished.packId" :key="line.finished.packId"
              :workspace-id="workspaceId" :order-id="orderId" :order-revision="page.orderRevision" :custody-version="page.version"
              :source="line.finished" :price="line.unitPrice" :currency="line.currencyCode" />
          </div>
          <div v-if="!selecting && line.finished?.catalog && line.finished.reserved" class="buttons">
            <button v-if="line.finished.packId" :disabled="!canWrite" @click="finishedSelection={source:line.finished, action:'finished-unpack'}">Unpack finished item</button>
            <template v-else-if="line.finished.pickId">
              <button v-if="canAdvanceFinished(line.finished)" :disabled="!canWrite" @click="finishedSelection={source:line.finished, action:'finished-pack'}">Pack finished item</button>
              <button :disabled="!canWrite" @click="finishedSelection={source:line.finished, action:'finished-restore'}">Inspect and return finished item</button>
            </template>
            <button v-else-if="canAdvanceFinished(line.finished)" :disabled="!canWrite" @click="finishedSelection={source:line.finished, action:'finished-pick'}">Pick finished item</button>
          </div>
        </article>
      </section>
      <FinishedPickForm v-if="finishedSelection && !pending" :source="finishedSelection.source" :action="finishedSelection.action" :page="page"
        :workspace-id="workspaceId" :connected="connected"
        :disabled="!canWrite || (['finished-pick','finished-pack'].includes(finishedSelection.action) && !canAdvanceFinished(finishedSelection.source))"
        @cancel="finishedSelection=undefined" @confirm="save" />
      <OpeningPicks v-if="page.opening" :page="page.opening" :disabled="!canWrite || selecting" @confirm="saveOpening" @parcel="saveParcel" />
      <FulfillmentCustodyForm v-if="selected && !pending" :key="selected.action" :page="page" :target="selected" :disabled="!canWrite || (selected.action === 'handoff' && !canPickPack)"
        @cancel="selected=undefined" @confirm="save" />
      <section v-if="!page.protectedOpening && ((!page.opening && !page.finished) || page.sources.length)" class="panel" aria-label="Pick by bin">
        <header class="panel-head"><h2>{{ page.finished ? 'Pick receipt units by bin' : 'Pick by bin' }}</h2><span>{{ totalRemaining }} remaining</span></header>
        <p v-if="!page.sources.length" class="empty">No remaining bin reservations.</p>
        <article class="body" v-for="s in page.sources" :key="s.inventoryId+'.'+s.positionId">
          <h3>{{ s.binCode }} · {{ s.itemName }}</h3>
          <p>Lot {{ s.inventoryId }} · Item {{ s.itemNumber }} · Color {{ s.colorId }} · {{ s.condition==='N' ? 'New' : 'Used' }}</p>
          <p v-if="s.variantDetails">{{ s.variantDetails }}</p>
          <p>{{ s.quantity }} reserved in this bin<span v-if="s.shortQuantity" class="warning"> · {{ s.shortQuantity }} reported short</span>
            · <a :href="'#inventory/lot/'+s.deliveryId">Receipt layer</a></p>
          <div v-if="!selecting" class="buttons">
            <button :disabled="!canWrite || !canPickPack" @click="selected={action:'pick',source:s}">Pick units</button>
            <button :disabled="!canWrite || !canPickPack || s.quantity<=s.shortQuantity" @click="selected={action:'short',source:s}">Report short pick</button>
            <button :disabled="!canWrite || !canPickPack" @click="selected={action:'substitution',source:s}">Propose substitution</button>
          </div>
        </article>
      </section>
      <section v-if="(!page.opening && !page.protectedOpening) || page.balances.length" class="panel" aria-label="Stock custody and handoff">
        <header class="panel-head"><h2>Stock custody and handoff</h2></header>
        <p v-if="!page.balances.length && shippedBuilds" class="empty">See Parcels for shipped builds and their returns.</p>
        <p v-else-if="!page.balances.length && !page.finished?.some(source => source.pickId)" class="empty">No units in totes, parcels or recovery.</p>
        <p v-else-if="!page.balances.length" class="empty">Picked finished units are shown under Finished item reservations.</p>
        <article class="body" v-for="b in page.balances" :key="[b.pickId,b.state,b.parcelId].join('.')">
          <h3>{{ balanceStates[b.state] ?? b.state }} · {{ b.quantity }} {{ b.itemName }}</h3>
          <p>Tote {{ b.toteCode }} · Bin {{ b.binCode }}<template v-if="b.parcelLabel"> · Parcel {{ b.parcelLabel }}</template></p>
          <p>Lot {{ b.inventoryId }} · Item {{ b.itemNumber }} · Color {{ b.colorId }} · {{ b.condition==='N' ? 'New' : 'Used' }}
            · <a :href="'#inventory/lot/'+b.deliveryId">Receipt layer</a></p>
          <p v-if="b.variantDetails">{{ b.variantDetails }}</p>
          <div v-if="!selecting" class="buttons">
            <button v-if="b.state==='picked'" :disabled="!canWrite || !canPickPack" @click="selected={action:'pack',balance:b}">Verify and pack</button>
            <button v-if="b.state==='recovery' || (['picked','packed'].includes(b.state) && page.amendments.some(a=>a.inventoryId===b.inventoryId && a.excessQuantity>0))"
              :disabled="!canWrite" @click="selected={action:'recover',balance:b}">Recover amended or canceled stock</button>
            <button v-if="b.state==='shipped'" :disabled="!canWrite" @click="selected={action:'return',balance:b}">Receive return</button>
            <button v-if="b.state==='quarantine'" :disabled="!canWrite" @click="selected={action:'inspect',balance:b}">Inspect returned stock</button>
          </div>
        </article>
      </section>
      <section v-if="(!page.opening && !page.protectedOpening) || page.parcels.length" class="panel" aria-label="Parcels">
        <header class="panel-head"><h2>Parcels</h2></header>
        <p v-if="!page.parcels.length" class="empty">No parcels recorded.</p>
        <article class="body" v-for="p in page.parcels" :key="p.id">
          <h3>{{ p.label }} · {{ p.handoffEventId ? 'Handed to carrier' : 'On hand' }}</h3>
          <p>Tote {{ p.toteCode }} · {{ p.packedQuantity }} {{ p.handoffEventId ? 'on the handoff manifest' : 'packed on hand' }} · Pack version {{ p.packVersion }}</p>
          <ul v-if="p.shippedBuilds" class="rows" aria-label="Finished items shipped">
            <li v-for="unit in p.shippedBuilds" :key="unit.packId">
              <strong>{{ unit.itemNumber }} · {{ unit.itemName }}</strong>
              <p v-if="unit.colorId != null">Color ID {{ unit.colorId }}</p>
              <p>{{ conditionNames[unit.condition] }}<span v-if="unit.variantDetails"> · {{ unit.variantDetails }}</span></p>
              <p>Lot {{ unit.inventoryId }} · Tracking {{ unit.trackingNumber }}</p>
              <details>
                <summary>Shipment details</summary>
                <p>Order revision {{ unit.orderRevision }} · {{ unit.handedAt.slice(0, 10) }} UTC</p>
                <p>Finished position {{ unit.positionId }}</p>
                <p>Pack {{ unit.packId }}</p>
              </details>
              <div v-if="unit.returned" class="return-record">
                <strong>{{ unit.returned.reviewRequired ? 'In quarantine · Inspection required' : 'Returned · Inspection recorded' }}</strong>
                <p>Received <time :datetime="unit.returned.receivedAt">{{ time(unit.returned.receivedAt) }}</time>
                  in <a :href="'#locations/' + unit.returned.locationId">{{ unit.returned.binCode }}</a></p>
                <p>Received condition · {{ conditionNames[unit.returned.condition] }}
                  <template v-if="unit.returned.observedContents"> · {{ contentLabel(unit.returned.observedContents) }}</template></p>
                <p>Reason · {{ unit.returned.reason }}</p>
                <p>Evidence · {{ unit.returned.evidence }}</p>
                <p>Marketplace restock review · {{ restockStates[unit.returned.restockReview] ?? unit.returned.restockReview }}</p>
                <p>Receiving the item does not issue a refund or relist it.</p>
                <div class="buttons">
                  <a :href="'#inventory/finished/' + unit.positionId">Open finished item inspections</a>
                  <a :href="route + '/shipping'">Review refunds</a>
                </div>
              </div>
              <template v-else-if="page.finishedReturns && !pending">
                <FinishedShipmentReturn v-if="returnPack === unit.packId" :page="page" :parcel="p" :unit="unit"
                  :disabled="!canWrite" @cancel="returnPack = undefined" @confirm="save" />
                <div v-else-if="!selecting" class="buttons">
                  <button :disabled="!canWrite" @click="returnPack = unit.packId">Receive finished return</button>
                </div>
              </template>
            </li>
          </ul>
          <div class="buttons"><a :href="route+'/shipping'">Shipping documents and postage</a>
            <p v-if="handoffHold(page, p)" class="warning">{{ handoffHold(page, p) }}</p>
            <button v-else-if="!page.opening && !p.handoffEventId && p.packedQuantity && !selecting" :disabled="!canWrite || !canPickPack"
              @click="openHandoff(p)">Record carrier handoff</button></div>
        </article>
      </section>
      <section v-if="!page.opening || page.costs.length" class="panel" aria-label="Item cost movements">
        <header class="panel-head"><h2>Item cost movements</h2></header>
        <p v-if="shippedBuilds" class="body">For finished builds, open <a href="#financials">Profitability</a> and choose the handoff date.
          Match the pack ID in Shipment details to the order’s cost evidence.</p>
        <p v-else-if="!page.costs.length" class="empty">No receipt costs have moved through handoff or return.</p>
        <ul v-if="page.costs.length" class="body rows"><li v-for="c in page.costs" :key="c.eventId+'.'+c.pickId">
          {{ c.action }} · {{ c.quantity }} units · {{ money(c.itemCostMinor,c.currency) }} · <a :href="'#inventory/lot/'+c.deliveryId">Receipt layer</a>
        </li></ul>
      </section>
      <section v-if="page.restockReviews.length" class="panel" aria-label="Marketplace restock reviews">
        <header class="panel-head"><h2>Marketplace restock reviews</h2></header>
        <article v-for="review in page.restockReviews" :key="review.requestId" class="body">
          <h3>Lot {{ review.inventoryId }} · {{ review.state.replaceAll('-',' ') }}</h3>
          <p>{{ review.cause === 'physical-return' ? 'Physically received return' : 'Reduced order quantity' }} · Order revision {{ review.orderRevision }}</p>
          <p>{{ review.observedQuantity ?? 'Unknown' }} observed on the marketplace · {{ review.backedQuantity }} backed locally</p>
          <p v-if="review.observedAt"><time :datetime="review.observedAt">{{ time(review.observedAt) }}</time> · {{ review.remoteScope }}</p>
          <a :href="'#observations/reconciliation/'+review.observationId">Review targeted inventory observation</a>
        </article>
      </section>
      <section v-if="!page.opening || page.events.length" class="panel" aria-label="Custody history">
        <header class="panel-head"><h2>Custody history</h2></header>
        <p v-if="!page.events.length" class="empty">No custody actions recorded.</p>
        <ol v-else class="body rows"><li v-for="event in page.events" :key="event.id">
          <strong>{{ custodyActions[event.action as keyof typeof custodyActions] ?? event.action }}</strong>
          · <time :datetime="event.recordedAt">{{ time(event.recordedAt) }}</time> · Order revision {{ event.orderRevision }} · Custody version {{ event.version }}
          <p v-if="event.action === 'finished-restore' && event.binCode">Restored to bin
            <a v-if="event.destinationLocationId" :href="'#locations/' + event.destinationLocationId">{{ event.binCode }}</a>
            <strong v-else>{{ event.binCode }}</strong></p>
          <template v-if="event.finishedReviewId">
            <p>Returned under buyer protection for inspection. A clean inspection and current order evidence are required to release the reservation.
              <a v-if="event.positionId" :href="'#inventory/finished/' + event.positionId">Open finished item inspections</a></p>
            <p v-if="event.finishedObservedContents">Observed set contents: {{ contentLabel(event.finishedObservedContents) }}</p>
            <small>Inspection receipt {{ event.finishedReviewId }}</small>
          </template>
          <p v-if="event.observedCondition">Observed condition · {{ conditionNames[event.observedCondition] }}</p>
          <p v-if="event.reason">{{ event.reason }}</p><p v-if="event.evidence">{{ event.evidence }}</p>
        </li></ol>
      </section>
    </template>
  </div>
</template>

<style scoped>
.return-record{border-inline-start:2px solid var(--muted);padding-inline-start:.75rem;margin-top:.75rem}
.custody{display:grid;gap:16px;overflow-wrap:anywhere}.links,.buttons{display:flex;gap:12px;flex-wrap:wrap;align-items:center}
.body,.empty{padding:14px 16px}.body p+p,.body .buttons,.body>button,summary+form{margin-top:8px}.body h3{font-size:1em;margin:0 0 5px}article+article,.rows li+li{border-top:1px solid var(--line)}
.rows{list-style:none;margin:0}.rows li{padding:8px 0}.body details{margin-top:12px}.body label{display:grid;gap:4px}.body form{display:grid;gap:8px;max-width:32rem}
</style>
