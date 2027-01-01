<script setup lang="ts">
import { money } from './receiving'
import type { components } from './schema'

type Allocation = components['schemas']['ProjectResaleAllocation']
defineProps<{ result: Allocation; openingMaterials?: boolean; draft?: boolean }>()
const reasons: Record<Exclude<Allocation['reason'], 'allocated'>, string> = {
  'review-holds': 'Review the protected pieces before using their costs.',
  'missing-materials': 'Reserve all required pieces to compare the full material cost.',
  'different-currencies': 'The costs and sale must be in the same currency. No currency conversion was made.',
  'unknown-cost': 'Some material costs are unknown.',
  'incomplete-charges': 'Resolve the outstanding invoice charges first.',
  'no-cost': 'The total material cost is zero, so there is no basis for a split.',
  'negative-cost': 'Review discounts that exceed a purchase’s material cost.',
  'unverified-source': 'The material cost could not be traced to each original purchase.'
}
</script>

<template>
  <div class="result" aria-live="polite">
    <template v-if="result.reason === 'allocated'">
      <strong>{{ draft ? 'Allocated draft price' : 'Allocated sale' }} · {{ money(result.saleMinor, result.currency) }}</strong>
      <ul>
        <li v-for="row in result.purchases" :key="row.purchaseId">
          <b>{{ row.purchaseReference }}</b>
          <span>Materials · {{ money(row.materialMinor, result.currency) }}</span>
          <strong>{{ draft ? 'Estimated share' : 'Sale share' }} · {{ money(row.shareMinor, result.currency) }}</strong>
        </li>
      </ul>
    </template>
    <template v-else>
      <strong>{{ draft ? 'Unallocated draft price' : 'Unallocated sale' }} · {{ money(result.unallocatedMinor, result.currency) }}</strong>
      <p>{{ openingMaterials && result.reason === (draft ? 'unverified-source' : 'missing-materials')
        ? 'Opening materials cannot be assigned to a purchase.' : reasons[result.reason] }}</p>
    </template>
  </div>
</template>

<style scoped>
.result { display: grid; gap: .5rem; min-width: 0 }
p, ul { margin: 0; padding: 0 }
p, li span { color: var(--muted); font-size: .9rem }
.result { padding: .8rem; background: var(--soft); border-radius: .5rem; font-variant-numeric: tabular-nums }
li { display: grid; gap: .2rem; padding-top: .55rem; border-top: 1px solid var(--line) }
li + li { margin-top: .55rem }
</style>
