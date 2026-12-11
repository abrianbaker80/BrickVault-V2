<script setup lang="ts">
import { computed, nextTick, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import type { Dispatch, ReceivingWorkspace, Workspace } from './api'
import { explain } from './api'
import ReceivingTask from './ReceivingTask.vue'
import ReceivingBalance from './ReceivingBalance.vue'
import IntakeStationManagement from './IntakeStationManagement.vue'
import { openStations, type Station } from './intakeStation'
import { parseMoney } from './receiving'

const props = defineProps<{ stock: ReceivingWorkspace; workspace: Workspace; workspaceId: string; csrf: string; ready: boolean; enabled: boolean; uncertain: boolean; dispatch: Dispatch }>()
const emit = defineEmits<{ failure: [reason: unknown]; refresh: [] }>()
const routeId = () => window.location.hash.startsWith('#receiving/') ? window.location.hash.slice('#receiving/'.length) : ''
const selected = ref(routeId())
const purchase = computed(() => props.stock.purchases.find(p => p.id === selected.value))
const adding = ref(false)
const reference = ref('')
const source = ref('')
const currency = ref('')
const ordered = ref<number>()
const charge = ref('')
const issue = ref('')
const first = ref<HTMLInputElement>()
const intakeContext = computed(() => ({ workspaceId: props.workspaceId, csrf: props.csrf }))
const stations = ref<Station[]>([])
const stationRead = ref(false), stationError = ref('')
const references = computed(() => new Map(props.stock.purchases.flatMap(p => p.deliveries.map(d => [d.id, d.reference] as const))))
let readingStations = false
let stationGeneration = 0
let stationTimer: number | undefined
async function refreshStations() {
  if (!props.ready || readingStations) return
  readingStations = true
  const request = ++stationGeneration
  try {
    const directory = await openStations(props.workspaceId)
    if (request !== stationGeneration) return
    stations.value = directory
    stationRead.value = true
    stationError.value = ''
  } catch (error) {
    if (request === stationGeneration) {
      stationRead.value = false
      stationError.value = explain(error)
      emit('failure', error)
    }
  } finally {
    if (request === stationGeneration) readingStations = false
  }
}
function select(id: string) {
  selected.value = id
  history.replaceState(history.state, '', '#receiving/' + id)
  adding.value = false
}
function selectDefault() {
  if (!selected.value && props.stock.complete && props.stock.purchases.length) select(props.stock.purchases[0].id)
}
function readSelection() {
  if (!/^#receiving(?:\/|$)/.test(window.location.hash)) return
  selected.value = routeId()
  adding.value = false
  selectDefault()
}
onMounted(() => {
  window.addEventListener('hashchange', readSelection)
  stationTimer = window.setInterval(() => {
    if (document.visibilityState === 'visible') void refreshStations()
  }, 8000)
})
onBeforeUnmount(() => {
  window.removeEventListener('hashchange', readSelection)
  window.clearInterval(stationTimer)
  ++stationGeneration
})
watch([() => props.ready, () => props.workspaceId], () => {
  ++stationGeneration
  readingStations = false
  stationRead.value = false
  if (props.ready) void refreshStations()
}, { immediate: true })
watch(() => props.stock, selectDefault, { immediate: true })
async function openPurchase() {
  adding.value = true
  issue.value = ''; reference.value = ''; source.value = ''; currency.value = ''; ordered.value = undefined; charge.value = ''
  await nextTick()
  first.value?.focus()
}
watch(() => props.uncertain, pending => { if (pending) adding.value = false })
async function savePurchase() {
  issue.value = ''
  if (!props.enabled || !ordered.value) return
  const iso = currency.value.trim().toUpperCase()
  let pendingChargeMinor: number | null
  try { pendingChargeMinor = !props.stock.invoiceSupported && charge.value.trim() ? parseMoney(charge.value, iso) : null }
  catch (error) { issue.value = (error as Error).message; return }
  const result = await props.dispatch({ kind: 'purchase', workspaceId: props.workspaceId, body: {
    commandId: crypto.randomUUID(), expectedRevision: 0, reference: reference.value.trim(),
    source: source.value.trim(), currency: iso, orderedQuantity: ordered.value, pendingChargeMinor,
    ...(pendingChargeMinor !== null && props.stock.receiptPrecisionSupported ? { amountScaleVersion: 1 as const } : {})
  } })
  if (result) select(result.entityId)
}
</script>
<template>
  <section class="panel receiving-picker" aria-label="Purchase selection">
    <label v-if="stock.purchases.length">Purchase
      <select :value="purchase?.id || ''" @change="select(($event.target as HTMLSelectElement).value)">
        <option v-if="!purchase" value="" disabled>Choose a purchase</option>
        <option v-for="p in stock.purchases" :key="p.id" :value="p.id">{{ p.reference }} · {{ p.source }}</option>
      </select>
    </label>
    <div v-else><h2>{{ stock.complete ? 'No purchases yet' : 'No purchases in this read' }}</h2><p>Record a purchase to start receiving its deliveries.</p></div>
    <button type="button" class="primary add" :disabled="!enabled || adding" @click="openPurchase"><span aria-hidden="true">+</span> New purchase</button>
  </section>
  <IntakeStationManagement :context="intakeContext" :ready="ready && stationRead" :stations="stations"
    :directory-error="stationError" :references="references" @refresh="refreshStations" @failure="emit('failure',$event)" />
  <p v-if="selected && !purchase" role="status" class="warning">The selected purchase is unavailable in this read.</p>
  <section v-if="adding" class="panel purchase-form" role="region" aria-labelledby="new-purchase">
    <header class="panel-head"><h2 id="new-purchase">New purchase</h2></header>
    <form class="form-body" @submit.prevent="savePurchase">
      <fieldset class="fields" :disabled="!enabled">
        <label>Purchase reference<input ref="first" v-model="reference" required maxlength="64" /></label>
        <label>Purchase source<input v-model="source" required maxlength="160" /></label>
        <label>Ordered quantity<input v-model="ordered" type="number" inputmode="numeric" min="1" max="1000000" required /></label>
        <label>Currency code<input v-model="currency" pattern="[A-Za-z]{3}" maxlength="3" placeholder="USD" required /></label>
        <template v-if="!stock.invoiceSupported">
          <label>Unallocated purchase charge<input v-model="charge" inputmode="decimal" aria-describedby="charge-hint" /></label>
          <p id="charge-hint" class="field-hint">Leave blank if unknown. The charge stays separate from item costs.</p>
        </template>
      </fieldset>
      <p v-if="issue" role="alert" class="warning">{{ issue }}</p>
      <div class="actions"><button type="button" @click="adding = false">Cancel</button><button class="primary" :disabled="!enabled">Save purchase</button></div>
    </form>
  </section>
  <div v-else-if="purchase" class="receiving-grid">
    <ReceivingTask :key="purchase.id" :purchase="purchase" :stock="stock" :workspace="workspace" :workspace-id="workspaceId" :enabled="enabled" :dispatch="dispatch"
      :stations="stations" :intake-context="intakeContext" :intake-ready="ready && stationRead" @failure="emit('failure',$event)" />
    <ReceivingBalance :key="purchase.id" :purchase="purchase" :stock="stock" :catalog="workspace.catalog" :workspace-id="workspaceId"
      :ready="ready && stock.complete && workspace.complete" :enabled="enabled" :uncertain="uncertain" :dispatch="dispatch"
      :stations="stations" :intake-context="intakeContext" :intake-ready="ready && stationRead" @refresh-stations="refreshStations"
      @failure="emit('failure', $event)" @refresh="emit('refresh')" />
  </div>
</template>
