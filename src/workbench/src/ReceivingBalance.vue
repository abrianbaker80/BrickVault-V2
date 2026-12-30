<script setup lang="ts">
import { computed, ref } from 'vue'
import type { Catalog, Dispatch, Purchase, ReceivingWorkspace } from './api'
import { draftBackingLink, partOutLink } from './countLinks'
import { itemLabel, money, putawayLink, receiptCost, recordedOfferPrice } from './receiving'
import { backingSummary, purchasePositions } from './pooledOffers'
import { contentLabel, inspectionLink } from './setContents'
import OfferTargetPreview from './OfferTargetPreview.vue'
import SavedStockNotes from './SavedStockNotes.vue'
import PurchaseInvoice from './PurchaseInvoice.vue'
import IntakeReceiptTools from './IntakeReceiptTools.vue'
import type { Station, StationContext } from './intakeStation'
const props = defineProps<{
  purchase: Purchase; stock: ReceivingWorkspace; catalog: Catalog[]; workspaceId: string; ready: boolean; enabled: boolean;
  uncertain: boolean; dispatch: Dispatch; stations: Station[]; intakeContext: StationContext; intakeReady: boolean
}>()
const emit = defineEmits<{ failure: [reason: unknown]; refresh: []; refreshStations: [] }>()
const selectedOfferId = ref('')
const selectedOffer = computed(() => props.purchase.offers.find(offer => offer.id === selectedOfferId.value))
const balances = computed(() => props.purchase.balances)
const layers=computed(()=>[...props.purchase.deliveries,...(props.purchase.derivedLayers ?? [])])
const deliveries = computed(() => new Set(props.purchase.deliveries.map(delivery => delivery.id)))
const purchases = computed(() => new Map(props.stock.purchases.map(p => [p.id,p])))
const positions = computed(() => new Map(props.stock.purchases.flatMap(purchase => purchasePositions(purchase).map(p =>
  [p.id, { bin:p.locationId, label:p.locationCode + ' · ' + p.delivery }] as const))))
