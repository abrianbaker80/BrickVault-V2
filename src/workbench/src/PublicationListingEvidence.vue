<script setup lang="ts">
import type { PublicationRow } from './api'
import { money } from './receiving'
import { contentLabel } from './setContents'

defineProps<{ listing: NonNullable<PublicationRow['before']> }>()
</script>

<template>
  <dl class="listing">
    <div><dt>Store lot</dt><dd>{{ listing.inventoryId ?? 'Awaiting store assignment' }}</dd></div>
    <div><dt>Item</dt><dd>{{ listing.itemType }} {{ listing.itemNumber }} · {{ listing.condition }} · Color {{ listing.colorId }}</dd></div>
    <div v-if="listing.completeness || listing.setContents"><dt>Set details</dt><dd>{{ [listing.completeness, listing.setContents && contentLabel(listing.setContents)].filter(Boolean).join(' · ') }}</dd></div>
    <div><dt>Quantity</dt><dd>{{ listing.quantity }}</dd></div>
    <div><dt>Buyer-visible description</dt><dd>{{ listing.terms.description ?? 'Unknown' }}</dd></div>
    <div><dt>Private remarks</dt><dd>{{ listing.terms.privateRemarks === '' ? 'None' : listing.terms.privateRemarks ?? 'Unknown' }}</dd></div>
    <div><dt>Unit price (USD)</dt><dd>{{ money(listing.terms.unitPriceMinor ?? null, 'USD') }}</dd></div>
    <div><dt>Purchase multiple</dt><dd>{{ listing.terms.bulk ?? 'Unknown' }}</dd></div>
    <div><dt>Retain at zero</dt><dd>{{ listing.terms.retain == null ? 'Unknown' : listing.terms.retain ? 'Yes' : 'No' }}</dd></div>
    <div><dt>Inventory scope</dt><dd>{{ ({Y:'Available', S:'Stockroom A', B:'Stockroom B', C:'Stockroom C', N:'Unavailable', R:'Reserved'} as Record<string,string>)[listing.providerScope] ?? 'Unknown' }}</dd></div>
    <div><dt>Quantity pricing</dt><dd>{{ listing.terms.tiers == null ? 'Unknown' : listing.terms.tiers.map(t => t.minimumQuantity + '+ at ' + money(t.unitPriceMinor, 'USD')).join(', ') || 'None' }}</dd></div>
  </dl>
</template>

<style scoped>
.listing { display: grid; gap: .3rem 1rem; grid-template-columns: repeat(auto-fit,minmax(min(13rem,100%),1fr)); margin: .5rem 0 1rem }
dt { color: var(--muted); font-size: .85rem }
dd { margin: 0; overflow-wrap: anywhere }
</style>
