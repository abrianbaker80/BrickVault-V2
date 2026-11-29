<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { api, ApiFailure, explain, type Catalog, type OfferTargetPreview, type Purchase } from './api'
import { samePool } from './pooledOffers'
import { itemLabel, legacyPriceCompatible, recordedOfferPrice } from './receiving'
import { contentKey, contentLabel } from './setContents'

const props = defineProps<{
  offer: Purchase['offers'][number]; purchaseId: string; purchases: Map<string, Purchase>
  catalog: Catalog[]; workspaceId: string; ready: boolean
}>()
const emit = defineEmits<{ close: []; failure: [reason: unknown]; refresh: [] }>()
const dialog = ref<HTMLDialogElement>()
const destination = ref<OfferTargetPreview['destination']>('public')
const quantity = ref('')
const result = shallowRef<OfferTargetPreview>()
const busy = ref(false)
const feedback = ref('')
const refreshNeeded = ref(false)
let generation = 0

const item = computed(() => props.catalog.find(row => row.id === props.offer.catalogId))
const pool = computed(() => props.offer.pool ?? {
  originPurchaseId: props.purchaseId,
  totalBackedQuantity: props.offer.backedQuantity,
  sources: [{ purchaseId: props.purchaseId, backedQuantity: props.offer.backedQuantity, backing: props.offer.backing }]
})
const activePurchaseCount = computed(() => pool.value.sources.filter(source => source.backedQuantity > 0).length)
const units = computed(() => {
  const n = Number(quantity.value)
  return /^\d+$/.test(quantity.value) && Number.isSafeInteger(n) && n <= 2147483647 ? n : null
})
const priceVerified = computed(() => props.offer.priceScaleVerified === true || legacyPriceCompatible(props.offer.currency))
const messages: Record<OfferTargetPreview['reasons'][number], string> = {
  unverified_offer_origin: 'The original offer record needs verification.',
  catalog_changed: 'The catalog identity has changed since this offer was prepared.',
  catalog_ineligible: 'The catalog item is ineligible for listing.',
  set_contents_unverified: 'Inspect the original box and printed instructions before listing this set.',
  set_contents_mismatch: 'The recorded set contents differ from the offer.',
  price_unverified: 'Verify the original selling price and currency.',
  stock_shortage_open: 'A contributing position has an unresolved stock shortage.',
  backing_inconsistent: 'The backing needs to be checked against the physical positions.',
  quantity_exceeds_backing: 'The requested quantity exceeds the units backing this offer.'
}

function invalidate() {
  ++generation
  result.value = undefined
  busy.value = false
  feedback.value = ''
  refreshNeeded.value = false
}
// Routine background reads replace objects. Only changes to this offer's reviewed
// facts invalidate its result, including the revision of an emptied contribution.
const reviewedFacts = computed(() => JSON.stringify([
  props.workspaceId, props.purchaseId, props.offer.id, props.offer.catalogId, props.offer.catalogRevision,
  props.offer.currency, props.offer.unitPriceMinor, priceVerified.value, contentKey(props.offer.setContents),
  item.value?.revision, item.value?.integrationEligible, pool.value,
  pool.value.sources.map(source => props.purchases.get(source.purchaseId)?.revision)
]))
watch([destination, quantity], () => { if (!refreshNeeded.value) invalidate() }, { flush: 'sync' })
watch([reviewedFacts, () => props.ready], () => {
  const hadPreview = !!result.value || busy.value
  invalidate()
  if (hadPreview) feedback.value = 'The receiving records changed. Calculate again with the current backing.'
}, { flush: 'sync' })

