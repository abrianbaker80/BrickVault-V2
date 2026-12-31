<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ApiFailure, ContractFailure, explain } from './api'
import { openPlan, partDescription, useLabels, type Project } from './buildProjects'
import { minorText, scaledMinor } from './minorAmounts'
import { time } from './presentation'
import ProjectResaleShares from './ProjectResaleShares.vue'
import { money } from './receiving'
import type { components } from './schema'
import { materialHoldsMatch, materialTotals, readProjectMaterialCosts } from './projectCosts'

const props = defineProps<{ project: Project; workspaceId: string; enabled: boolean }>()
const emit = defineEmits<{ failure: [unknown]; refresh: [] }>()
type Preview = components['schemas']['ProjectMaterialCosts']
const preview = shallowRef<Preview>()
type Sale = { amount: number; currency: string }
const applied = shallowRef<Sale>()
const saleCurrency = ref('')
const resale = computed(() => openPlan(props.project) && props.project.workflow?.permanentUse === 'resale')

// A share is usable only if both the proceeds and the exact material
// amounts reconcile to this read. Keep estimates out of recorded sales.
function verifySale(result: Preview, requested?: Sale) {
  const split = result.resale
  if (!requested) {
    if (split) throw new ContractFailure()
    return
  }
  if (!split || split.currency !== requested.currency || split.saleMinor !== requested.amount) throw new ContractFailure()
  const rows = split.purchases
  if (split.reason !== 'allocated') {
    if (rows.length || split.unallocatedMinor !== split.saleMinor) throw new ContractFailure()
    return
  }
  if (result.openingMaterials?.length || split.unallocatedMinor || !rows.length || new Set(rows.map(row => row.purchaseId)).size !== rows.length ||
      rows.reduce((sum, row) => sum + row.shareMinor, 0) !== split.saleMinor ||
      result.receipts.some(row => row.reviewQuantity || row.untrackedMaterials || !row.adjustmentsComplete ||
        row.currency !== split.currency || row.itemCostMinor === null)) throw new ContractFailure()
  const total = result.receipts.reduce((sum, row) => sum + scaledMinor(row.itemCostMinor!) + scaledMinor(row.adjustmentMinor), 0n)
  if (total <= 0n || rows.reduce((sum, row) => sum + scaledMinor(row.materialMinor), 0n) !== total) throw new ContractFailure()
}
function calculate(amount: number, currency: string) {
  applied.value = { amount, currency }
  void load()
}
const opened = ref(false), loading = ref(false), changed = ref(false), error = ref('')
const byHold = computed(() => new Map(props.project.lines.flatMap(line =>
  line.holds.map(hold => [hold.holdId, { hold, item: line.catalog }] as const))))
const byOpeningHold = computed(() => new Map(props.project.lines.flatMap(line =>
  (line.openingReservations ?? []).map(hold => [hold.holdId, { hold, item: line.catalog }] as const))))
const totals = computed(() => materialTotals(preview.value?.receipts ?? []))
const openingRows = computed(() => (preview.value?.openingMaterials ?? []).flatMap(row => {
  const reference = byOpeningHold.value.get(row.holdId)
  return reference ? [{ ...row, ...reference }] : []
}))
const excluded = computed(() => preview.value?.receipts.reduce((sum, row) => sum + row.reviewQuantity, 0) ?? 0)

let generation = 0
function close() {
  generation++
  opened.value = loading.value = changed.value = false
  applied.value = undefined
  saleCurrency.value = ''
  preview.value = undefined
  error.value = ''
}
// Polling replaces the snapshot and temporarily disables actions. Keep the
// timestamped estimate and focus until its project or hold evidence changes.
const evidence = computed(() => JSON.stringify([props.workspaceId, props.project.id, props.project.revision,
  props.project.commandId, props.project.lines.flatMap(line => line.holds),
  props.project.lines.flatMap(line => line.openingReservations ?? [])]))
watch(evidence, close, { flush: 'sync' })
onBeforeUnmount(close)
async function load() {
  if (!props.enabled || loading.value) return
  const request = ++generation
  opened.value = loading.value = true
  changed.value = false
  error.value = ''
  preview.value = undefined
  try {
    const { id, revision } = props.project
    const sale = applied.value
    const result = await readProjectMaterialCosts(props.workspaceId, id, revision, sale)
    if (request !== generation) return
    // Invoice changes can advance purchase revisions without changing held quantities.
    if (!materialHoldsMatch(props.project, result)) changed.value = true
    else {
      verifySale(result, sale)
      const currencies = [...new Set([...result.receipts, ...(result.openingMaterials ?? [])].map(row => row.currency))]
      saleCurrency.value = currencies.length === 1 ? currencies[0] : 'USD'
      preview.value = result
    }
  } catch (reason) {
    if (request !== generation) return
    if (reason instanceof ApiFailure && reason.status === 409) changed.value = true
    else {
      error.value = explain(reason)
      emit('failure', reason)
    }
  } finally { if (request === generation) loading.value = false }
}
</script>