const isSet = (id: string | null) => props.catalog.some(row => row.id === id && row.itemType === 'set')
const isMinifigure = (id: string | null) => props.catalog.some(row => row.id === id && row.itemType === 'minifigure')
function focusCurrentReceipt(event: MouseEvent) {
  const link = event.currentTarget as HTMLAnchorElement
  if (link.hash === window.location.hash && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey)
    document.getElementById('putaway-heading')?.focus()
}
const amount = (value: number | string | null, precision?: string) => receiptCost(value, props.purchase.currency, precision)
</script>
<template>
  <aside class="side-panels receiving-balances" aria-label="Purchase readback">
    <section class="panel" role="region" aria-labelledby="balance-title">
      <header class="panel-head"><h2 id="balance-title">Stock balance</h2><span class="count">Purchase revision {{ purchase.revision }}</span></header>
      <dl class="stock-counts">
        <div><dt>Physical on hand</dt><dd>{{ balances.physicalOnHand }}</dd></div>
        <div><dt>Unavailable</dt><dd>{{ balances.unavailable }}</dd></div>
        <div><dt>Reserved</dt><dd>{{ balances.reserved }}</dd></div>
        <div><dt>Free</dt><dd>{{ balances.free }}</dd></div>
      </dl>
      <ul v-if="purchase.deliveries.length" class="receipt-lines" aria-label="Deliveries and bin positions">
        <li v-for="d in layers" :key="d.id">
          <div class="receipt-line-head"><strong>{{ d.reference }}</strong><span>{{ d.quantity }} {{ d.partOut?.parentTransformationId ? 'produced' : 'received' }}</span></div>
          <small>{{ d.catalogId ? itemLabel(catalog, d.catalogId, d.catalogRevision) : 'Mixed delivery' }} · Item cost {{ amount(d.itemCostMinor, d.itemCostPrecision) }}</small>
          <small v-if="d.setContents">{{ contentLabel(d.setContents) }}</small>
          <div v-if="deliveries.has(d.id)" class="receipt-actions">
            <a v-if="d.intakeQuantity && !d.awaitingParts" :href="putawayLink(purchase.id, d.id)" @click="focusCurrentReceipt"
              :aria-label="'Resume putaway for ' + d.reference">Resume putaway</a>
            <a :href="'#inventory/lot/' + d.id" :aria-label="'Inspect receipt for ' + d.reference">Inspect receipt</a>
          </div>
          <SavedStockNotes v-if="d.stockNotes" :notes="d.stockNotes" show-private />
          <IntakeReceiptTools v-if="deliveries.has(d.id)" :key="d.id" :context="intakeContext" :delivery-id="d.id"
            :minifigure="isMinifigure(d.catalogId)" :ready="intakeReady" :stations="stations"
            @failure="emit('failure',$event)" @refresh-stations="emit('refreshStations')" />
          <small v-if="d.partOut?.parentTransformationId && !d.partOut.sourcePositionId">Repaired figure · <a :href="'#inventory/lot/'+d.partOut.sourceDeliveryId">Original bag</a></small>
          <small v-if="d.partOut?.parentTransformationId && d.partOut.sourcePositionId"><a :href="partOutLink(d.partOut.sourcePositionId,d.partOut.parentTransformationId)">Part-out output receipt</a> · <a :href="'#inventory/lot/'+d.id">Inspect output lot</a></small>
          <small v-if="d.fulfillment">{{ d.fulfillment.outsideBinQuantity }} in totes or parcels · {{ d.fulfillment.netShippedQuantity }} shipped, less returns · Shipped item basis {{ amount(d.fulfillment.netShippedItemCostMinor, d.itemCostPrecision) }}</small>
          <small v-if="d.partOut?.consumedQuantity">{{ d.partOut.consumedQuantity }} used in part-outs, repairs or personal builds · Input cost consumed {{ amount(d.partOut.consumedItemCostMinor, d.itemCostPrecision) }} · Remaining layer cost {{ amount(d.remainingItemCostMinor, d.itemCostPrecision) }}</small>
          <small v-if="d.quarantinedQuantity">{{ d.quarantinedQuantity }} quarantined in bin positions</small>
          <template v-if="d.recoveryTotals?.recoveredQuantity"><small>{{ d.recoveryTotals.grossLostQuantity }} originally lost · {{ d.recoveryTotals.recoveredQuantity }} recovered · {{ d.lostQuantity }} still missing</small>
            <small>Gross loss cost {{ amount(d.recoveryTotals.grossAllocatedItemCostMinor, d.itemCostPrecision) }} · Restored {{ amount(d.recoveryTotals.restoredItemCostMinor, d.itemCostPrecision) }} · Remaining loss {{ amount(d.allocatedLostItemCostMinor, d.itemCostPrecision) }} · Remaining delivery cost {{ amount(d.remainingItemCostMinor, d.itemCostPrecision) }}</small></template>
          <small v-else-if="d.lostQuantity">{{ d.lostQuantity }} lost · Allocated item cost {{ amount(d.allocatedLostItemCostMinor, d.itemCostPrecision) }} · Remaining delivery cost {{ amount(d.remainingItemCostMinor, d.itemCostPrecision) }}</small>
          <ul class="bin-rows">
            <li v-if="d.intakeQuantity"><span>{{ d.awaitingParts ? 'Awaiting Parts' : d.catalogId ? 'Intake' : 'Quarantine' }}</span><strong>{{ d.intakeQuantity }}</strong></li>
            <li v-for="p in d.placements" :key="p.id"><span>Bin {{ p.locationCode }}<small>{{ itemLabel(catalog, p.catalogId, p.catalogRevision) }}</small>
              <small v-if="p.setContents || isSet(p.catalogId)">{{ contentLabel(p.setContents) }}
                <a v-if="!p.setContents && stock.setContentsSupported" :href="inspectionLink(p.id)">Inspect set contents</a>
              </small></span><strong>{{ p.quantity }}</strong></li>
          </ul>
        </li>
      </ul>
    </section>
    <section class="panel" role="region" aria-labelledby="cost-title">
      <header class="panel-head"><h2 id="cost-title">Cost coverage</h2></header>
      <dl class="details finance-details">
        <dt>Known item costs</dt><dd>{{ money(balances.knownItemCostMinor, purchase.currency) }}</dd>
        <template v-if="!purchase.invoice">
          <dt>Charge awaiting allocation</dt><dd>{{ amount(purchase.pendingChargeMinor, purchase.pendingChargePrecision) }}</dd>
          <dt>Known purchase components</dt><dd>{{ money(balances.knownPurchaseComponentsMinor, purchase.currency) }}</dd>
        </template>
        <dt>Free units with known item cost</dt><dd>{{ balances.knownCostFreeQuantity }} of {{ balances.free }}</dd>
        <dt>Free units with unknown item cost</dt><dd>{{ balances.unknownCostFreeQuantity }}</dd>
      </dl>
    </section>
    <PurchaseInvoice v-if="purchase.invoice" :purchase="purchase" :workspace-id="workspaceId"
      :enabled="enabled" :uncertain="uncertain" :dispatch="dispatch" />
    <section class="panel" role="region" aria-labelledby="offers-title">
      <header class="panel-head"><h2 id="offers-title">Price and publication</h2><span class="tag">Internal only</span></header>
      <dl class="details finance-details">
        <dt>Backed</dt><dd>{{ balances.backedQuantity }}</dd>
        <dt>Free units withheld</dt><dd>{{ balances.withheldQuantity }}</dd>
        <dt>Published by BrickVault</dt><dd>{{ balances.publishedQuantity }}</dd>
      </dl>
      <ul v-if="purchase.offers.length" class="receipt-lines" aria-label="Unpublished offers">
        <li v-for="offer in purchase.offers" :key="offer.id">
          <div class="receipt-line-head"><strong>{{ recordedOfferPrice(offer) }}</strong>
            <span>{{ offer.backedQuantity }} backed{{ offer.pool ? ' by this purchase' : '' }}</span></div>
          <small>Offer {{ offer.id }}</small><small>{{ itemLabel(catalog, offer.catalogId, offer.catalogRevision) }}</small>
          <small v-if="offer.setContents || isSet(offer.catalogId)">{{ contentLabel(offer.setContents) }}</small>
          <SavedStockNotes v-if="offer.buyerDescription" :description="offer.buyerDescription" />
          <p v-if="(offer.pool?.totalBackedQuantity ?? offer.backedQuantity) && !offer.backingCurrent" class="warning">The backing needs renewed catalog confirmation. Check the item revision before using this offer.</p>
          <template v-if="offer.pool">
            <strong>{{ backingSummary(offer.pool) }}</strong>
            <ul class="receipt-lines" aria-label="Contributing purchases"><li v-for="source in offer.pool.sources" :key="source.purchaseId">
              <a :href="'#receiving/' + source.purchaseId">{{ purchases.get(source.purchaseId)?.reference }}</a> · {{ source.backedQuantity }} backed
              <ul v-if="source.backing.length" class="bin-rows">
                <li v-for="b in source.backing" :key="b.placementId">
                  <a :href="draftBackingLink(positions.get(b.placementId)!.bin,b.placementId,'offers',offer.id)"
                    :aria-label="purchases.get(source.purchaseId)?.reference + ' · ' + positions.get(b.placementId)!.label + ' · Review draft offer ' + offer.id + ' at position ' + b.placementId">{{ positions.get(b.placementId)!.label }}</a>
                  <strong>{{ b.quantity }}</strong>
                </li>
              </ul>
            </li></ul>
          </template>
          <ul v-else class="bin-rows">
            <li v-for="b in offer.backing" :key="b.placementId">
              <a v-if="positions.has(b.placementId)" :href="draftBackingLink(positions.get(b.placementId)!.bin,b.placementId,'offers',offer.id)"
                :aria-label="positions.get(b.placementId)!.label+' · Review draft offer '+offer.id+' at position '+b.placementId">{{ positions.get(b.placementId)!.label }}</a>
              <span v-else>Position {{ b.placementId }}</span><strong>{{ b.quantity }}</strong>
            </li>
          </ul>
          <button type="button" :disabled="!ready" @click="selectedOfferId = offer.id">Preview listing quantities</button>
          <a :href="'#observations/publication/' + offer.id">Manage simulator listing</a>
        </li>
      </ul>
    </section>
    <OfferTargetPreview v-if="selectedOffer" :offer="selectedOffer" :purchase-id="purchase.id" :purchases="purchases"
      :catalog="catalog" :workspace-id="workspaceId" :ready="ready" @close="selectedOfferId = ''"
      @failure="emit('failure', $event)" @refresh="emit('refresh')" />
  </aside>
</template>
<style scoped>
.receipt-actions { margin-block: 6px; display: flex; flex-wrap: wrap; gap: 6px 14px }
.receipt-actions a { color: #355340; text-underline-offset: 2px }
</style>
