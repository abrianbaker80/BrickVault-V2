<script setup lang="ts">
import { resaleReasons } from './resaleReasons'
import { money } from './receiving'
import type { components } from './schema'

type Allocation = components['schemas']['ProjectResaleAllocation']
defineProps<{ result: Allocation; openingMaterials?: boolean; draft?: boolean }>()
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
        ? 'Opening materials cannot be assigned to a purchase.' : resaleReasons[result.reason] }}</p>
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