<template>
  <section v-if="byHold.size || byOpeningHold.size || resale" aria-label="Material costs" class="costs">
    <button v-if="!opened" type="button" :disabled="!enabled" @click="load">Review material costs</button>
    <template v-else>
      <header>
        <h3>Material costs</h3>
        <button type="button" @click="close">Close costs</button>
      </header>
      <p v-if="changed" role="alert">The plan or protected pieces changed. Refresh projects before reviewing costs again.</p>
      <p v-if="loading" role="status">Checking material costs…</p>
      <p v-if="error" role="alert">{{ error }}</p>
      <template v-if="preview">
        <p v-if="project.workflow">
          <strong>{{ useLabels[project.workflow.permanentUse] }}</strong> ·
          <template v-if="project.workflow.permanentUse === 'personal'">The cost would stay with this build.</template>
          <template v-else-if="project.workflow.permanentUse === 'resale'">The cost would go to one finished item. Listing it is a separate step.</template>
          <template v-else>Choose how to use this build before consuming pieces.</template>
        </p>
        <p class="hint">If used next · {{ time(preview.asOf) }}<br />No stock or cost has moved.
          <span v-if="byHold.size"> Other builds can draw on the same receipt costs. Review each build separately.</span>
        </p>
        <p v-if="!byHold.size && !byOpeningHold.size">No pieces reserved for this build.</p>
        <p v-if="excluded" class="warning">{{ excluded }} held {{ excluded === 1 ? 'piece' : 'pieces' }} excluded pending review.</p>
        <div v-for="[currency, row] in totals" :key="currency" class="total">
          <strong v-if="!row.incomplete && !row.untracked && !row.unknown">{{ money(minorText(row.known + row.adjustments), currency) }} {{ openingRows.length ? 'estimated receipt cost' : 'estimated cost' }}</strong>
          <strong v-else>{{ currency }} · {{ openingRows.length ? 'Incomplete receipt cost' : 'Incomplete cost' }}</strong>
          <span v-if="row.units > row.unknown">Known item cost · {{ money(minorText(row.known), currency) }} for {{ row.units - row.unknown }} of {{ row.units }}</span>
          <span v-if="row.unknown">Unknown item cost · {{ row.unknown }} of {{ row.units }}</span>
          <span v-if="row.adjustments !== 0n">Known adjustments · {{ money(minorText(row.adjustments), currency) }}</span>
          <span v-if="row.untracked" class="warning">One or more repair parts have no recorded purchase. Only tracked costs are shown.</span>
          <span v-if="row.incomplete" class="warning">Some invoice charges are unresolved.</span>
        </div>
        <ul v-if="preview.receipts.length">
          <li v-for="row in preview.receipts" :key="row.deliveryId">
            <strong>{{ row.holds[0].purchaseReference }} · {{ row.holds[0].deliveryReference }}</strong>
            <div v-for="hold in row.holds" :key="hold.holdId" class="material">
              <span>{{ hold.code }} × {{ hold.remainingQuantity }}{{ hold.credited ? '' : ' · Excluded' }}</span>
              <template v-if="byHold.has(hold.holdId)">
                <span>{{ byHold.get(hold.holdId)!.item.itemNumber }} · {{ byHold.get(hold.holdId)!.item.name }}</span>
                <span class="hint">{{ partDescription(byHold.get(hold.holdId)!.item) }}</span>
              </template>
            </div>
            <span v-if="row.quantity">{{ row.quantity }} included · {{ row.itemCostMinor === null ? 'Unknown item cost' : money(row.itemCostMinor, row.currency) + ' item cost' }}</span>
            <span v-if="row.adjustmentMinor !== '0'">Known adjustments · {{ money(row.adjustmentMinor, row.currency) }}</span>
            <span v-if="row.untrackedMaterials" class="warning">Includes untracked repair parts.</span>
            <span v-if="row.quantity && !row.adjustmentsComplete" class="warning">Check invoice allocations.</span>
          </li>
        </ul>
        <section v-if="openingRows.length" class="opening-basis" aria-label="Opening stock basis">
          <h4>Opening stock basis</h4>
          <p class="hint">The owner declared this basis when opening stock was admitted. It carries no purchase reference.</p>
          <ul role="list">
            <li v-for="row in openingRows" :key="row.holdId">
              <strong>{{ row.hold.binCode }} × {{ row.quantity }} · {{ row.item.itemNumber }} · {{ row.item.name }}</strong>
              <span>Owner-declared basis · {{ money(row.itemCostMinor, row.currency) }}</span>
              <span v-if="!row.credited" class="warning">Excluded pending review</span>
            </li>
          </ul>
        </section>
      </template>
      <ProjectResaleShares v-if="resale && saleCurrency && !changed"
        :default-currency="saleCurrency" :enabled="enabled && !loading" :result="applied ? preview?.resale : undefined"
        :opening-materials="byOpeningHold.size > 0"
        @calculate="calculate" @clear="applied = undefined" />
      <button v-if="changed" type="button" :disabled="!enabled" @click="emit('refresh')">Refresh projects</button>
      <button v-else type="button" :aria-disabled="loading || !enabled" @click="load">Refresh costs</button>
    </template>
  </section>
</template>

<style scoped>
.costs { display: grid; gap: .7rem; padding: 1rem; overflow-wrap: anywhere }
header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .5rem }
button { justify-self: start }
button[aria-disabled=true] { opacity: .65; cursor: wait }
.material { display: grid; gap: .2rem; padding-left: .6rem; border-left: 3px solid var(--line) }
ul, h3, h4, p { margin: 0; padding: 0 }
.total, li { display: grid; gap: .3rem }
.opening-basis { display: grid; gap: .45rem }
.total { padding: .7rem; background: var(--surface-muted, #f1f5f4); border-radius: .5rem }
li { border-top: 1px solid var(--line); padding: .6rem 0 }
.hint { color: var(--muted); font-size: .9rem }
.warning { color: #854213 }
</style>
