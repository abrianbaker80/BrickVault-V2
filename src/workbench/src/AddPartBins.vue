<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import type { Catalog, Location } from './api'
import type { AddPartDestination } from './addPart'
import { capacityLabel, exceedsCapacity } from './binCapacity'
import { sameLabel } from './binLabels'
import { useBinRegistry } from './useBinRegistry'
import { useDestinationLock } from './useDestinationLock'
import { useStoragePlacement } from './useStoragePlacement'
import { useRankedBins } from './useRankedBins'
import RankedBinCards from './RankedBinCards.vue'
import StorageCapacityBrowser from './StorageCapacityBrowser.vue'
import StoragePlacementStatus from './StoragePlacementStatus.vue'

const props = defineProps<{ workspaceId: string; catalog?: Catalog; quantity?: number; connected: boolean; asOf: string; reset: number }>()
const emit = defineEmits<{ choice: [bin: AddPartDestination | undefined]; failure: [unknown] }>()
const selected = defineModel<string>({ default: '' })
const filter = ref(''), scan = ref(''), scanField = ref<HTMLInputElement>()
const scanCode = computed(() => scan.value.trim())
const bins = useBinRegistry(() => [scanCode.value])
const active = computed(() => bins.destinations.value)
const chosen = computed(() => active.value.find(bin => bin.id === selected.value))
const rows = computed(() => bins.rows.value)
const matches = computed(() => {
  const query = filter.value.trim().toUpperCase()
  return active.value.filter(bin => (bin.code + ' ' + bin.name).toUpperCase().includes(query)).slice(0, 10)
})
const scanBin = computed(() => active.value.find(bin => bins.matches(bin, scanCode.value)))
const scanPending = computed(() => !!scanCode.value && bins.pending(scanCode.value))
const historical = computed(() => !!scanCode.value && scanBin.value?.id === chosen.value?.id && !!chosen.value &&
  !sameLabel(scanCode.value, chosen.value.code))
const invalidScan = computed(() => !!scanCode.value && (!scanBin.value || scanBin.value.id !== chosen.value?.id))
const full = computed(() => !!chosen.value && exceedsCapacity(rows.value.get(chosen.value.id), props.quantity ?? 0))
const lock = useDestinationLock(() => props.workspaceId, () => props.connected, reason => emit('failure', reason),
  () => selected.value, () => props.catalog, () => props.asOf)
const placement = useStoragePlacement(() => props.workspaceId, () => props.connected,
  () => chosen.value?.id ?? '', () => props.catalog?.id, () => props.catalog?.revision, () => props.quantity,
  () => props.asOf, reason => emit('failure', reason))
const ranking = useRankedBins(() => props.workspaceId, () => props.catalog, () => props.quantity,
  () => props.connected, lock, reason => emit('failure', reason))
const requested = shallowRef<{ policy: number; version: number; revision: number }>()
const canLock = computed(() => lock.snapshot.value?.policy.enabled && !!chosen.value && !lock.row.value?.part && props.catalog?.itemType === 'part'
  && props.catalog.colorState === 'known' && props.catalog.colorId !== null && !invalidScan.value && !scanPending.value)
const requestLock = computed({
  get: () => !!requested.value,
  set(checked: boolean) {
    if (!checked) requested.value = undefined
    else if (canLock.value && lock.snapshot.value && props.catalog)
      requested.value = { policy: lock.snapshot.value.policy.version, version: lock.row.value?.version ?? 0, revision: props.catalog.revision }
  }
})
watch([selected, () => props.catalog?.id, () => props.reset, () => props.workspaceId], () => { requested.value = undefined })
const lockChanged = computed(() => !!requested.value && (requested.value.policy !== lock.snapshot.value?.policy.version ||
  requested.value.version !== (lock.row.value?.version ?? 0) || requested.value.revision !== props.catalog?.revision))
const destination = computed(() => props.connected && chosen.value && bins.isActive(chosen.value.id) && !full.value &&
  !invalidScan.value && !scanPending.value && lock.allowed.value && (!requested.value || (canLock.value && !lockChanged.value))
  ? { location: chosen.value, confirmedCode: scanCode.value || chosen.value.code,
      ...(requested.value ? { lockBin: { expectedVersion: requested.value.version } } : {}) } : undefined)
const validChoice = computed(() => placement.allowed.value ? destination.value : undefined)
watch(validChoice, selection => emit('choice', selection), { immediate: true })
watch(() => props.reset, () => { scan.value = ''; filter.value = '' })

