<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import type { Catalog, Location } from './api'
import { binLockLabel, matchesBinLock } from './binLocks'
import type { BinLockManager } from './useBinLocks'
import { useStorageOccupancy } from './storageOccupancy'
import StorageLockHistory from './StorageLockHistory.vue'
import StorageOccupancyFigures from './StorageOccupancyFigures.vue'

const props = defineProps<{
  manager: BinLockManager; location: Location; catalog: Catalog[]; archived?: boolean; enabled: boolean;
  workspaceId: string; asOf: string; connected: boolean; occupancyReady: boolean; pieceLimit?: number | null
}>()
const emit = defineEmits<{ failure: [reason: unknown] }>()
const { snapshot, byId, loading, ready, error, refresh, saving, pending, problem, notice, editedId, retry, save } = props.manager
const row = computed(() => byId.value.get(props.location.id))
const lock = computed(() => row.value?.part)
const policy = computed(() => snapshot.value?.policy)
const canChange = computed(() => props.enabled && ready.value && !pending.value)
const canLock = computed(() => canChange.value && props.archived === false && policy.value?.enabled && !lock.value)
const editor = ref<'lock' | 'unlock'>()
const measuredOpen = ref(false)
const occupancy = useStorageOccupancy(() => props.workspaceId, () => measuredOpen.value || editor.value === 'lock',
  () => props.occupancyReady && props.archived === false, () => props.asOf, () => props.location,
  row => row.revision === props.location.revision && row.code === props.location.code, reason => emit('failure', reason))
const measured = computed(() => occupancy.snapshot.value?.bins[0])
const query = ref(''), issue = ref('')
const search = ref<HTMLInputElement>(), start = ref<HTMLButtonElement>()
const limit = ref(12), choices = ref<HTMLElement>()
const selected = shallowRef<Catalog>()
const eligible = computed(() => props.catalog.filter(item =>
  item.integrationEligible && item.itemType === 'part' && item.colorState === 'known' && item.colorId !== null))
const counts = computed(() => {
  const current = new Map(eligible.value.map(item => [item.id, item]))
  const byPart = new Map<string, number>()
  for (const choice of measured.value?.lockChoices ?? []) {
    const item = current.get(choice.part.catalogId)
    if (item && matchesBinLock(choice.part, item)) byPart.set(item.id, choice.quantity)
  }
  return byPart
})
const stale = computed(() => selected.value && !eligible.value.some(item =>
  item.id === selected.value?.id && item.revision === selected.value.revision))
