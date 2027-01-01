<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { ApiFailure, explain } from './api'
import { actionLabels, addressLabels, readOrder, type OrderDetail, type AddressCommand } from './fulfillmentOrders'
import { useFulfillmentCommand } from './useFulfillmentCommand'
import FulfillmentPending from './FulfillmentPending.vue'
import OpeningDemand from './OpeningDemand.vue'
import FinishedFulfillmentSource from './FinishedFulfillmentSource.vue'
import { ownershipReason } from './lotOwnership'
import { time } from './presentation'

const props = defineProps<{ workspaceId: string; orderId: string; refreshKey: number; csrf: string; enabled: boolean }>()
const emit = defineEmits<{ failure: [unknown] }>()
const data = shallowRef<OrderDetail>()
const reading = ref(false)
const error = ref('')
const notice = ref('')
const bump = ref(0)
const cursors = ref<string[]>([])
const reviewing = ref<'approve'|'correct'>()
const recipient = ref(''), full = ref(''), country = ref(''), reason = ref('')
const journal = useFulfillmentCommand(props)
const { pending, busy:sending, storageError } = journal
const base = shallowRef<{ revision: number; reviewId: string | null }>()
const needsReview = computed(() => data.value?.order.addressState === 'missing' || data.value?.order.addressState === 'changed')
const current = computed(() => data.value && base.value && base.value.revision===data.value.order.revision &&
  base.value.reviewId === (data.value.addressReview?.commandId ?? null))
const matchedOpening = computed(() => data.value &&
  ['opening-pick', 'opening-count-review', 'opening-pack', 'opening-packed', 'opening-handoff', 'opening-dispatch', 'opening-sent', 'opening-closed', 'opening-dispatch-review'].includes(data.value.order.nextAction))
const custody = computed(() => '#fulfillment/' + props.orderId + '/custody')
const shipping = computed(() => '#fulfillment/' + props.orderId + '/shipping')

watch([() => props.workspaceId, () => props.orderId, () => props.refreshKey, cursors, bump], async (_, __, clean) => {
  let active = true
  clean(() => { active = false })
  reading.value = true
  error.value = ''
  try {
    const fresh = await readOrder(props.workspaceId, props.orderId, cursors.value.at(-1))
    if (!active) return
    data.value = fresh
  } catch (e) {
    if (active) {
      data.value = undefined
      error.value = e instanceof ApiFailure && e.status === 404 && e.detail?.code === 'fulfillment_order_missing'
        ? 'Order ' + props.orderId + ' has not been recorded in this workspace.'
        : 'Could not read order ' + props.orderId + '. ' + explain(e)
      emit('failure',e)
    }
  } finally { if (active) reading.value = false }
}, { immediate:true })

function open(action: 'approve'|'correct') {
  if (!data.value?.order.revision || pending.value || storageError.value) return
  const address = data.value.effectiveAddress ?? data.value.terms?.address
  reviewing.value = action
  recipient.value = address?.recipient ?? ''
  full.value = address?.full ?? ''
  country.value = address?.countryCode ?? ''
  reason.value = ''
  base.value = { revision: data.value.order.revision, reviewId: data.value.addressReview?.commandId ?? null }
  notice.value = ''
}
function confirmed(id: string) {
  reviewing.value = undefined
  notice.value = 'Saved receipt confirmed. ' + id
  cursors.value = []
  ++bump.value
}
async function reserve(choice: OrderDetail['reservationChoices'][number]) {
  if (!props.enabled || reading.value || error.value || sending.value || reviewing.value || storageError.value ||
      pending.value || !data.value?.reservationChoices.includes(choice)) return
  notice.value = ''
  try {
    const saved = await journal.submit('fulfillment/opening-reservations', 'fulfillment-opening-reservation', choice)
    confirmed(saved.commandId)
  } catch (failure) {
    notice.value = explain(failure)
    if (pending.value) {
      try {
        const saved = await journal.recover()
        if (saved) { confirmed(saved.commandId); return }
      } catch (recovery) { emit('failure', recovery) }
    } else emit('failure', failure)
    ++bump.value
  }
}

