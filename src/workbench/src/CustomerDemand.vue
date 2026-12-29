<script setup lang="ts">
import { nextTick, ref, shallowRef, watch } from 'vue'
import { api, explain, type DemandCommand } from './api'
import CustomerDemandLine from './CustomerDemandLine.vue'

const props = defineProps<{
  workspaceId: string; orderId: string; refreshKey: number; enabled: boolean
  dispatch: (command: DemandCommand) => Promise<unknown>
}>()
const emit = defineEmits<{ failure: [unknown] }>()
const page = shallowRef<Awaited<ReturnType<typeof api.customerDemand>>>()
const reading = ref(false)
const sending = ref(false)
const error = ref('')
const refresh = ref(0)
const heading = ref<HTMLElement>()

watch([() => props.refreshKey, refresh], async (_, __, clean) => {
  let active = true
  clean(() => { active = false })
  reading.value = true
  error.value = ''
  try {
    const result = await api.customerDemand(props.workspaceId, props.orderId)
    if (active) page.value = result
  } catch (reason) {
    if (active) { error.value = explain(reason); emit('failure', reason) }
  } finally {
    if (active) reading.value = false
  }
}, { immediate: true })

async function reassign(command: DemandCommand) {
  if (reading.value || sending.value || error.value || !props.enabled) return
  sending.value = true
  try { await props.dispatch(command) }
  finally {
    sending.value = false
    ++refresh.value
    await nextTick()
    heading.value?.focus()
  }
}
</script>

<template>
  <div class="demand-page">
    <a class="back" :href="'#order-discovery/' + orderId">Back to order {{ orderId }}</a>
    <p v-if="reading" role="status">Reading customer demand…</p>
    <div v-if="error" class="warning" role="alert">
      <p>{{ error }} <span v-if="page">Showing the last verified demand.</span></p>
      <button :disabled="reading" @click="++refresh">Retry demand read</button>
    </div>
    <template v-if="page">
      <section class="panel" aria-label="Current order demand">
        <header class="panel-head"><h2 ref="heading" tabindex="-1">Current order demand</h2></header>
        <p class="order-state">Order {{ orderId }} · Accepted revision {{ page.revision }} · {{ page.providerStatus }}</p>
        <p v-if="page.protection" class="order-state">
          <a :href="'#fulfillment/' + orderId">{{ page.protection.quantity }} reserved from opening stock</a>
          · Listing {{ page.protection.inventoryId }} · Bin {{ page.protection.binCode }}. Fulfillment is on hold.
        </p>
        <p v-if="!page.lines.length" class="empty">No buyer lines recorded for this order.</p>
      </section>
      <CustomerDemandLine v-for="line in page.lines" :key="line.inventoryId" :line="line"
        :order-id="orderId" :workspace-id="workspaceId" :revision="page.revision"
        :opening="page.protection?.inventoryId === line.inventoryId ? page.protection.quantity : undefined"
        :enabled="enabled && !page.protection && !reading && !sending && !error" @reassign="reassign" />
    </template>
  </div>
</template>

<style scoped>
.demand-page { display: grid; gap: 16px; overflow-wrap: anywhere }
.back { justify-self: start; padding-block: 4px; color: #225737; font-size: 13px; font-weight: 620 }
.order-state { padding: 0 16px 14px; font-size: 14px }
</style>