function choose(bin: Location) {
  if (selected.value === bin.id) placement.refresh()
  selected.value = bin.id
  scan.value = ''
  filter.value = ''
}
function refreshSuggestions() {
  ranking.refresh()
  placement.refresh()
}
async function confirmScan() {
  const label = scanCode.value
  if (bins.pending(label)) await bins.resolve(label)
  const bin = scanBin.value
  if (scanCode.value === label && bin && bins.isActive(bin.id) && (!chosen.value || chosen.value.id === bin.id)) {
    if (selected.value === bin.id) placement.refresh()
    selected.value = bin.id
  }
}
defineExpose({
  focus: () => scanField.value?.focus(),
  checking: placement.loading,
  destination
})
</script>

<template>
  <section aria-label="Destination bin" class="destination">
    <header><h2>Destination bin</h2><span v-if="chosen" class="selected-code">{{ chosen.code }}</span></header>
    <button v-if="catalog && quantity" class="rerank" type="button" :disabled="!connected || ranking.busy.value" @click="refreshSuggestions">Refresh suggestions</button>
    <p v-if="ranking.busy.value" role="status">Checking active bins…</p>
    <p v-if="ranking.error.value" class="warning" role="status">{{ ranking.error.value }}</p>
    <p v-if="lock.error.value" class="warning" role="status">Could not check bin locks. {{ lock.error.value }}
      <button type="button" @click="lock.refresh()">Retry bin locks</button></p>
    <RankedBinCards :rows="ranking.rows.value" :selected="selected" :scope="[workspaceId, catalog?.id, catalog?.revision, quantity, reset].join('/')"
      :disabled="!bins.confirmed.value"
      :lock-status="lock.lockStatus" @choose="choose" />
    <p v-if="ranking.page.value && !ranking.rows.value.length">No available bins match this item and quantity.</p>
    <StorageCapacityBrowser choosing :key="[workspaceId, reset].join('/')" :workspace-id="workspaceId"
      :as-of="asOf" :connected="connected" :ready="connected && bins.confirmed.value" :locations="active"
      @inspect="choose" @failure="emit('failure', $event)" />
    <div class="bin-inputs">
      <label>Search active bins<input v-model="filter" maxlength="72" placeholder="Bin code or name" autocomplete="off"></label>
      <label>Scan or type bin code<input v-model="scan" ref="scanField" maxlength="48" autocomplete="off" :placeholder="chosen?.code ?? 'Scan bin'"
        @keydown.enter.exact.prevent="confirmScan"></label>
    </div>
    <ul v-if="filter" class="bin-matches" aria-label="Active bins">
      <li v-for="bin in matches" :key="bin.id">
        <button type="button" :aria-pressed="selected === bin.id" @click="choose(bin)"><strong>{{ bin.code }}</strong> · {{ bin.name }}{{ lock.suffix(bin.id) }}</button>
      </li>
    </ul>
    <p v-if="filter && !matches.length">No active bins match.</p>
    <p v-if="chosen" class="capacity">{{ capacityLabel(rows.get(chosen.id)) }}</p>
    <StoragePlacementStatus :placement="placement" />
    <p v-if="chosen && lock.description.value" :class="lock.blocked.value ? 'warning' : 'capacity'" role="status">{{ lock.description.value }}</p>
    <label v-if="canLock || requestLock" class="request-lock">
      <input type="checkbox" v-model="requestLock"> Lock this bin to this part and color on save
    </label>
    <p v-if="lockChanged" class="warning" role="alert">
      The bin lock, setting or part changed. Uncheck the lock request and review the current bin, or choose another bin.
    </p>
    <p v-if="scanPending" role="status">Checking the printed bin label…</p>
    <p v-else-if="invalidScan" class="warning" role="status">
      {{ scanBin ? (chosen ? 'The scanned code belongs to ' + scanBin.code + '. The chosen bin is ' + chosen.code + '.' :
        'Press Enter to choose the scanned bin ' + scanBin.code + '.') : 'The scanned code is not an active bin.' }}
    </p>
    <p v-else-if="historical" role="status">Printed label {{ scanCode }} · Current bin {{ chosen?.code }}</p>
    <p v-if="full" class="warning" role="status">Choose a bin with room for the current quantity.</p>
  </section>
</template>

<style scoped>
.destination{display:grid;gap:.55rem;min-width:0}.destination header{display:flex;justify-content:space-between;align-items:center;gap:.5rem}
.destination h2,.destination p{margin:0}.selected-code{font-weight:750;color:#24573b}
.bin-matches button[aria-pressed=true]{border-color:var(--green,#286448);background:#eaf5ed;color:#173d2b}
.rerank{justify-self:start}.capacity{color:var(--muted)}
.bin-inputs{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,10.5rem),1fr));gap:.5rem}
.bin-inputs label{display:grid;gap:.25rem;min-width:0}.bin-inputs input{min-width:0;width:100%}
.bin-matches{list-style:none;padding:0;margin:0;display:flex;flex-wrap:wrap;gap:.35rem}
.request-lock{display:flex;align-items:center;gap:.5rem}.request-lock input{min-height:0;width:auto}
</style>
