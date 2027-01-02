<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { ContractFailure, emptyId, explain, read } from './api'
import type { FinishedSource } from './fulfillmentOrders'
import { scaledMinor } from './minorAmounts'
import { money } from './receiving'
import { resaleReasons } from './resaleReasons'
import type { components } from './schema'
import * as valid from './validators.cjs'

const props = defineProps<{ workspaceId: string; orderId: string; orderRevision: number; custodyVersion: number;
  source: FinishedSource; price: string; currency: string }>()
type Estimate = components['schemas']['FinishedOrderShares']
const result = shallowRef<Estimate>(), error = ref('')
const controller = new AbortController()
onBeforeUnmount(() => controller.abort())

// Accepted prices can carry trailing zeroes. Compare all values exactly at four decimal places.
function majorUnits(value: string) {
  if (!/^[0-9]+(?:[.][0-9]{1,4}0*)?$/.test(value)) throw new ContractFailure()
  const [whole, decimal = ''] = value.split('.')
  return BigInt(whole + decimal.slice(0, 4).padEnd(4, '0'))
}

function reconcile(row: Estimate) {
  const source = props.source
  if (row.orderId !== props.orderId || row.orderRevision !== props.orderRevision || row.custodyVersion !== props.custodyVersion ||
      row.inventoryId !== source.inventoryId || row.positionId !== source.positionId || row.eventId !== source.eventId ||
      row.bindingId !== source.bindingId || row.packId !== source.packId || row.parcelId !== source.parcelId ||
      row.currency !== props.currency || majorUnits(row.merchandise) !== majorUnits(props.price)) throw new ContractFailure()
  if (row.reason !== 'allocated') {
    if (row.purchases.length || row.merchandise !== row.unallocated) throw new ContractFailure()
    return
  }
  let total = 0n, weight = 0n
  const seen = new Set<string>()
  for (const purchase of row.purchases) {
    const id = purchase.purchaseId.toLowerCase(), material = scaledMinor(purchase.materialMinor)
    const share = majorUnits(purchase.share)
    if (id === emptyId || seen.has(id) || !purchase.purchaseReference.trim() || (!material && share)) throw new ContractFailure()
    seen.add(id)
    total += share
    weight += material
  }
  if (row.unallocated !== '0' || weight === 0n || total !== majorUnits(row.merchandise)) throw new ContractFailure()
}

onMounted(async () => {
  try {
    const path = 'fulfillment/orders/' + props.orderId + '/finished/' + props.source.packId + '/sale-shares'
    const row = await read(path, valid.FinishedOrderShares, { headers: { 'X-Workspace-Id': props.workspaceId }, signal: controller.signal })
    if (controller.signal.aborted) return
    reconcile(row)
    result.value = row
  } catch (failure) {
    if (!controller.signal.aborted) error.value = explain(failure)
  }
})
</script>

<template>
  <section class="estimate" aria-label="Sale by purchase">
    <h4>Estimated sale by purchase</h4>
    <p>Based on one packed unit at the accepted order price. Fees and shipping are excluded. This estimate records no sale or profit.</p>
    <p v-if="error" role="alert">{{ error }} Close the estimate and refresh custody before checking again.</p>
    <p v-else-if="!result" role="status">Reading purchase costs and accepted price...</p>
    <template v-else>
      <p>Accepted unit price <strong>{{ result.currency }} {{ result.merchandise }}</strong></p>
      <p v-if="result.reason !== 'allocated'">{{ resaleReasons[result.reason] }}</p>
      <p>Unallocated <strong>{{ result.currency }} {{ result.unallocated }}</strong></p>
      <ul v-if="result.purchases.length">
        <li v-for="p in result.purchases" :key="p.purchaseId">
          <a :href="'#receiving/' + p.purchaseId">{{ p.purchaseReference }}</a>
          <span>Material cost {{ money(p.materialMinor, result.currency) }}</span>
          <strong>Estimated share {{ result.currency }} {{ p.share }}</strong>
        </li>
      </ul>
    </template>
  </section>
</template>

<style scoped>
.estimate { display:grid; gap:.45rem; margin-top:.5rem; padding:.75rem; background:var(--soft); border-radius:.5rem }
h4,p,ul { margin:0 } ul { padding:0; list-style:none } li { display:flex; flex-wrap:wrap; gap:.6rem; padding:.45rem 0; border-top:1px solid var(--line) }
</style>