const options = computed(() => {
  if (editor.value !== 'lock') return []
  const words = query.value.toLowerCase().trim().split(/\s+/)
  const seen = new Set<string>()
  return eligible.value.filter(item => {
    const text = [item.itemNumber, item.name, item.variant, 'Color ID ' + item.colorId, item.source].join(' ').toLowerCase()
    return words.every(word => text.includes(word))
  }).sort((a, b) => Number(b.itemNumber.toLowerCase() === words[0]) - Number(a.itemNumber.toLowerCase() === words[0]) ||
    (counts.value.get(b.id) ?? 0) - (counts.value.get(a.id) ?? 0)).filter(item => {
    const key = JSON.stringify([item.source, item.itemNumber, item.variant, item.colorId])
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
})
function description(item: Catalog) {
  return binLockLabel({ catalogId: item.id, itemNumber: item.itemNumber, variant: item.variant,
    source: item.source, colorId: item.colorId! })
}
watch(query, () => { limit.value = 12 })
async function more() {
  const first = limit.value
  limit.value += 12
  await nextTick()
  choices.value?.querySelectorAll('button')[first]?.focus()
}
function reset() {
  editor.value = selected.value = undefined
  query.value = issue.value = ''
  limit.value = 12
}
async function edit(action?: 'lock' | 'unlock') {
  reset()
  editor.value = action
  await nextTick()
  if (action === 'lock') search.value?.focus()
  else if (!action) start.value?.focus()
}
watch([() => props.workspaceId, () => props.location.id, () => props.location.revision], () => {
  measuredOpen.value = false
  reset()
})
watch([() => row.value?.version, () => policy.value?.version, () => props.archived], () => {
  if (editor.value) {
    reset()
    issue.value = 'This bin or its lock setting changed. Review it again.'
  }
})
async function confirm() {
  if (!editor.value || !canChange.value) return
  const part = selected.value
  if (editor.value === 'lock' ? !part || stale.value || !canLock.value : !lock.value) return
  const change = { commandId: crypto.randomUUID(), expectedVersion: row.value?.version ?? 0,
    locationId: props.location.id, catalogId: part?.id ?? null, catalogRevision: part?.revision ?? null }
  reset()
  await save(change)
  await nextTick()
  start.value?.focus()
}
</script>

<template>
  <details class="bin-occupancy" :open="measuredOpen" @toggle="measuredOpen = ($event.currentTarget as HTMLDetailsElement).open">
    <summary>Measured capacity</summary>
    <section aria-label="Measured bin capacity">
      <p v-if="archived" role="status">This bin is archived. Measured capacity is available for active bins.</p>
      <p v-else-if="!connected" role="status">Connect to read measured capacity.</p>
      <p v-else-if="occupancy.loading.value || !occupancyReady || archived === undefined" role="status">Checking measured capacity…</p>
      <p v-else-if="occupancy.error.value || occupancy.stale.value" role="alert" class="warning">
        {{ occupancy.stale.value ? 'The bin changed. Refresh the workspace to verify capacity.' : occupancy.error.value }}
        <button type="button" @click="occupancy.refresh">Retry measured capacity</button></p>
      <template v-else-if="measured && occupancy.snapshot.value">
        <p v-if="measured.storageType === 'container'">Grouping location
          <strong v-if="measured.quantity" class="warning"> · Review {{ measured.quantity }} pieces still recorded here</strong>
        </p>
        <StorageOccupancyFigures v-else :figures="measured" :packing="occupancy.snapshot.value.packingMode"
          :ceiling="occupancy.snapshot.value.maxFillPercent" :piece-limit="pieceLimit" />
      </template>
      <p v-else role="status">No measured capacity record is available for this bin.</p>
    </section>
  </details>
  <section class="bin-lock" aria-label="Bin lock">
    <h3>Bin lock</h3>
    <p v-if="error" class="warning" role="alert">{{ error }} <button type="button" :disabled="loading || saving" @click="refresh">Reload bin locks</button></p>
    <p v-else-if="!policy" role="status">{{ loading ? 'Reading bin lock…' : 'Connect to read the bin lock.' }}</p>
    <template v-else>
      <p v-if="lock"><strong>{{ policy.enabled ? 'Locked to' : 'Saved lock' }}</strong> · {{ binLockLabel(lock) }}</p>
      <p v-else>No lock assigned.</p>
      <StorageLockHistory v-if="lock && row" :key="row.commandId" :part="lock" :version="row.version"
        :location-id="location.id" :workspace-id="workspaceId" :as-of="asOf" :ready="connected && ready && occupancyReady"
        @failure="emit('failure', $event)" />
      <p v-if="!policy.enabled">Bin locks are off. <a href="#settings">Open Settings</a> to enforce saved locks.</p>
      <p v-else-if="archived && !lock">Archived bins cannot receive a new lock.</p>
      <p v-if="issue" role="alert" class="warning">{{ issue }}</p>
      <template v-if="!editor && !pending">
        <button v-if="lock" ref="start" type="button" :disabled="!canChange" @click="edit('unlock')">Unlock bin</button>
        <button v-else-if="policy.enabled && archived === false" ref="start" type="button" :disabled="!canLock" @click="edit('lock')">Set bin lock</button>
      </template>
      <template v-if="editor === 'lock'">
        <label>Find a part<input ref="search" v-model="query" type="search" autocomplete="off"
          placeholder="Part, color ID or source" @input="selected = undefined"></label>
        <p v-if="occupancy.loading.value" role="status">Checking parts already in this bin…</p>
        <p v-else-if="occupancy.error.value || occupancy.stale.value" role="status">Current bin quantities are unavailable.
          <button type="button" @click="occupancy.refresh">Retry bin quantities</button></p>
        <p v-else-if="counts.size && !query.trim()">Parts already in this bin appear in quantity order.</p>
        <p v-if="!eligible.length">A lock needs a confirmed catalog part with a known color.</p>
        <p v-else-if="!options.length">No matching parts.</p>
        <div v-else ref="choices" class="choices">
          <button v-for="item of options.slice(0, limit)" :key="item.id" type="button" :aria-pressed="selected?.id === item.id"
            @click="selected = item"><strong>{{ item.name }}</strong><small>{{ description(item) }}</small>
            <small v-if="counts.has(item.id)">{{ counts.get(item.id) }} pieces in this bin</small></button>
        </div>
        <button v-if="options.length > limit" type="button" @click="more">Show more parts ({{ options.length - limit }} remaining)</button>
        <p v-if="stale" class="warning" role="alert">The catalog entry changed. Select the part again.</p>
        <p v-else-if="selected">Lock <strong>{{ location.code }}</strong> to {{ description(selected) }} for both new and used pieces.
          Existing stock stays in place.</p>
      </template>
      <p v-else-if="editor === 'unlock'">Remove this assignment from <strong>{{ location.code }}</strong>?
        The bin will accept other parts and colors when active.</p>
      <div v-if="editor" class="actions">
        <button type="button" @click="edit()">Cancel</button>
        <button type="button" class="primary" :disabled="editor === 'lock' ? !canLock || !selected || stale : !canChange" @click="confirm">
          {{ editor === 'lock' ? 'Lock bin' : 'Confirm unlock' }}
        </button>
      </div>
    </template>
    <template v-if="editedId === location.id && !editor">
      <p v-if="problem" class="warning" role="alert">{{ problem }}</p>
      <p v-else-if="notice" role="status">{{ notice }}</p>
      <p v-else-if="saving || (pending && loading)" role="status">Confirming bin lock…</p>
      <p v-else-if="pending" class="warning" role="alert">The bin lock change is unconfirmed.
        <button type="button" :disabled="!enabled" @click="retry">Retry same change</button>
      </p>
    </template>
    <p v-else-if="pending">Review the pending change in the other bin first.</p>
  </section>
</template>

<style scoped>
.bin-occupancy { margin: .65rem 1rem; border: 1px solid var(--line); border-radius: .4rem; overflow-wrap: anywhere }
.bin-occupancy summary { cursor: pointer; padding: .55rem .7rem; font-weight: 650 }
.bin-occupancy section { padding: .15rem .7rem .65rem }
.bin-occupancy p { margin: 0 }
.bin-lock{display:grid;gap:.55rem;min-width:0;grid-template-columns:minmax(0,1fr);padding:1rem;border-top:1px solid var(--line);overflow-wrap:anywhere;font-size:.9rem}
.bin-lock :is(h3,p){margin:0}.bin-lock a{color:#355340}
.bin-lock>button{justify-self:start}
label,.choices{display:grid;gap:.3rem;min-width:0}
input{min-width:0;width:100%;padding:.5rem;border:1px solid #a6b0a5;border-radius:5px;background:var(--surface)}
.choices{max-height:12rem;overflow:auto;padding:.3rem}
.choices button{text-align:left;white-space:normal;min-width:0;overflow-wrap:anywhere}
.choices button[aria-pressed=true]{background:#e4efe5;border-color:#286448}
.choices small{display:block;color:var(--muted);font-weight:450}
</style>
