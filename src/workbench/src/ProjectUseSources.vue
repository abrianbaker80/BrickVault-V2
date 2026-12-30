<script setup lang="ts">
import { computed } from 'vue'
import type { ProjectUseEvidence } from './api'
import { minorText, scaledMinor } from './minorAmounts'
import { money } from './receiving'

type Sources = NonNullable<ProjectUseEvidence['sources']>
const props = defineProps<{ sources: Sources }>()
const reasons: Record<Exclude<Sources[number]['reason'], 'verified'>, string> = {
  'unknown-cost': 'Some material costs in this currency are unknown.',
  'unverified-source': 'The material cost could not be traced to each original purchase.',
  'incomplete-charges': 'Some supplier charges in this currency are awaiting allocation.'
}

const groups = computed(() => props.sources.map(({ currency, reason, purchases }) => ({
  currency, reason,
  purchases: reason === 'verified' ? purchases.map(row => {
    const adjustment = scaledMinor(row.adjustmentMinor)
    return {
      id: row.purchaseId,
      reference: row.purchaseReference,
      itemCost: money(row.itemCostMinor, currency),
      adjustment: adjustment === 0n ? undefined : (adjustment > 0n ? '+' : '') + money(row.adjustmentMinor, currency),
      adjustedCost: money(minorText(scaledMinor(row.itemCostMinor) + adjustment), currency)
    }
  }) : []
})))
</script>

<template>
  <details class="original-cost">
    <summary>Cost by original purchase</summary>
    <section v-for="group in groups" :key="group.currency" :aria-label="'Original purchase costs in ' + group.currency">
      <h4>{{ group.currency }}</h4>
      <template v-if="group.reason === 'verified'">
        <div v-for="row in group.purchases" :key="row.id" class="purchase" role="group" :aria-label="row.reference">
          <strong>{{ row.reference }}</strong>
          <dl>
            <div><dt>Item cost</dt><dd>{{ row.itemCost }}</dd></div>
            <div v-if="row.adjustment"><dt>Supplier adjustment</dt><dd>{{ row.adjustment }}</dd></div>
            <div><dt>Adjusted cost</dt><dd><strong>{{ row.adjustedCost }}</strong></dd></div>
          </dl>
        </div>
      </template>
      <p v-else><strong>Breakdown unavailable.</strong> {{ reasons[group.reason] }}</p>
    </section>
  </details>
</template>

<style scoped>
.original-cost { min-width: 0; overflow-wrap: anywhere; border-block: 1px solid var(--line); padding: .65rem 0 }
summary { cursor: pointer; font-weight: 650 }
section { margin-top: .65rem; padding: .65rem; background: var(--surface-muted, #f1f5f4); border-radius: .45rem }
h4, p, dl, dd { margin: 0 }
h4, dt { font-size: .9rem }
.purchase { container-type: inline-size; display: flex; flex-wrap: wrap; align-items: start; gap: .4rem .9rem; margin-top: .55rem;
  padding-top: .55rem; border-top: 1px solid var(--line) }
.purchase > strong { flex: 1 1 8rem; min-width: 0 }
dl { flex: 3 1 22rem; min-width: 0; display: grid; gap: .4rem .75rem;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 7.25rem), 1fr)); font-variant-numeric: tabular-nums }
@container (min-width: 38rem) {
  dl { grid-template-columns: repeat(3, minmax(0, 1fr)) }
  dl > div:last-child { grid-column: 3 }
}
dt { color: var(--muted) }
p { margin-top: .35rem }
</style>
