<script setup lang="ts">
import { ref } from 'vue'
import { explain } from './api'
import { useFulfillmentCommand } from './useFulfillmentCommand'

const props = defineProps<{ workspaceId: string; csrf: string; orderId: string; revision: number; enabled: boolean; date: string }>()
const emit = defineEmits<{ saved: []; failure: [unknown] }>()
const journal = useFulfillmentCommand(props)
const kind = ref('marketplace-fee')
const currency = ref('')
const amount = ref('')
const effectiveDate = ref(props.date)
const externalReference = ref('')
const evidence = ref('')
const error = ref('')
const success = ref('')
const closure = ref('')
const closeReview = ref(false)

async function save() {
  if (!props.enabled || journal.busy.value || journal.pending.value) return
  error.value = ''; success.value = ''
  if (!/^\d+(?:\.\d{1,4})?$/.test(amount.value) || Number(amount.value) >= 1e9) {
    error.value = 'Enter an observed nonnegative amount with up to four decimal places.'; return
  }
  try {
    await journal.submit('financials/settlement', 'financial-settlement', {
      orderId: props.orderId, expectedRevision: props.revision, kind: kind.value,
      currency: currency.value.trim().toUpperCase(), amount: Number(amount.value), effectiveDate: effectiveDate.value,
      externalReference: externalReference.value.trim(), evidence: evidence.value.trim()
    })
    success.value = 'Settlement evidence saved.'
    amount.value = ''; externalReference.value = ''; evidence.value = ''
    emit('saved')
  } catch (reason) { error.value = explain(reason); emit('failure', reason) }
}

async function recover() {
  error.value = ''; success.value = ''
  try {
    const receipt = await (closeReview.value ? journal.close(closure.value.trim()) : journal.recover())
    if (receipt) {
      success.value = receipt.kind === 'financial-settlement' ? 'Settlement evidence saved.' : 'Pending entry closed.'
      closeReview.value = false; closure.value = ''; emit('saved')
    }
  } catch (reason) { error.value = explain(reason); emit('failure', reason) }
}
</script>

<template>
  <form class="finance-form" @submit.prevent="save">
    <fieldset class="fields" :disabled="!enabled || journal.busy.value || Boolean(journal.pending.value) || journal.storageError.value">
      <label>Evidence type
        <select v-model="kind">
          <option value="marketplace-fee">Marketplace fee</option><option value="payment-fee">Payment fee</option>
          <option value="seller-other">Other seller proceeds</option><option value="other-expense">Other order expense</option>
          <option value="pass-through">Marketplace-collected pass-through</option>
        </select>
      </label>
      <label>Currency <input v-model="currency" required pattern="[A-Za-z]{3}" maxlength="3" autocomplete="off"></label>
      <label>Observed amount <input v-model="amount" required inputmode="decimal"></label>
      <label>Effective date <input v-model="effectiveDate" required type="date" :max="date"></label>
      <label class="span">Statement reference <input v-model="externalReference" required maxlength="160"></label>
      <label class="span">Evidence <input v-model="evidence" required maxlength="500"></label>
      <div class="actions"><button class="primary">Save settlement evidence</button></div>
    </fieldset>
    <p v-if="success" role="status">{{ success }}</p>
    <p v-if="error" class="warning" role="alert">{{ error }}</p>
    <p v-if="journal.storageError.value" class="warning" role="alert">Workbench could not verify the local command journal.</p>
  </form>
  <form v-if="journal.pending.value" class="finance-form" @submit.prevent="recover">
    <p role="status">Check the receipt before entering this transaction again.</p>
    <label v-if="closeReview">Inspection evidence <input v-model="closure" required maxlength="500"></label>
    <div class="actions">
      <button type="submit" :disabled="journal.busy.value || (closeReview && !enabled)">{{ closeReview ? 'Close after inspection' : 'Check saved receipt' }}</button>
      <button type="button" :disabled="!enabled || journal.busy.value" @click="closeReview = !closeReview">
        {{ closeReview ? 'Cancel' : 'Review missing receipt' }}
      </button>
    </div>
  </form>
</template>

<style scoped>
.finance-form {padding: 12px 16px}
.finance-form fieldset {border: 0; padding: 0}
.finance-form p {margin: 10px 0 0}
</style>
