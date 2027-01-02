<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { ContractFailure, emptyId, explain, read, readWithCapabilities } from './api'
import { checkFinishedParcels, checkFinishedSources, sameFinishedSources } from './fulfillmentOrders'
import FinishedFulfillmentSource from './FinishedFulfillmentSource.vue'
import type { components } from './schema'
import * as valid from './validators.cjs'
import { time } from './presentation'
import { useFulfillmentCommand } from './useFulfillmentCommand'
import ShipmentReview from './ShipmentReview.vue'
import FulfillmentPending from './FulfillmentPending.vue'
import IssuedDocumentPrint from './IssuedDocumentPrint.vue'
import OpeningHandoff from './OpeningHandoff.vue'

type Schema = components['schemas']
type Shipping = Schema['FulfillmentShippingPage']
const props = defineProps<{ workspaceId: string; actor: string; orderId: string; csrf: string; connected: boolean; enabled: boolean; refreshKey: number }>()
const emit = defineEmits<{ failure: [unknown] }>()
const journal = useFulfillmentCommand(props)
const { busy, submit, pending, storageError } = journal
const route = 'fulfillment/orders/' + props.orderId + '/'
const page = shallowRef<Shipping>()
const dispatch = shallowRef<Schema['FulfillmentDispatchPage']>()
const refunds = shallowRef<Schema['FulfillmentRefundPage']>()
const documents = ref<Shipping['documents']>([])
const cursor = ref<string | null>()
const parcelId = ref('')
const activeParcels = computed(() => page.value?.parcels.filter(p => !p.handoffEventId && p.packedQuantity > 0) ?? [])
const parcel = computed(() => activeParcels.value.find(p => p.id === parcelId.value))
const postageCapability = 'X-BrickVault-Finished-Postage'
const finishedPostageSupported = ref(false)
type Pack = Schema['FinishedPostagePack']
function packEvidence(row: Schema['FinishedFulfillmentSource']): Pack {
  return {packId:row.packId!, positionId:row.positionId, eventId:row.eventId, bindingId:row.bindingId}
}
function finishedPacks(shipping: Shipping, parcel: string): Pack[] {
  return (shipping.finished ?? []).filter(row => row.parcelId === parcel).map(packEvidence)
    .sort((a,b) => a.packId.localeCompare(b.packId))
}
function packKey(rows: Pack[]) {
  return rows.map(row => [row.packId, row.positionId, row.eventId, row.bindingId].join('/')).sort().join(',')
}
const selectedPacks = computed(() => page.value && parcel.value ? finishedPacks(page.value, parcel.value.id) : [])
const containsFinished = computed(() => selectedPacks.value.length > 0)
function finishedReview(shipping: Shipping, id: string) {
  return shipping.finished?.some(row => row.parcelId === id && (row.review || !row.reserved || row.inspectionRequired))
}
const reviewParcel = computed(() => !!page.value && !!parcel.value && finishedReview(page.value, parcel.value.id))
const revision = ref(0)
const loading = ref(false)
const moreBusy = ref(false)
let snapshotVersion = 0
const error = ref('')
const notice = ref('')
const ready = computed(() => props.enabled && !!page.value && !busy.value && !loading.value && !moreBusy.value && !pending.value && !storageError.value)
const paper = ref('Letter')
const carrier = ref(''), service = ref(''), purchase = ref(''), cost = ref(''), currency = ref('USD'), tracking = ref('')
const file = shallowRef<File>()
const upload = ref<HTMLInputElement>()
const checked = ref(false)
type PostageRecord = Shipping['documents'][number]
const selectedPostage = shallowRef<PostageRecord>()
const confirmation = shallowRef<{ page: Shipping; parcelId: string; packs: Pack[] }>()
watch(checked, value => {
  confirmation.value = value && page.value && parcel.value
    ? { page: page.value, parcelId: parcel.value.id, packs: selectedPacks.value }
    : undefined
}, { flush: 'sync' })
watch([carrier, service, purchase, cost, currency, tracking, file, selectedPostage], () => { checked.value = false }, { flush: 'sync' })
function historicalParcel(record: PostageRecord) {
  const current = page.value
  if (current?.missingOpeningClaim || current?.protectedOpening) return true
  if (!current || !record.parcelId) return false
  if (record.packVersion !== current.parcels.find(p => p.id === record.parcelId)?.packVersion) return true
  if (record.kind === 'postage' && packKey(record.finishedPacks ?? []) !== packKey(finishedPacks(current, record.parcelId))) return true
  if (finishedReview(current, record.parcelId)) return true
  if (current.openingStock || current.finished?.some(row => row.parcelId === record.parcelId))
    return !current.shippingEligible || record.orderRevision !== current.revision ||
      record.addressReviewId !== current.addressReviewId || !activeParcels.value.some(p => p.id === record.parcelId)
  return false
}
const previousPostage = computed(() => {
  const rows = documents.value.filter(d => d.postageId && d.parcelId === parcelId.value)
  const selected = selectedPostage.value
  if (selected?.parcelId === parcelId.value && !rows.some(d => d.postageId === selected.postageId)) rows.push(selected)
  return rows.filter((d, i) => rows.findIndex(row => row.postageId === d.postageId) === i)
})
const existing = computed({
  get: () => selectedPostage.value?.postageId ?? '',
  set: (id: string) => {
    selectedPostage.value = previousPostage.value.find(d => d.postageId === id)
    checked.value = false
  }
})
let selectAfterSave = false
function resetPostage() {
  selectedPostage.value = documents.value.find(d => d.parcelId === parcelId.value && d.postageId &&
    (!(d.finishedPacks || containsFinished.value) || !historicalParcel(d)))
  checked.value = false; carrier.value = ''; service.value = ''; purchase.value = ''; cost.value = ''; currency.value = 'USD'
  tracking.value = ''; file.value = undefined
  if (upload.value) upload.value.value = ''
}
watch([parcelId, () => page.value?.revision, () => parcel.value?.packVersion, () => page.value?.addressReviewId, () => packKey(selectedPacks.value)], resetPostage)
function failure(e: unknown) { error.value = explain(e); emit('failure', e) }
function checkPacks(rows: Pack[]) {
  for (const key of ['packId', 'positionId', 'eventId', 'bindingId'] as const) {
    const ids = new Set(rows.map(row => row[key].toLowerCase()))
    if (ids.has(emptyId) || ids.size !== rows.length) throw new ContractFailure()
  }
}
function checkShipping(shipping: Shipping, supportsPostage: boolean) {
  const sources = shipping.finished ?? [], lots = checkFinishedSources(sources)
  checkFinishedParcels(sources, shipping.parcels)
  checkPacks(sources.filter(row => row.packId).map(packEvidence))
  for (const document of shipping.documents) {
    if (!document.finishedPacks) continue
    if (!supportsPostage || document.kind !== 'postage' || !document.parcelId || !document.postageId) throw new ContractFailure()
    checkPacks(document.finishedPacks)
  }
  const positions = new Set(sources.map(row => row.positionId))
  if (shipping.orderId !== props.orderId || shipping.pickLines.some(line => lots.has(line.lotId) || positions.has(line.positionId)))
    throw new ContractFailure()
}
watch([() => props.connected, () => props.refreshKey, revision], async (_, __, cleanup) => {
  ++snapshotVersion
  moreBusy.value = false
  if (!props.connected) { loading.value = false; return }
  let active = true
  cleanup(() => { active = false })
  loading.value = true; error.value = ''; checked.value = false
  try {
    const headers = { 'X-Workspace-Id': props.workspaceId }
    const [response, steps, returns] = await Promise.all([
      readWithCapabilities(route + 'shipping', valid.FulfillmentShippingPage, { headers }),
      read(route + 'dispatch', valid.FulfillmentDispatchPage, { headers }),
      read(route + 'refunds', valid.FulfillmentRefundPage, { headers })
    ])
    if (!active) return
    const shipping = response.value, supportsPostage = response.supports(postageCapability)
    checkShipping(shipping, supportsPostage)
    finishedPostageSupported.value = supportsPostage
    page.value = shipping; dispatch.value = steps; refunds.value = returns
    documents.value = shipping.documents; cursor.value = shipping.nextBefore
    if (!activeParcels.value.some(p => p.id === parcelId.value)) parcelId.value = activeParcels.value[0]?.id ?? ''
    if (selectAfterSave) { resetPostage(); selectAfterSave = false }
  } catch(e) { if (active) { page.value = undefined; failure(e) } }
  finally { if (active) loading.value = false }
}, { immediate: true })
// A receipt item can change a mixed parcel without changing the finished
// reservations or order revision. Do not combine two manifest snapshots.
function sameShippingBasis(left: Shipping, right: Shipping) {
  if (left.revision !== right.revision || left.addressState !== right.addressState ||
      left.addressReviewId !== right.addressReviewId || left.shippingEligible !== right.shippingEligible ||
      left.openingStock !== right.openingStock || left.openingVersion !== right.openingVersion ||
      left.protectedOpening !== right.protectedOpening || left.missingOpeningClaim !== right.missingOpeningClaim ||
      left.pickBasis !== right.pickBasis || left.parcels.length !== right.parcels.length ||
      !sameFinishedSources(left.finished ?? [], right.finished ?? [])) return false
  const manifest = new Map(right.parcels.map(parcel => [parcel.id, parcel]))
  return manifest.size === right.parcels.length && left.parcels.every(parcel => {
    const current = manifest.get(parcel.id)
    return current && parcel.packVersion === current.packVersion && parcel.packedQuantity === current.packedQuantity &&
      parcel.label === current.label && parcel.toteCode === current.toteCode && parcel.handoffEventId === current.handoffEventId
  })
}
async function more() {
  if (!page.value || !cursor.value || moreBusy.value || loading.value || !props.connected) return
  const from = cursor.value, snapshot = page.value, version = snapshotVersion
  const current = () => version === snapshotVersion && snapshot === page.value && from === cursor.value
  moreBusy.value = true
  try {
    const response = await readWithCapabilities(route + 'shipping?before=' + from, valid.FulfillmentShippingPage, { headers: { 'X-Workspace-Id': props.workspaceId } })
    if (!current()) return
    const next = response.value, supported = response.supports(postageCapability)
    if (supported !== finishedPostageSupported.value) throw new ContractFailure()
    checkShipping(next, supported)
    if (!sameShippingBasis(snapshot, next)) {
      page.value = undefined
      ++revision.value
      return
    }
    documents.value.push(...next.documents); cursor.value = next.nextBefore
  } catch(e) {
    if (current()) {
      page.value = undefined
      cursor.value = undefined
      failure(e)
    }
  } finally {
    if (version === snapshotVersion) moreBusy.value = false
  }
}
async function save(path: string, kind: string, body: object) {
  if (!ready.value) return
  error.value = ''; notice.value = ''
  try {
    await submit('fulfillment/' + path, 'fulfillment-' + kind, body)
    notice.value = kind === 'opening-handoff' ? 'Carrier handoff recorded for order ' + props.orderId + '.'
      : 'Saved to order ' + props.orderId + '.'
    if (kind === 'postage') selectAfterSave = true
    revision.value++
  } catch(e) { failure(e) }
}
function basis() {
  return { orderId: props.orderId, expectedRevision: page.value!.revision, parcelId: parcel.value?.id,
    expectedPackVersion: parcel.value?.packVersion, expectedAddressReviewId: page.value!.addressReviewId }
}
function issue(kind: 'pick'|'packing') {
  if (kind === 'packing' && (!page.value?.shippingEligible || !parcel.value || reviewParcel.value)) return
  const b = basis()
  return save('documents', 'document', { ...b, kind, format: paper.value, parcelId: kind === 'pick' ? null : b.parcelId,
    expectedPackVersion: kind === 'pick' ? null : b.expectedPackVersion, expectedPickBasis: kind === 'pick' ? page.value!.pickBasis : null })
}
function chooseFile(event: Event) { file.value = (event.target as HTMLInputElement).files?.[0] }
function pdfBytes(selected: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result).split(',')[1])
    reader.onerror = () => reject(new Error('Could not read the selected label.'))
    reader.readAsDataURL(selected)
  })
}
const preparing = ref(false)
async function postage() {
  const witness = confirmation.value
  if (!witness || witness.page !== page.value || witness.parcelId !== parcelId.value || !parcel.value ||
      !props.connected || !ready.value || preparing.value || !page.value?.shippingEligible || !page.value.destination ||
      page.value.missingOpeningClaim || page.value.protectedOpening || reviewParcel.value ||
      (containsFinished.value && (!finishedPostageSupported.value || page.value.openingStock))) return
  preparing.value = true
  const b = basis()
  try {
    if (file.value && file.value.size > 8388608) { error.value = 'Choose a PDF label of 8 MiB or less.'; return }
    const evidence = existing.value ? { existingPostageId: existing.value } : { carrier: carrier.value.trim(), service: service.value.trim(),
      purchaseReference: purchase.value.trim(), actualCost: Number(cost.value), currency: currency.value.trim(), trackingNumber: tracking.value.trim(),
      labelPdf: file.value ? await pdfBytes(file.value) : null }
    if (confirmation.value === witness && witness.page === page.value && witness.parcelId === parcelId.value && props.connected)
      await save('postage','postage',{ ...b, ...evidence, destinationConfirmed: true,
        ...(witness.packs.length ? { finishedPacks: witness.packs } : {}) })
  } catch(e) { failure(e) } finally { preparing.value = false }
}
function confirmed(commandId: string) {
  notice.value = 'Verified saved request ' + commandId + '.'
  revision.value++
}
</script>
<template>
  <div class="shipping">
    <nav aria-label="Order workflow"><a :href="'#fulfillment/' + orderId">Order details</a> · <a :href="'#fulfillment/' + orderId + '/custody'">Pick and pack</a></nav>
    <p v-if="loading" role="status">Reading shipment records…</p>
    <p v-if="notice" class="message" role="status">{{ notice }}</p>
    <p v-if="error" class="warning" role="alert">{{ error }} <button @click="revision++">Refresh</button></p>
    <FulfillmentPending :journal="journal" :enabled="enabled" @confirmed="confirmed" @failure="failure" />
    <template v-if="page">
      <p v-if="page.openingStock" class="message">Opening stock rehearsal · Use fictional tracking, postage and carrier evidence only. Shipment updates go only to the configured simulator.</p>
      <section class="panel" aria-label="Print documents"><h2>Print documents</h2>
        <p v-if="page.protectedOpening" class="warning" role="status">Opening stock is reserved. Shipping is on hold. Keep the pieces in their bin.</p>
        <p v-else-if="page.missingOpeningClaim" class="warning" role="status">Shipping is on hold. This order includes an opening lot without a matching reservation. Review the order and confirm which pieces are reserved before picking or shipping.</p>
        <div v-else class="print-options"><label>Paper size<select v-model="paper"><option>Letter</option><option>A4</option></select></label>
        <label v-if="activeParcels.length">Packed parcel<select v-model="parcelId"><option v-for="p in activeParcels" :key="p.id" :value="p.id">{{ p.label }} · {{ p.packedQuantity }} packed</option></select></label>
        </div><div v-if="!page.missingOpeningClaim && !page.protectedOpening" class="print-actions">
          <button v-if="page.pickLines.length" :disabled="!ready || (page.openingStock && !page.shippingEligible)" @click="issue('pick')">Issue pick list</button>
          <button v-if="parcel" :disabled="!ready || !page.shippingEligible || reviewParcel" @click="issue('packing')">Issue packing slip</button>
        </div>
        <p v-if="reviewParcel" class="warning">Resolve the finished item review before issuing a packing slip.</p>
        <p v-if="page.openingStock && !page.shippingEligible" class="warning">Only saved copies are available. Check the current order and any carrier receipts before further work.</p>
        <p v-else-if="page.finished && page.pickLines.length">The pick list covers {{ page.openingStock ? 'opening stock' : 'receipt stock' }}. Review the finished items separately.</p>
        <p v-else-if="page.finished && !page.missingOpeningClaim && !page.protectedOpening">There are no pick-list lines. Review the finished items below.</p>
        <p v-else-if="!page.missingOpeningClaim && !page.protectedOpening && !page.pickLines.length">No pieces remain on this order’s pick list.</p>
      </section>
      <section v-if="page.finished" class="panel" aria-label="Finished items for this shipment">
        <h2>Finished items for this shipment</h2>
        <article v-for="source in page.finished" :key="source.inventoryId">
          <h3>Lot {{ source.inventoryId }}</h3>
          <FinishedFulfillmentSource :source="source" />
        </article>
        <a :href="'#order-discovery/' + orderId + '/customer-demand'">Review buyer demand and shortfalls</a>
      </section>
      <section v-if="parcel" class="panel" aria-label="Postage and tracking"><h2>Postage and tracking</h2>
        <p v-if="containsFinished && !reviewParcel && page.shippingEligible && !page.openingStock">
          After verifying postage, <a :href="'#fulfillment/' + orderId + '/custody'">review this parcel for carrier handoff in custody</a>.
        </p>
        <p v-if="containsFinished && (!finishedPostageSupported || page.openingStock)" class="warning">Recording postage for finished items is unavailable for this parcel.</p>
        <p v-else-if="reviewParcel" class="warning">Review the finished buyer reservation before recording postage.</p>
        <p v-else-if="!page.shippingEligible || !page.destination || page.missingOpeningClaim || page.protectedOpening" class="warning">Review the order before recording postage.</p>
        <form v-else @submit.prevent="postage">
          <fieldset class="postage-fields" :disabled="!ready || preparing || !connected"><legend>Parcel {{ parcel.label }}</legend>
            <ul v-if="containsFinished" class="wide" aria-label="Finished units in this parcel">
              <li v-for="unit in page.finished?.filter(row => row.parcelId === parcel?.id)" :key="unit.packId">
                <a :href="'#inventory/finished/' + unit.positionId">{{ unit.catalog?.name || 'Finished item' }}</a> / Lot {{ unit.inventoryId }}
              </li>
            </ul>
            <address class="wide">{{ page.destination.recipient }}<br>{{ page.destination.full }}<br>{{ page.destination.countryCode }}</address>
            <label v-if="previousPostage.length" class="wide">Postage record<select v-model="existing"><option value="">Enter a separate purchase</option>
              <option v-for="d in previousPostage" :key="d.id" :value="d.postageId!">Reuse {{ d.carrier }} · {{ d.purchaseReference }}</option></select></label>
            <p v-if="selectedPostage && historicalParcel(selectedPostage)" class="warning wide">This purchase was recorded before a change. Verify the original label and service against the current parcel and address before reusing it.</p>
            <template v-if="!existing"><label>Carrier<input v-model="carrier" required maxlength="100"></label><label>Service<input v-model="service" required maxlength="120"></label>
              <label>Purchase reference<input v-model="purchase" required maxlength="160"></label><label>Tracking number<input v-model="tracking" required maxlength="150"></label>
              <label>Actual postage<input v-model="cost" required inputmode="decimal" pattern="[0-9]{1,9}(\.[0-9]{1,4})?"></label>
              <label>Currency<input v-model="currency" required maxlength="3" pattern="[A-Z]{3}"></label>
              <label class="wide">Carrier label PDF (optional)<input ref="upload" type="file" accept="application/pdf" @change="chooseFile"></label></template>
            <label class="wide check"><input type="checkbox" v-model="checked" required> {{ containsFinished ? 'I checked the finished units in this parcel and matched its label to the destination above.' : 'I checked this parcel and the label against the destination above.' }}</label>
            <button class="primary" :disabled="!checked">{{ existing ? 'Confirm existing postage' : 'Record purchased postage' }}</button>
          </fieldset>
        </form>
      </section>
      <OpeningHandoff v-if="page.openingStock" :page="page" :parcel-id="parcelId"
        :disabled="!ready || preparing || !!error || !connected" @confirm="save('opening-handoffs', 'opening-handoff', $event)" />
      <section class="panel" aria-label="Issued documents"><h2>Issued documents</h2><p v-if="!documents.length">No documents issued.</p>
        <p v-if="!connected" role="status">Reconnect to reopen or download a saved document.</p>
        <ul class="documents"><li v-for="d in documents" :key="d.id"><strong>{{ { pick:'Pick list', packing:'Packing slip', postage:'Postage record' }[d.kind] ?? d.kind }}</strong> · {{ d.format }} · revision {{ d.orderRevision }}
          <span v-if="d.parcelId"> · {{ page.parcels.find(p => p.id === d.parcelId)?.label }}</span>
          <span v-if="page.openingStock && d.kind === 'pick'" class="warning">Saved snapshot. Check current quantities in <a :href="'#fulfillment/' + orderId + '/custody'">Pick and pack</a> before moving pieces.</span>
          <span v-if="historicalParcel(d)" class="warning">Historical copy only. Check the current order, address and parcel.</span>
          <small class="issued">{{ time(d.issuedAt) }}</small>
          <div v-if="d.trackingNumber">{{ d.carrier }} · {{ d.trackingNumber }} · {{ d.currency }} {{ d.actualCost }} · {{ d.purchaseReference }}</div>
          <IssuedDocumentPrint :workspace-id="workspaceId" :actor="actor" :order-id="orderId" :document-id="d.id"
            view="print" :connected="connected && !loading" @failure="emit('failure',$event)" />
          <IssuedDocumentPrint v-if="d.labelAvailable" :workspace-id="workspaceId" :actor="actor" :order-id="orderId" :document-id="d.id"
            view="label" :connected="connected && !loading" @failure="emit('failure',$event)" /></li></ul>
        <button v-if="cursor" :disabled="moreBusy" @click="more">Earlier documents</button>
      </section>
      <ShipmentReview v-if="dispatch && refunds" :opening-stock="page.openingStock" :opening-parcels="page.openingParcels" :dispatch="dispatch" :refunds="refunds" :enabled="ready" :revision="page.revision" :order-id="orderId" @save="save" />
    </template>
  </div>
