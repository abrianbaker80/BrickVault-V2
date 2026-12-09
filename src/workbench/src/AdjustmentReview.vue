<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { api, ApiFailure, explain, requiresFreshCount } from './api'
import { countReceiptLink, lossCaseLink } from './countLinks'
import { time } from './presentation'
import { receiptCost, recordedOfferPrice } from './receiving'

const props = defineProps<{ bin: string; position: string; caseId: string; witnessId: string; asOf: string; connected: boolean; countReady: boolean }>()
const emit = defineEmits<{ failure: [reason: unknown]; refreshCount: []; beginCount: [] }>()
const expanded = ref(false)
const page = shallowRef<Awaited<ReturnType<typeof api.adjustmentReview>>>()
const displayed = shallowRef<string[]>([''])
const requested = shallowRef<string[]>([''])
const retry = ref(0)
const loading = ref(false)
const error = ref('')
const partial = ref(false)
const recountRequired = ref(false)
const stalePage = ref(false)
const awaitingWitness = ref('')
const offersHeading = ref<HTMLElement>()
const showingConfirmed = computed(() => page.value?.latestObservation.id === props.witnessId && !awaitingWitness.value)
const reservationShortfall = computed(() => {
  const review = page.value
  if (!review || !review.buyerReservedQuantity) return review?.protectedProjectShortfall
  if (review.quarantineBlocksLoss) return null
  return Math.max(0, review.protectedProjectQuantity + (review.buyerReservedQuantity ?? 0) -
    (review.postLossLedgerQuantity - (review.quarantinedQuantity ?? 0)))
})

watch(() => [expanded.value, props.bin, props.position, props.caseId, props.witnessId, props.asOf, props.connected, requested.value, retry.value] as const,
  async ([open, bin, position, caseId, witnessId, , online, cursors], _, cleanup) => {
    let current = true
    cleanup(() => { current = false })
    loading.value = open && online
    if (!loading.value) return
    if (awaitingWitness.value === witnessId) awaitingWitness.value = ''
    if (page.value && page.value.latestObservation.id !== witnessId && cursors.length > 1) {
      requested.value = ['']
      return
    }
    error.value = ''
    stalePage.value = false
    try {
      const result = await api.adjustmentReview(bin, position, caseId, cursors.at(-1))
      if (!current) return
      partial.value = !result.complete
      if (partial.value) return
      if (result.latestObservation.id !== witnessId) {
        if (awaitingWitness.value !== result.latestObservation.id) {
          awaitingWitness.value = result.latestObservation.id
          emit('refreshCount')
        }
        return
      }
      awaitingWitness.value = ''
      const moved = displayed.value.length !== cursors.length
      recountRequired.value = false
      page.value = result
      displayed.value = cursors
      if (moved) { await nextTick(); if (current) offersHeading.value?.focus() }
    } catch (reason) {
      if (!current) return
      if (requiresFreshCount(reason)) {
        recountRequired.value = true
        partial.value = false
        awaitingWitness.value = ''
        page.value = undefined
        displayed.value = ['']
        if (requested.value.length > 1) requested.value = ['']
        return
      }
      stalePage.value = reason instanceof ApiFailure && reason.status === 409
      error.value = explain(reason)
      emit('failure', reason)
    } finally { if (current) loading.value = false }
  })
