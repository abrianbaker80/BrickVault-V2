<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ApiFailure, ContractFailure, explain, read } from './api'
import { money, parseMoney } from './receiving'
import type { components } from './schema'
import * as valid from './validators.cjs'

type Invoice = components['schemas']['FinancialInvoiceCandidate']
type Intent = { id: string; digest: string }
const props = defineProps<{ workspaceId: string; csrf: string; enabled: boolean; invoices: Invoice[] }>()
const emit = defineEmits<{ saved: []; failure: [unknown] }>()
const selection = ref<Invoice>()
const entries = ref<Intent[]>([])
const intent = computed(() => entries.value[0])
const storageError = ref(false)
const missing = ref('')
const inspection = ref('')
const delivery = ref('')
const evidence = ref('')
const amount = ref('')
const busy = ref(false)
const message = ref('')
const error = ref('')
const prefix = () => 'bv2:invoice-allocation:' + props.workspaceId + ':'
const idPattern = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
const digestPattern = /^[0-9a-f]{64}$/
const headers = () => ({ 'X-Workspace-Id': props.workspaceId, 'X-CSRF-Token': props.csrf, 'Content-Type': 'application/json' })
function load() {
  try {
    const found: Intent[] = []
    for (let index = 0; index < localStorage.length; index++) {
      const key = localStorage.key(index)
      if (!key?.startsWith(prefix())) continue
      const item: Intent = JSON.parse(localStorage.getItem(key)!)
      if (!idPattern.test(item.id) || !digestPattern.test(item.digest) || key !== prefix() + item.id) throw new ContractFailure()
      found.push(item)
    }
    entries.value = found.sort((a,b)=>a.id.localeCompare(b.id))
    storageError.value = false
  } catch { storageError.value = true }
}
load()
onMounted(() => window.addEventListener('storage',load))
onBeforeUnmount(() => window.removeEventListener('storage',load))
watch(selection, () => { delivery.value = ''; evidence.value = ''; amount.value = '' })
watch(() => intent.value?.id, () => { missing.value = ''; inspection.value = '' })

function complete(expected: string, receipt: components['schemas']['FinancialAllocationCommandReceipt']) {
  if (receipt.commandId !== expected) throw new ContractFailure()
  localStorage.removeItem(prefix()+expected)
  selection.value = undefined
  message.value = receipt.kind === 'financial-invoice-allocation' ? 'Invoice allocation saved.' : 'Missing allocation closed after inspection.'
  load()
  emit('saved')
}

async function check(close = false) {
  load()
  const pending = intent.value
  if (!pending || busy.value || storageError.value ||
      (close && (!props.enabled || pending.id !== missing.value || !inspection.value.trim()))) return
  error.value = ''; message.value = ''; busy.value = true
  try {
    const receipt = close
      ? await read('financials/invoice-allocation-closures',valid.FinancialAllocationCommandReceipt,{
        method:'POST',headers:headers(),body:JSON.stringify({commandId:pending.id,clientDigest:pending.digest,inspectionEvidence:inspection.value.trim()})
      })
      : await read('financials/invoice-allocations/' + pending.id, valid.FinancialAllocationCommandReceipt, { headers: headers() })
    complete(pending.id,receipt)
  } catch (reason) {
    error.value = explain(reason)
    if (reason instanceof ApiFailure && reason.status === 404 && reason.detail?.code === 'financial_allocation_receipt_missing')
      missing.value = pending.id
    else emit('failure',reason)
  } finally { busy.value = false; load() }
}

async function save() {
  load()
  const selected = selection.value
  if (!selected || !delivery.value || busy.value || intent.value || storageError.value || !props.enabled) return
  error.value = ''; message.value = ''; busy.value = true
  const id = crypto.randomUUID()
  try {
    const amountMinor = parseMoney(amount.value,selected.currency)
    if (amountMinor < 1 || amountMinor > Math.abs(selected.residualMinor)) throw new Error('Enter an amount within the unassigned balance.')
    const data = JSON.stringify({
      commandId:id,componentId:selected.id,deliveryId:delivery.value,expectedPurchaseRevision:selected.purchaseRevision,
      amountMinor,evidence:evidence.value.trim()
    })
    const hash = await crypto.subtle.digest('SHA-256',new TextEncoder().encode(data))
    const digest = Array.from(new Uint8Array(hash),byte=>byte.toString(16).padStart(2,'0')).join('')
    localStorage.setItem(prefix()+id,JSON.stringify({id,digest}))
    load()
    const receipt = await read('financials/invoice-allocations',valid.FinancialAllocationCommandReceipt, {
      method:'POST',headers:headers(),body:data
    })
    complete(id,receipt)
  } catch (reason) {
    if (reason instanceof ApiFailure && reason.detail && [400,403,409,413].includes(reason.status) &&
      reason.detail.code !== 'command_mismatch') localStorage.removeItem(prefix()+id)
    error.value = explain(reason); emit('failure',reason)
  } finally { busy.value = false; load() }
}
</script>

<template>
  <section v-if="invoices.length || intent || storageError" class="panel">
    <header class="panel-head"><h2>Assign supplier invoice costs</h2></header>
    <form class="allocation-form" @submit.prevent="save">
      <fieldset class="fields" :disabled="!enabled || busy || Boolean(intent) || storageError">
        <label class="span">Unassigned invoice component
          <select v-model="selection" required>
            <option :value="undefined" disabled>Choose a component</option>
            <option v-for="invoice in invoices" :key="invoice.id" :value="invoice">
              {{ invoice.kind }} · {{ money(invoice.residualMinor,invoice.currency) }} · {{ invoice.source }}
            </option>
          </select>
        </label>
        <template v-if="selection">
          <label class="span">Affected original receipt
            <select v-model="delivery" required>
              <option value="" disabled>Choose a receipt</option>
              <option v-for="receipt in selection.receipts" :key="receipt.deliveryId" :value="receipt.deliveryId">
                {{ receipt.reference }} · {{ receipt.quantity }} units
              </option>
            </select>
          </label>
          <label>Amount in {{ selection.currency }} <input v-model="amount" inputmode="decimal" required></label>
          <label>Allocation evidence <input v-model="evidence" required maxlength="500"></label>
          <button class="primary">Assign to receipt</button>
        </template>
      </fieldset>
      <p v-if="error" role="alert" class="warning">{{ error }}</p>
      <p v-if="message" role="status">{{ message }}</p>
    </form>
    <form v-if="intent" class="allocation-form" @submit.prevent="check(Boolean(missing))">
      <p role="status">Check the original command before assigning the amount again.</p>
      <label v-if="missing === intent.id">Inspection evidence <input v-model="inspection" required maxlength="500"></label>
      <button :disabled="busy || (Boolean(missing) && !enabled)">{{ missing ? 'Close missing allocation' : 'Check allocation receipt' }}</button>
    </form>
    <p v-if="storageError" class="warning" role="alert">Workbench could not verify the local allocation journal.</p>
  </section>
</template>

<style scoped>
.allocation-form {padding:12px 16px}
.allocation-form fieldset {border:0;padding:0}
</style>
