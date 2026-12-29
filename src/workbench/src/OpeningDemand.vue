<script setup lang="ts">
import { ref } from 'vue'
import type { OrderDetail } from './fulfillmentOrders'

type Choice = OrderDetail['reservationChoices'][number]
const props = defineProps<{
  reviews: OrderDetail['openingDemandReviews']; orderId: string; choices: Choice[]
  protection: OrderDetail['protection']; disabled: boolean
}>()
const emit = defineEmits<{ reserve: [choice: Choice] }>()
const selected = ref('')
function confirmReservation(choice: Choice) {
  if (props.disabled || selected.value !== choice.reviewToken) return
  selected.value = ''
  emit('reserve', choice)
}

const reasons: Record<string, string> = {
  'untrusted-order': 'Verify the latest order',
  'untrusted-listing': 'Verify the listing observation',
  'stale-order': 'Refresh the order',
  cancelled: 'Check cancellation',
  pickup: 'Review local pickup',
  'mixed-order': 'Review receipt and opening items together',
  'identity-changed': 'Check the item and condition',
  'terms-changed': 'Review changed terms',
  'prior-custody': 'Reconcile earlier handling',
  'claims-incomplete': 'Reconcile the original reservations',
  'archived-bin': 'Bin archived',
  'count-shortage': 'Resolve the count shortage in Inventory',
  'valuation-incomplete': 'Reconcile opening balances'
}
const describe = (codes: string[]) => codes.map(code => reasons[code] ?? code.replaceAll('-', ' ')).join(' · ')
</script>

<template>
  <section class="panel" aria-label="Opening stock demand">
    <header class="panel-head"><h2>Opening stock demand</h2><span>{{ protection ? 'Reserved' : choices.length ? 'Ready to reserve' : 'Review only' }}</span></header>
    <div v-if="protection" class="receipt" role="status">
      <strong>{{ protection.quantity }} reserved for order {{ orderId }}</strong>
      <p>Listing {{ protection.inventoryId }} · <a :href="'#locations/' + protection.locationId">Bin {{ protection.binCode }}</a> · Order revision {{ protection.orderRevision }}</p>
      <p>Keep these pieces in the bin. Picking and shipping are on hold, even if the order changes.</p>
      <p>Receipt {{ protection.commandId }}</p>
    </div>
    <article v-for="review in reviews" :key="review.inventoryId">
      <h3>Listing {{ review.inventoryId }}</h3>
      <p v-if="review.shortfall == null" class="warning">Resolve the checks below before comparing totals.</p>
      <p v-else>
        <strong>{{ review.shortfall ? review.shortfall + ' still short' : 'No projected shortage' }}</strong>
        · {{ review.incrementalQuantity }} more requested · {{ review.eligibleUnclaimedQuantity }} unclaimed in eligible bins
      </p>
      <p v-if="review.blockers.length" class="warning">{{ describe(review.blockers) }}</p>
      <div class="comparison">
        <div>
          <h4>Orders for this listing</h4>
          <ul>
            <li v-for="order in review.orders" :key="order.orderId">
              <strong v-if="order.orderId === orderId">Order {{ order.orderId }} (this order)</strong>
              <span v-else-if="order.revision == null">Order {{ order.orderId }} · Awaiting order details</span>
              <a v-else :href="'#fulfillment/' + order.orderId">Order {{ order.orderId }}</a>
              <span v-if="order.revision"> · Revision {{ order.revision }}</span>
              <div>{{ order.requestedQuantity ?? 'Unknown' }} requested · {{ order.protectedQuantity }} protected
                <strong v-if="order.incrementalQuantity != null"> · {{ order.incrementalQuantity }} more</strong>
              </div>
              <span v-if="order.blockers.length" class="warning">{{ describe(order.blockers) }}</span>
            </li>
          </ul>
        </div>
        <div>
          <h4>Stock in bins</h4>
          <ul>
            <li v-for="bin in review.positions" :key="bin.positionId">
              <a :href="'#locations/' + bin.locationId">Bin {{ bin.binCode }}</a> · {{ bin.binQuantity }} in bin
              <div>{{ bin.protectedQuantity }} protected · {{ bin.buildQuantity }} held for builds · {{ bin.unclaimedQuantity }} unclaimed</div>
              <span v-if="bin.blockers.length" class="warning">{{ describe(bin.blockers) }}</span>
              <div v-for="choice in choices.filter(c => c.positionId === bin.positionId)" :key="choice.reviewToken" class="decision">
                <button v-if="selected !== choice.reviewToken" :disabled="disabled" @click="selected = choice.reviewToken">
                  Review reservation from {{ bin.binCode }}
                </button>
                <template v-else>
                  <p>Reserve {{ choice.quantity }} from {{ bin.binCode }} for order {{ orderId }}. This keeps the pieces in the bin and leaves {{ bin.unclaimedQuantity - choice.quantity }} unclaimed.</p>
                  <p>Picking and shipping stay on hold. Changes to this order will need review.</p>
                  <div class="buttons">
                    <button :disabled="disabled" @click="confirmReservation(choice)">Reserve {{ choice.quantity }} for order {{ orderId }}</button>
                    <button :disabled="disabled" @click="selected = ''">Cancel</button>
                  </div>
                </template>
              </div>
            </li>
          </ul>
          <p v-if="!review.positions.length">No verified bin balances.</p>
        </div>
      </div>
    </article>
    <p v-if="choices.length" class="note">Two complete passes agree. Choose one bin to cover this order in full. Existing reservations and build holds stay in place.</p>
    <p v-else-if="!protection" class="note">Unclaimed pieces are shared across these orders. Review alone assigns no stock. A new order needs two consistent collection passes and enough unclaimed pieces in one eligible bin.</p>
  </section>
</template>

<style scoped>
article,.note{padding:12px 16px}article+article,.note{border-top:1px solid #d8ded8}
.comparison{display:grid;gap:12px 20px;grid-template-columns:repeat(auto-fit,minmax(min(320px,100%),1fr))}
h3,h4,p,ul{margin:0}h3{font-size:1.05em}p,.comparison{margin-top:8px}
ul{list-style:none;padding:0}li{padding-top:8px}li+li{border-top:1px solid #e0e6e1;margin-top:8px}
.receipt,.decision{padding:12px;background:#eef5ec;border-radius:6px;margin:10px 0}.receipt{margin:12px 16px}
.buttons{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}.decision button{white-space:normal;overflow-wrap:anywhere;max-width:100%}
.note{font-size:.94em;color:#46564d}span.warning{display:block}
</style>
