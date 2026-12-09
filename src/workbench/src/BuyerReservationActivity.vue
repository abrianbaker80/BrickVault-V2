<script setup lang="ts">
import { ContractFailure, type BuyerHistory } from './api'
import { time } from './presentation'
import { usePositionPage, type PositionReadState } from './usePositionPage'

const props = defineProps<{ first: BuyerHistory; asOf: string; state: PositionReadState;
  read: (after: string) => Promise<BuyerHistory | undefined>; sellerBacking?: number }>()
const emit = defineEmits<{ failure: [reason: unknown] }>()
const { page, confirmed, requested, loading, error, heading, retry, attempt } = usePositionPage(props, async after => {
  const history = after ? await props.read(after) : props.first
  if (!history) throw new ContractFailure()
  return { ...history, complete: true }
}, reason => emit('failure', reason))
const signed = (value: number) => value > 0 ? '+' + value : String(value)
</script>
<template>
  <section class="buyer-activity" aria-label="Buyer reservation history">
    <h3 ref="heading" tabindex="-1">Buyer reservation history</h3>
    <p v-if="sellerBacking !== undefined">{{ sellerBacking + first.convertedOfferQuantity }} units of offer backing here before current buyer conversions.
      {{ first.convertedOfferQuantity }} converted to buyer reservations. {{ sellerBacking }} still backing the offer.</p>
    <p>{{ first.reservedQuantity }} currently reserved for buyers.</p>
    <p v-if="loading" role="status">Reading buyer reservation changes…</p>
    <p v-if="error" role="alert">{{ error }} <button ref="retry" :disabled="state !== 'ready'" @click="attempt++">Retry buyer history</button></p>
    <ol v-if="page" aria-label="Buyer reservation changes, newest first">
      <li v-for="change in page.changes" :key="change.eventId + '/' + change.offerId">
        <strong>Order {{ change.orderId }} · Lot {{ change.inventoryId }}</strong>
        <time :datetime="change.recordedAt">{{ time(change.recordedAt) }}</time>
        <p>{{ signed(change.reservedDelta) }} buyer reserved · {{ signed(change.offerBackingDelta) }} offer backed</p>
        <a :href="'#order-discovery/' + change.orderId + '/revisions/' + change.revision">View order {{ change.orderId }} revision {{ change.revision }}</a>
        <a v-if="change.sourceLineRevision !== null" :href="'#order-discovery/' + change.orderId + '/revisions/' + change.sourceLineRevision + '/lots/' + change.inventoryId">View lot {{ change.inventoryId }} in revision {{ change.sourceLineRevision }}</a>
        <small>Demand event {{ change.eventId }}</small>
      </li>
    </ol>
    <nav v-if="page && (confirmed.length > 1 || page.nextAfter)" aria-label="Buyer history pages">
      <button :disabled="loading || state !== 'ready' || confirmed.length === 1" @click="requested = confirmed.slice(0,-1)">Newer buyer changes</button>
      <button :disabled="loading || state !== 'ready' || !page.nextAfter" @click="page.nextAfter && (requested = [...confirmed,page.nextAfter])">Older buyer changes</button>
    </nav>
  </section>
</template>
<style scoped>
.buyer-activity { margin-block: 1rem; overflow-wrap: anywhere }
ol { padding-inline-start: 1.5rem }
li { margin-block: .75rem }
li a { display: block; width: fit-content }
time, small { display: block; color: var(--muted) }
p { margin-block: .4rem }
</style>
