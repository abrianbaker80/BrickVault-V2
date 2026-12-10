<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { Dispatch, Purchase } from './api'
import { time } from './presentation'
import { componentNames, componentValue } from './purchaseInvoice'
import { legacyPriceCompatible, money, parseMoney, receiptCost } from './receiving'

const props = defineProps<{ purchase: Purchase; workspaceId: string; enabled: boolean; uncertain: boolean; dispatch: Dispatch }>()
const invoice = computed(() => props.purchase.invoice!)
const baseRevision = ref<number>()
const stale = computed(() => baseRevision.value !== undefined && baseRevision.value !== props.purchase.revision)
const kind = ref<'' | 'freight' | 'fee' | 'discount'>('')
const known = ref<'' | 'known' | 'unknown'>('')
const amount = ref('')
const source = ref('')
const effectiveDate = ref('')
const today = () => new Date().toISOString().slice(0,10)
const issue = ref('')
const addButton = ref<HTMLButtonElement>()
const kindSelect = ref<HTMLSelectElement>()
const hasLegacyPrecision = computed(() => !legacyPriceCompatible(props.purchase.currency) && (
  props.purchase.deliveries.some(row => row.itemCostMinor) || Boolean(props.purchase.pendingChargeMinor)))

function total(value: string | null, hasRecords: boolean, legacy: boolean) {
  if (value === null) return hasRecords ? 'Unknown' : 'Unrecorded'
  return legacy ? receiptCost(value, props.purchase.currency) : money(value, props.purchase.currency)
}

async function open() {
  baseRevision.value = props.purchase.revision
  kind.value = ''; known.value = ''; amount.value = ''; source.value = ''; effectiveDate.value = ''; issue.value = ''
  await nextTick()
  kindSelect.value?.focus()
}
async function close() {
  baseRevision.value = undefined
  await nextTick()
  addButton.value?.focus()
}
watch(() => props.uncertain, uncertain => { if (uncertain) baseRevision.value = undefined })

async function save() {
  if (!props.enabled || stale.value || baseRevision.value === undefined || !known.value || !kind.value) return
  issue.value = ''
  const evidence = source.value.trim()
  if (!evidence) { issue.value = 'Enter the document or invoice line that supports this entry.'; return }
  let amountMinor: number | null = null
  if (known.value === 'known') {
    try { amountMinor = parseMoney(amount.value, props.purchase.currency) }
    catch (reason) { issue.value = (reason as Error).message; return }
  }
  const receipt = await props.dispatch({ kind: 'invoice-component', workspaceId: props.workspaceId, body: {
    commandId: crypto.randomUUID(), expectedRevision: baseRevision.value, purchaseId: props.purchase.id,
    currency: props.purchase.currency, componentKind: kind.value, amountMinor, source: evidence,
    ...(effectiveDate.value ? { effectiveDate: effectiveDate.value } : {})
  } })
  if (receipt) await close()
}
</script>
<template>
  <section class="panel" role="region" aria-labelledby="invoice-title">
    <header class="panel-head"><h2 id="invoice-title">Purchase invoice</h2>
      <button ref="addButton" type="button" :disabled="!enabled || baseRevision !== undefined" @click="open">Add invoice entry</button>
    </header>
    <dl class="details finance-details">
      <dt>Known net invoice amount</dt><dd>{{ total(invoice.knownNetMinor, !!(purchase.deliveries.length || invoice.components.length), hasLegacyPrecision) }}</dd>
      <dt>Known unapplied amount</dt><dd>{{ total(invoice.unappliedMinor, !!invoice.components.length, !!purchase.pendingChargeMinor) }}</dd>
    </dl>
    <p v-if="invoice.unknownReceiptCount || invoice.unknownComponentCount" class="invoice-note">
      Excluded from known totals · {{ invoice.unknownReceiptCount }} {{ invoice.unknownReceiptCount === 1 ? 'receipt' : 'receipts' }} and
      {{ invoice.unknownComponentCount }} invoice {{ invoice.unknownComponentCount === 1 ? 'entry' : 'entries' }} with unknown amounts.
    </p>
    <ul v-if="invoice.components.length" class="receipt-lines" aria-label="Invoice entries">
      <li v-for="entry in invoice.components" :key="entry.id">
        <div class="receipt-line-head"><strong>{{ componentNames[entry.componentKind] }}</strong>
          <span>{{ entry.componentKind === 'unclassified' ? receiptCost(entry.amountMinor, purchase.currency) : money(componentValue(entry), purchase.currency) }}</span></div>
        <small>{{ entry.source }}</small><small v-if="entry.effectiveDate">Invoice effective date · {{ entry.effectiveDate }}</small><small>Recorded {{ time(entry.recordedAt) }} · Revision {{ entry.revision }}</small>
      </li>
    </ul>
    <p v-else class="invoice-note">No freight, fees or discounts recorded.</p>
    <form v-if="baseRevision !== undefined" class="form-body" @submit.prevent="save">
      <fieldset class="fields" :disabled="!enabled || stale">
        <label>Entry type<select ref="kindSelect" v-model="kind" required>
          <option disabled value="">Choose a type</option><option value="freight">Freight</option>
          <option value="fee">Fee</option><option value="discount">Discount</option>
        </select></label>
        <label>Amount status<select v-model="known" required>
          <option disabled value="">Choose a status</option><option value="known">Known amount</option>
          <option value="unknown">Amount unknown</option>
        </select></label>
        <label v-if="known === 'known'" class="span">Amount in {{ purchase.currency }}
          <input v-model="amount" inputmode="decimal" required :aria-describedby="kind === 'discount' ? 'discount-hint' : undefined" /></label>
        <small v-if="known === 'known' && kind === 'discount'" id="discount-hint" class="span">Enter the discount as a positive amount. It reduces the invoice total.</small>
        <label>Effective invoice date<input v-model="effectiveDate" type="date" min="1900-01-01" :max="today()" aria-describedby="invoice-date-hint"></label>
        <small class="span" id="invoice-date-hint">Leave blank to use the entry date.</small>
        <label class="span">Document or invoice line<input v-model="source" maxlength="160" required placeholder="e.g. Supplier invoice, line 4" /></label>
      </fieldset>
      <p v-if="stale" role="status" class="warning">This purchase changed. Check its current entries before saving.
        <button type="button" :disabled="!enabled" @click="baseRevision = purchase.revision">Use revision {{ purchase.revision }}</button></p>
      <p v-if="issue" role="alert" class="warning">{{ issue }}</p>
      <div class="actions"><button type="button" @click="close">Cancel</button>
        <button class="primary" :disabled="!enabled || stale">Save invoice entry</button></div>
    </form>
  </section>
</template>
<style scoped>
.invoice-note { margin: 0; padding: 0 16px 14px; font-size: 13px; color: var(--muted) }
</style>