</template>
<style scoped>
.shipping{display:grid;gap:1rem}.panel{padding:1rem}h2{margin-top:0}form,fieldset{display:grid;gap:.7rem}
fieldset{border:0;padding:0}legend{font-weight:600;margin-bottom:.5rem}label{display:grid;gap:.25rem;max-width:32rem}
.check{display:flex;align-items:center;gap:.6rem}button{width:fit-content;margin:.3rem 0}address{white-space:pre-line;font-style:normal}li{padding:.45rem 0;overflow-wrap:anywhere}
.shipping a{color:#24573b;text-underline-offset:.15em}.print-options,.print-actions{display:flex;flex-wrap:wrap;gap:.8rem}
.print-options{margin:.75rem 0}.print-options label{flex:1 1 12rem;max-width:20rem}
.postage-fields{grid-template-columns:repeat(2,minmax(0,1fr));max-width:60rem;gap:1rem}
.postage-fields label{max-width:none}.postage-fields .wide{grid-column:1/-1}.postage-fields .check{justify-content:flex-start}
.check input[type=checkbox]{width:1.05rem;height:1.05rem;min-height:0;flex:0 0 1.05rem;margin:0}
.documents .warning{display:block;width:fit-content;max-width:100%;margin:.4rem 0;padding:.35rem .65rem}
.documents{padding:0;list-style:none}.documents li+li{border-top:1px solid var(--line)}.issued{display:block;color:var(--muted)}
@media(max-width:650px){.postage-fields{grid-template-columns:1fr}.print-options{display:grid}.print-options label{max-width:none}}
</style>