function matchesReceiving(preview: OfferTargetPreview) {
  const offer = props.offer
  if (preview.requestedQuantity > 0 && preview.publicQuantity !== null &&
      (!priceVerified.value || !offer.backingCurrent || !item.value?.integrationEligible ||
       (item.value.itemType === 'set' && !offer.setContents))) return false
  return preview.catalogId === offer.catalogId && preview.catalogRevision === offer.catalogRevision &&
    preview.currentCatalogRevision === item.value?.revision && preview.currency === offer.currency &&
    preview.unitPriceMinor === offer.unitPriceMinor && preview.priceVerified === priceVerified.value &&
    contentKey(preview.setContents) === contentKey(offer.setContents) && samePool(pool.value, preview) &&
    preview.sources.every(source => props.purchases.get(source.purchaseId)?.revision === source.purchaseRevision)
}
async function calculate() {
  if (!props.ready || units.value === null || busy.value || refreshNeeded.value) return
  invalidate()
  const request = generation
  busy.value = true
  try {
    const preview = await api.offerTargetPreview(props.workspaceId, props.offer.id, destination.value, units.value)
    if (request !== generation) return
    if (!matchesReceiving(preview)) {
      feedback.value = 'The preview differs from the receiving records on screen. Refresh before calculating again.'
      refreshNeeded.value = true
      return
    }
    result.value = preview
  } catch (reason) {
    if (request !== generation) return
    if (reason instanceof ApiFailure && reason.detail?.code === 'workspace_mismatch') {
      feedback.value = 'The signed-in workspace changed. Refresh receiving before calculating again.'
      refreshNeeded.value = true
    } else if (reason instanceof ApiFailure && reason.status === 404) {
      feedback.value = 'The server could not find a preview for this offer. Refresh receiving to check its availability.'
      refreshNeeded.value = true
    } else feedback.value = explain(reason)
    emit('failure', reason)
  } finally {
    if (request === generation) busy.value = false
  }
}
onMounted(() => dialog.value?.showModal())
onBeforeUnmount(() => { ++generation })
function close() {
  invalidate()
  dialog.value?.close()
  emit('close')
}
</script>
<template>
  <dialog ref="dialog" aria-labelledby="offer-preview-heading" @cancel.prevent="close">
    <header class="panel-head">
      <h2 id="offer-preview-heading">Preview listing quantities</h2>
      <button type="button" class="close" aria-label="Close listing preview" @click="close">×</button>
    </header>
    <form class="form-body offer-preview" @submit.prevent="calculate">
      <div class="preview-item">
        <strong>{{ itemLabel(catalog, offer.catalogId, offer.catalogRevision) }}</strong>
        <p v-if="offer.setContents || item?.itemType === 'set'">{{ contentLabel(offer.setContents) }}</p>
        <p>{{ recordedOfferPrice(offer) }}</p>
      </div>
      <p><strong>{{ pool.totalBackedQuantity }} backed</strong><template v-if="activePurchaseCount"> across {{ activePurchaseCount }} {{ activePurchaseCount === 1 ? 'purchase' : 'purchases' }}</template>.</p>
      <fieldset class="fields" :disabled="!ready">
        <label>Listing destination
          <select v-model="destination"><option value="public">Public listing</option><option value="stockroom">BrickLink stockroom</option></select>
        </label>
        <label>Quantity to preview
          <input v-model="quantity" inputmode="numeric" pattern="[0-9]+" required aria-describedby="offer-quantity-help" />
        </label>
        <p id="offer-quantity-help" class="span field-hint">Enter 0 to withhold every unit. This preview keeps the offer unpublished.</p>
      </fieldset>
      <p v-if="quantity && units === null" class="warning" role="status">Enter a whole quantity from 0 to 2147483647.</p>
      <p v-if="!ready" class="warning" role="status">A complete, connected receiving view is required to preview this offer.</p>
      <p v-else-if="feedback" class="warning" role="status">{{ feedback }}</p>
      <div class="actions">
        <button v-if="refreshNeeded || !ready" type="button" @click="emit('refresh')">Refresh receiving</button>
        <button class="primary" :disabled="!ready || busy || refreshNeeded || units === null">{{ busy ? 'Calculating…' : 'Calculate preview' }}</button>
      </div>
      <section v-if="result" aria-label="Listing preview result" aria-live="polite">
        <h3>{{ result.publicQuantity === null ? 'Proposed target blocked' : 'Proposed quantities' }}</h3>
        <dl v-if="result.publicQuantity !== null" class="details finance-details">
          <dt>Public listing</dt><dd>{{ result.publicQuantity }}</dd>
          <dt>BrickLink stockroom</dt><dd>{{ result.stockroomQuantity }}</dd>
          <dt>Backed units withheld locally</dt><dd>{{ result.withheldQuantity }}</dd>
        </dl>
        <ul v-if="result.reasons.length" class="preview-reasons">
          <li v-for="reason in result.reasons" :key="reason">{{ messages[reason] }}</li>
        </ul>
        <p class="field-hint">BrickLink quantity has never been observed for this draft.</p>
      </section>
    </form>
  </dialog>
</template>
<style scoped>
.offer-preview p, .offer-preview h3 { margin: 0 }
.preview-item { display: grid; gap: 4px; overflow-wrap: anywhere }
.preview-item p { font-size: 14px }
.offer-preview section { display: grid; gap: 10px }
.offer-preview .details { margin: 0; padding: 12px 0 0 }
.preview-reasons { margin: 0; padding-inline-start: 20px }
</style>
