<script setup lang="ts">
import { computed, ref } from 'vue'
import { money, parseMoney } from './receiving'
import type { components } from './schema'

type Allocation = components['schemas']['ProjectResaleAllocation']
const props = defineProps<{ defaultCurrency: string; result?: Allocation; enabled: boolean; openingMaterials?: boolean }>()
const emit = defineEmits<{ calculate: [amount: number, currency: string]; clear: [] }>()
const code = ref(props.defaultCurrency)
const currency = computed(() => code.value.toUpperCase())
const entered = ref(''), error = ref('')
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
function clear() {
  error.value = ''
  emit('clear')
}
function calculate() {
  if (!props.enabled) return
  clear()
  try {
    const amount = parseMoney(entered.value, currency.value)
    if (!amount) { error.value = 'Enter a sale amount greater than zero.'; return }
    emit('calculate', amount, currency.value)
  } catch (reason) { error.value = reason instanceof Error ? reason.message : 'Check the sale amount.' }
}
</script>

<template>
  <section class="sale" aria-label="Sale by purchase">
    <h4>Sale by purchase</h4>
    <p v-if="openingMaterials">Opening reservations have no purchase reference. The sale amount stays unallocated while they are part of this build.</p>
    <p v-else>Estimate each purchase’s share of the item price using its material cost, including allocated freight and discounts. No sale is recorded.</p>
    <form @submit.prevent="calculate">
      <label>Sale currency
        <input v-model="code" class="currency" maxlength="3" required pattern="[A-Za-z]{3}" autocomplete="off"
          title="Enter a three-letter currency code" @input="clear" />
      </label>
      <label>Expected sale amount ({{ currency }})
        <input v-model="entered" type="text" inputmode="decimal" maxlength="24" autocomplete="off"
          :aria-invalid="!!error" @input="clear" />
      </label>
      <button type="submit" :aria-disabled="!enabled">Calculate shares</button>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <div v-if="result" class="result" aria-live="polite">
      <template v-if="result.reason === 'allocated'">
        <strong>Allocated sale · {{ money(result.saleMinor, result.currency) }}</strong>
        <ul>
          <li v-for="row in result.purchases" :key="row.purchaseId">
            <b>{{ row.purchaseReference }}</b>
            <span>Materials · {{ money(row.materialMinor, result.currency) }}</span>
            <strong>Sale share · {{ money(row.shareMinor, result.currency) }}</strong>
          </li>
        </ul>
      </template>
      <template v-else>
        <strong>Unallocated sale · {{ money(result.unallocatedMinor, result.currency) }}</strong>
        <p>{{ openingMaterials && result.reason === 'missing-materials' ? 'Opening materials cannot be assigned to a purchase.' : reasons[result.reason] }}</p>
      </template>
    </div>
  </section>
</template>

<style scoped>
.sale, .result, label { display: grid; gap: .5rem; min-width: 0 }
.sale { border-block: 1px solid var(--line); padding: 1rem 0; overflow-wrap: anywhere }
h4, p, ul { margin: 0; padding: 0 }
p, li span { color: var(--muted); font-size: .9rem }
p[role=alert] { color: #854213 }
form { display: flex; flex-wrap: wrap; align-items: end; gap: .65rem }
input { width: 100%; min-width: 0 }
.currency { width: 7rem; text-transform: uppercase }
button[aria-disabled=true] { opacity: .65; cursor: wait }
.result { padding: .8rem; background: var(--soft); border-radius: .5rem; font-variant-numeric: tabular-nums }
li { display: grid; gap: .2rem; padding-top: .55rem; border-top: 1px solid var(--line) }
li + li { margin-top: .55rem }
</style>