function retryRead() {
  if (awaitingWitness.value) emit('refreshCount')
  if (stalePage.value) requested.value = ['']
  ++retry.value
}
</script>
<template>
  <details class="adjustment" @toggle="expanded = ($event.target as HTMLDetailsElement).open">
    <summary>Review stock adjustment</summary>
    <section v-if="expanded" aria-label="Stock adjustment review">
      <p v-if="!connected || error" class="warning" role="status">{{ error || 'Disconnected.' }} {{ showingConfirmed ? 'Showing the last confirmed review.' : 'Review unavailable.' }}</p>
      <p v-else-if="awaitingWitness" class="warning" role="status">A newer count is available. Updating the shortage summary.</p>
      <p v-else-if="partial" class="warning" role="status">Incomplete adjustment review. {{ showingConfirmed ? 'Showing the last confirmed review.' : 'Quantities are awaiting confirmation.' }}</p>
      <p v-else-if="loading" role="status">Reading the latest count and commitments…</p>
      <button v-if="connected && (partial || error || awaitingWitness)" :disabled="loading" @click="retryRead">{{ stalePage ? 'Read current review' : 'Retry adjustment review' }}</button>
      <p v-if="recountRequired" class="warning" role="status">Stock moved after the last witnessed count. Recount this position before reviewing an adjustment.
        <button v-if="connected" type="button" :disabled="!countReady || loading || partial || !!error" @click="emit('beginCount')">Record a new witnessed count</button></p>
      <template v-if="page && showingConfirmed">
        <p><strong>{{ page.receipt.deliveryReference }} · {{ page.location.code }}</strong><small>Review read {{ time(page.asOf) }} · purchase revision {{ page.purchaseRevision }}</small></p>
        <a :href="countReceiptLink(bin, page.latestObservation.id)">Latest witnessed count</a>
        <dl class="details">
          <dt>Current ledger</dt><dd>{{ page.ledgerQuantity }}</dd>
          <dt>Latest observed count</dt><dd>{{ page.latestObservation.countedQuantity }}</dd>
          <dt>Loss under review</dt><dd>{{ page.candidateLossQuantity }}</dd>
          <dt>Remaining after proposed loss</dt><dd>{{ page.postLossLedgerQuantity }}</dd>
          <dt>Reserved for builds</dt><dd>{{ page.protectedProjectQuantity }}</dd>
          <template v-if="page.buyerReservedQuantity"><dt>Reserved for buyers</dt><dd>{{ page.buyerReservedQuantity }}</dd></template>
          <dt>Capacity for offers after loss</dt><dd>{{ page.offerCapacityAfterLoss ?? 'Pending identification of missing pieces' }}</dd>
          <dt>Currently backing offers</dt><dd>{{ page.offerBackedQuantity }}</dd>
          <dt>Whole delivery cost ({{ page.receipt.deliveryQuantity }} units)</dt>
          <dd>{{ receiptCost(page.receipt.itemCostMinor, page.receipt.currency) }}<template v-if="page.receipt.itemCostMinor === null"> ({{ page.receipt.currency }})</template></dd>
        </dl>
        <p v-if="page.quarantineBlocksLoss && page.candidateLossQuantity > 0" class="warning">{{ page.quarantinedQuantity }} quarantined in this position. Identify whether any missing pieces came from named quarantine records before reviewing commitments.</p>
        <p v-if="reservationShortfall" class="warning">{{ page.buyerReservedQuantity ? 'Buyer and build reservations' : 'Build reservations' }} exceed the proposed stock by {{ reservationShortfall }}.
          {{ page.buyerReservedQuantity ? 'Review the buyer demand and named holds.' : 'Review the named holds.' }}</p>
        <p v-if="page.minimumOfferBackingReduction" class="warning">At least {{ page.minimumOfferBackingReduction }} units of offer backing need review.</p>
        <p v-if="!page.candidateLossQuantity">The latest count supports no stock loss.</p>
        <a v-if="page.candidateLossQuantity && (page.quarantineBlocksLoss || !reservationShortfall) && countReady && connected && !loading && !error && !partial"
          :href="lossCaseLink(bin, position, caseId)">{{ page.quarantineBlocksLoss ? 'Identify missing pieces and review stock loss' : 'Choose reductions and post stock loss' }}</a>
        <h3 ref="offersHeading" tabindex="-1">Unpublished offers ({{ page.offerCount }})</h3>
        <ul v-if="page.offers.length" class="receipt-lines">
          <li v-for="offer in page.offers" :key="offer.id"><strong>{{ offer.backedQuantity }} backed by this position</strong>
            <p>{{ recordedOfferPrice(offer) }}</p><small>Offer {{ offer.id }}</small></li>
        </ul>
        <p v-else-if="!page.offerCount">No unpublished offers use this position.</p>
        <nav v-if="displayed.length > 1 || page.nextAfter" aria-label="Adjustment offer pages">
          <button :disabled="!connected || loading || displayed.length < 2 || stalePage" @click="requested = displayed.slice(0,-1)">Previous offers</button>
          <button :disabled="!connected || loading || partial || !!error || !page.nextAfter" @click="page.nextAfter && (requested = [...displayed, page.nextAfter])">More offers</button>
        </nav>
      </template>
    </section>
  </details>
</template>
<style scoped>
.adjustment section { display: grid; gap: 8px; padding: 12px 0 0; overflow-wrap: anywhere }
.adjustment summary, .adjustment button { cursor: pointer }
.adjustment small { display: block; color: var(--muted) }
.adjustment h3, .adjustment p, .adjustment dl { margin: 0 }
.adjustment nav { display: flex; gap: 8px; flex-wrap: wrap }
</style>