async function save() {
  if (sending.value || reading.value || !props.enabled || storageError.value || pending.value || !base.value ||
      !reviewing.value || !current.value || !reason.value.trim() || error.value) return
  const command: Omit<AddressCommand,'commandId'> = {
    orderId:props.orderId, revision:base.value.revision, expectedReviewId:base.value.reviewId, action:reviewing.value,
    address:reviewing.value==='correct' ? {recipient:recipient.value.trim(), full:full.value.trim(),
      countryCode:country.value.trim().toUpperCase()} : null, reason:reason.value.trim()
  }
  try {
    const receipt = await journal.submit('fulfillment/address-reviews','fulfillment-address',command)
    confirmed(receipt.commandId)
  } catch (e) {
    notice.value = explain(e)
    // A lost HTTP reply may have followed commit. Only a server receipt resolves the durable journal entry.
    if (journal.pending.value?.kind === 'fulfillment-address') {
      try {
        const receipt = await journal.recover()
        if (receipt) confirmed(receipt.commandId)
      } catch (failure) { emit('failure',failure) }
    } else emit('failure',e)
    ++bump.value
  }
}
</script>

<template>
  <div class="fulfillment-detail">
    <a href="#fulfillment">All fulfillment orders</a>
    <p v-if="reading" role="status">Reading order {{ orderId }}…</p>
    <p v-if="error" role="alert" class="warning">{{ error }} <button @click="++bump">Refresh order</button></p>
    <p v-if="notice" role="status" class="message">{{ notice }}</p>
    <FulfillmentPending :journal="journal" :enabled="enabled" @confirmed="confirmed" @failure="emit('failure',$event)" />
    <template v-if="data">
      <section class="panel" aria-label="Order overview">
        <header class="panel-head"><h2>Order {{ orderId }}</h2><span>{{ data.order.providerStatus ?? 'Awaiting intake' }}</span></header>
        <div class="body">
          <strong>{{ actionLabels[data.order.nextAction] ?? data.order.nextAction }}</strong>
          <span v-if="data.order.shortage && !data.openingDemandReviews.length"> · {{ data.order.shortage }} unbacked</span>
          <p v-if="data.order.pickup">Local pickup requires operator review.</p>
          <nav aria-label="Order workflows">
            <a :href="'#order-discovery/' + orderId">Source order revisions</a>
            <a v-if="data.order.revision" :href="custody">Picking, packing and recovery</a>
            <a v-if="data.order.revision" :href="shipping">Documents and shipping</a>
          </nav>
        </div>
      </section>
      <OpeningDemand v-if="!reading && !error && data.openingDemandReviews.length"
        :reviews="data.openingDemandReviews" :order-id="orderId" :choices="data.reservationChoices"
        :protection="data.protection" :disabled="!enabled || sending || !!reviewing || !!pending || storageError"
        @reserve="reserve" />
      <section v-if="data.order.revision" class="panel" aria-label="Shipping and payment">
        <header class="panel-head"><h2>Shipping and payment</h2><span>{{ addressLabels[data.order.addressState] }}</span></header>
        <div class="body">
          <dl class="facts">
            <div><dt>Shipping method</dt><dd>{{ data.terms?.shippingMethod ?? 'Unknown' }}</dd></div>
            <div><dt>Payment method</dt><dd>{{ data.terms?.paymentMethod ?? 'Unknown' }}</dd></div>
            <div><dt>Payment status</dt><dd>{{ data.terms?.paymentStatus ?? 'Unknown' }}</dd></div>
            <div><dt>Payment date</dt><dd>{{ data.terms?.paidAt ? time(data.terms.paidAt) : 'Unknown' }}</dd></div>
            <div><dt>Order total</dt><dd>{{ data.cost?.grandTotal ?? 'Unknown' }} {{ data.cost?.currencyCode ?? '' }}</dd></div>
            <div><dt>Shipping charged</dt><dd>{{ data.cost?.shipping ?? 'Unknown' }} {{ data.cost?.currencyCode ?? '' }}</dd></div>
          </dl>
          <div class="addresses">
            <div><h3>First recorded address</h3><p class="address">{{ data.originalAddress?.recipient || 'Recipient unknown' }}<br>{{ data.originalAddress?.full || 'Address unknown' }}<br>{{ data.originalAddress?.countryCode || 'Country unknown' }}</p></div>
            <div v-if="data.order.addressState !== 'original'"><h3>Current source address</h3><p class="address">{{ data.terms?.address.recipient || 'Recipient unknown' }}<br>{{ data.terms?.address.full || 'Address unknown' }}<br>{{ data.terms?.address.countryCode || 'Country unknown' }}</p></div>
            <div v-if="data.addressReview"><h3>Approved destination</h3><p class="address">{{ data.effectiveAddress?.recipient }}<br>{{ data.effectiveAddress?.full }}<br>{{ data.effectiveAddress?.countryCode }}</p><p>{{ data.addressReview.reason }}</p></div>
          </div>
          <p v-if="needsReview" class="warning">Review the destination before issuing shipping documents.</p>
          <div v-if="!reviewing && !pending && data.terms" class="actions">
            <button v-if="data.order.addressState === 'changed'" :disabled="!enabled || reading || storageError || !!error" @click="open('approve')">Approve current source address</button>
            <button :disabled="!enabled || reading || storageError || !!error" @click="open('correct')">Record address correction</button>
          </div>
          <form v-if="reviewing && !pending" @submit.prevent="save">
            <template v-if="reviewing==='correct'">
              <label>Recipient<input required maxlength="256" v-model="recipient" autocomplete="off"></label>
              <label>Complete address<textarea required maxlength="2048" v-model="full" rows="3" autocomplete="off"></textarea></label>
              <label>Two-letter country code<input required maxlength="2" pattern="[A-Za-z]{2}" v-model="country" autocomplete="off"></label>
            </template>
            <label>Decision reason<input required maxlength="500" v-model="reason"></label>
            <p v-if="!current" role="alert">The order or address decision has changed. Reopen the review.</p>
            <div class="actions"><button :disabled="!enabled || storageError || !current || reading || sending || !!error">Confirm address decision</button>
            <button type="button" :disabled="sending" @click="reviewing=undefined">Cancel review</button></div>
          </form>

        </div>
      </section>
      <section v-if="data.openingReservations.length" class="panel" aria-label="Opening reservations">
        <header class="panel-head"><h2>Opening reservations</h2></header>
        <div class="body">
          <p v-if="data.order.nextAction === 'opening-count-review'" class="warning">A count shortage pauses new picks. Check the affected position in Inventory. The order stays reserved.</p>
          <p v-if="!matchedOpening && !data.protection && data.openingReservations.some(row => row.reserved > 0)" class="warning">These pieces remain reserved separately. Review them before any release.</p>
          <p v-if="data.order.nextAction === 'opening-reconcile'" class="warning">All opening pieces have shipped. Check the carrier receipts before resolving the changed order.</p>
          <p v-for="row in data.openingReservations" :key="row.inventoryId">
            Lot {{ row.inventoryId }} · {{ row.reserved }} reserved · {{ row.inBin }} in bins · {{ row.inTote }} in tote · {{ row.packed }} packed
            <span v-if="row.shipped"> · {{ row.shipped }} shipped</span>
          </p>
        </div>
      </section>
      <section class="panel" aria-label="Order lines">
        <header class="panel-head"><h2>Order lines</h2><a v-if="data.order.revision" :href="'#order-discovery/'+orderId+'/customer-demand'">Buyer reservations</a></header>
        <p v-if="!data.lines.length" class="empty">{{ data.order.revision ? 'No lines in the accepted order.' : 'Awaiting accepted order contents.' }}</p>
        <article v-for="line in data.lines" :key="line.inventoryId" class="body line">
          <h3>{{ line.finished?.catalog?.itemNumber || line.itemNumber || 'Historical lot' }} · Lot {{ line.inventoryId }}</h3>
          <template v-if="line.finished">
            <p>{{ line.quantity }} ordered · {{ line.reserved }} reserved · {{ line.shortfall }} unbacked</p>
            <FinishedFulfillmentSource :source="line.finished" />
          </template>
          <p v-else-if="matchedOpening">{{ line.quantity }} ordered · {{ line.reserved }} reserved across bins, totes and parcels</p>
          <p v-else-if="data.openingDemandReviews.some(review => review.inventoryId === line.inventoryId)">{{ line.quantity }} ordered · See opening stock demand for shared coverage</p>
          <p v-else-if="data.openingReservations.length">{{ line.quantity }} ordered · {{ line.reserved }} reserved from receipts · {{ line.shortfall }} unbacked</p>
          <p v-else>{{ line.quantity }} ordered · {{ line.reserved }} reserved in bins · {{ line.shortfall }} unbacked</p>
          <p v-if="line.itemNumber || !line.finished?.catalog">Color {{ line.colorId ?? 'unknown' }} · {{ line.condition==='N' ? 'New' : line.condition==='U' ? 'Used' : 'Condition unknown' }} · {{ line.unitPrice ?? 'Unknown price' }} {{ line.currencyCode }}</p>
          <p v-if="line.itemType === 'SET'">Set completeness · {{ line.completeness==='C' ? 'Complete' : line.completeness==='B' ? 'Incomplete' : line.completeness ?? 'Unknown' }}</p>
          <p v-if="line.description">{{ line.description }}</p>
          <p v-if="line.reason" class="warning">{{ line.finished ? ownershipReason(line.reason) : line.reason.replaceAll('_',' ') }}</p>
          <ul v-if="line.sources.length"><li v-for="source in line.sources" :key="source.positionId">
            {{ source.quantity }} in <a :href="'#inventory/'+source.positionId">bin {{ source.locationCode }}</a> ·
            <a :href="'#inventory/lot/'+source.deliveryId">Receipt layer {{ source.deliveryId }}</a>
          </li></ul>
        </article>
      </section>
      <section class="panel" aria-label="Order timeline">
        <header class="panel-head"><h2>Order timeline</h2></header>
        <div class="body">
          <p v-if="!data.timeline.length">No recorded order events.</p>
          <ol><li v-for="event in data.timeline" :key="event.kind+'.'+event.id">
            <time :datetime="event.recordedAt">{{ time(event.recordedAt) }}</time> · {{ event.kind }} · {{ event.outcome }}
            <a v-if="event.kind==='intake' && event.revision" :href="'#order-discovery/'+orderId+'/revisions/'+event.revision">Revision {{ event.revision }}</a>
            <details v-if="event.address || event.reason"><summary>Event details</summary>
              <p v-if="event.address" class="address">{{ event.address.recipient }}<br>{{ event.address.full }}<br>{{ event.address.countryCode }}</p>
              <p v-if="event.reason">{{ event.reason }}</p></details>
          </li></ol>
          <div class="actions"><button v-if="cursors.length" :disabled="reading" @click="cursors=cursors.slice(0,-1)">Newer events</button>
            <button v-if="data.nextEventBefore" :disabled="reading" @click="cursors=[...cursors,data.nextEventBefore!]">Older events</button></div>
        </div>
      </section>
    </template>
  </div>
</template>
<style scoped>
.fulfillment-detail{display:grid;gap:16px;overflow-wrap:anywhere}.body{padding:12px 16px}.body :first-child{margin-top:0}.body :last-child{margin-bottom:0}
.facts,.addresses{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(210px,100%),1fr))}
dt{font-size:.85em;color:#4d5b51}dd{margin:2px 0 0}.address{white-space:pre-line}.line+article{border-top:1px solid #d8ded8}
nav,.actions{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:10px 0}form{display:grid;gap:10px;max-width:36rem}label{display:grid;gap:3px}
ol,ul{padding-left:1.3rem}li+li{margin-top:8px}h3{font-size:1em}
</style>
