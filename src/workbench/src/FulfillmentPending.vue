<script setup lang="ts">
import { ref, watch } from 'vue'
import { ApiFailure, explain } from './api'
import type { useFulfillmentCommand } from './useFulfillmentCommand'

const props = defineProps<{ journal: ReturnType<typeof useFulfillmentCommand>; enabled: boolean }>()
const { pending, busy, storageError, recover, close } = props.journal
const emit = defineEmits<{ confirmed:[string]; failure:[unknown] }>()
const reason = ref(''), message = ref(''), missing = ref(false)
watch(() => pending.value?.id, () => { reason.value=''; message.value=''; missing.value=false })

async function resolve(inspected: boolean) {
  if (inspected && (!missing.value || !reason.value.trim())) return
  try {
    const receipt = inspected ? await close(reason.value.trim()) : await recover()
    if (receipt) emit('confirmed',receipt.commandId)
  } catch (e) {
    missing.value = e instanceof ApiFailure && e.status===404 && e.detail?.code==='fulfillment_receipt_missing'
    message.value = missing.value ? 'No receipt exists for this command. Inspect the current order and physical stock before recording a reconciliation.' : explain(e)
    emit('failure',e)
  }
}
</script>

<template>
  <p v-if="storageError" role="alert" class="warning">The local command journal is unavailable. Restore access to it and reload before submitting another action.</p>
  <section v-if="pending && !busy" class="panel" aria-label="Pending fulfillment command">
    <header class="panel-head"><h2>Pending fulfillment command</h2></header>
    <div class="body">
      <p>Check {{ pending.kind }} command {{ pending.id }} before recording another action.</p>
      <button :disabled="storageError || !enabled" @click="resolve(false)">Check saved command</button>
      <p v-if="message" role="status">{{ message }}</p>
      <form v-if="missing" @submit.prevent="resolve(true)"><label>Reconciliation reason<input v-model="reason" required maxlength="500"></label>
        <button :disabled="storageError || !enabled">Record reconciliation</button></form>
    </div>
  </section>
</template>

<style scoped>
.body{padding:14px 16px;display:grid;gap:10px;justify-items:start;overflow-wrap:anywhere}form,label{display:grid;gap:6px}
</style>
