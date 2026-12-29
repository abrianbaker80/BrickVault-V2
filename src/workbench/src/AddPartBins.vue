<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { ContractFailure, explain, type Catalog, type Location } from './api'
import { suggestAddPartBins, type AddPartBins, type AddPartDestination } from './addPart'
import { capacityLabel, exceedsCapacity } from './binCapacity'
import { sameLabel } from './binLabels'
import { useBinRegistry } from './useBinRegistry'
import { useDestinationLock } from './useDestinationLock'
import { useStoragePlacement } from './useStoragePlacement'
import { storageFitLabel } from './storageRules'
import StoragePlacementStatus from './StoragePlacementStatus.vue'

const props = defineProps<{ workspaceId: string; catalog?: Catalog; quantity?: number; connected: boolean; asOf: string; reset: number }>()
const emit = defineEmits<{ choice: [bin: AddPartDestination | undefined]; failure: [unknown] }>()
const selected = defineModel<string>({ default: '' })
const suggestions = shallowRef<AddPartBins>(), busy = ref(false), error = ref('')
const refreshRank = ref(0)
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

let retriedConflict = false
watch([() => props.workspaceId, () => props.catalog?.id, () => props.catalog?.revision, () => props.quantity, () => props.connected, lock.snapshot, refreshRank], (_, __, cleanup) => {
  suggestions.value = undefined
  busy.value = false
  error.value = ''
  const item = props.catalog
  const quantity = props.quantity
  if (!item || !quantity || !Number.isSafeInteger(quantity) || quantity < 1 || quantity > 1_000_000 || !props.connected || !lock.ready.value) return
  let current = true
  busy.value = true
  const timer = window.setTimeout(async () => {
    try {
      const page = await suggestAddPartBins(props.workspaceId, item.id, item.revision, quantity)
      if (!current || !lock.ready.value) return
      if (page.bins.some(bin => !bin.fit || !bin.fit.allowed)) throw new ContractFailure()
      // The ranking and lock reads can straddle another workstation's edit.
      // Refresh once before displaying any contradictory ranking.
      if (page.bins.some(bin => lock.lockStatus(bin.location.id) === 'conflict')) {
        if (retriedConflict) error.value = 'Bin locks and suggestions disagree. Refresh to check the available bins again.'
        else {
          retriedConflict = true
          await lock.refresh()
        }
        return
      }
      retriedConflict = false
      suggestions.value = page
    } catch (reason) {
      if (current) { error.value = explain(reason); emit('failure', reason) }
    } finally { if (current) busy.value = false }
  }, 180)
  cleanup(() => { current = false; window.clearTimeout(timer) })
}, { immediate: true })

function choose(bin: Location) {
  selected.value = bin.id
  scan.value = ''
  filter.value = ''
}
function refreshSuggestions() {
  retriedConflict = false
  refreshRank.value++
  placement.refresh()
  void lock.refresh()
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
    <button v-if="catalog && quantity" class="rerank" type="button" :disabled="!connected || busy" @click="refreshSuggestions">Refresh suggestions</button>
    <p v-if="busy" role="status">Checking active bins…</p>
    <p v-if="error" class="warning" role="status">{{ error }}</p>
    <p v-if="lock.error.value" class="warning" role="status">Could not check bin locks. {{ lock.error.value }}
      <button type="button" @click="lock.refresh()">Retry bin locks</button></p>
    <div v-if="suggestions?.bins.length" role="group" aria-label="Ranked bins" class="ranked">
      <button v-for="row in suggestions.bins" :key="row.location.id" type="button" class="bin-card"
        :aria-pressed="selected === row.location.id" @click="choose(row.location)">
        <strong>{{ row.location.code }}</strong><span>{{ row.location.name }}</span>
        <small v-if="lock.lockStatus(row.location.id) === 'match'">Matches bin lock</small>
        <small>{{ row.matchingQuantity ? row.matchingQuantity + ' matching pieces' : 'No matching pieces' }}
          · {{ row.remainingQuantity === null ? 'No piece limit set' : row.remainingQuantity + ' spaces' }}</small>
        <template v-if="row.fit">
          <small><strong class="fit-label">{{ storageFitLabel(row.fit) }}</strong></small>
          <small v-for="(reason, index) in row.fit.reasons" :key="index">{{ reason }}</small>
        </template>
      </button>
    </div>
    <p v-else-if="suggestions && !busy">No available bins match this item and quantity.</p>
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
.ranked{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,11rem),1fr));gap:.4rem}
.bin-card{display:grid;text-align:left;gap:.12rem;padding:.55rem .65rem;white-space:normal;overflow-wrap:anywhere;min-width:0}
.bin-card[aria-pressed=true],.bin-matches button[aria-pressed=true]{border-color:var(--green,#286448);background:#eaf5ed;color:#173d2b}
.rerank{justify-self:start}.bin-card strong{font-size:1.08rem}.bin-card .fit-label{font-size:inherit}.bin-card small,.capacity{color:var(--muted)}
.bin-inputs{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,10.5rem),1fr));gap:.5rem}
.bin-inputs label{display:grid;gap:.25rem;min-width:0}.bin-inputs input{min-width:0;width:100%}
.bin-matches{list-style:none;padding:0;margin:0;display:flex;flex-wrap:wrap;gap:.35rem}
.request-lock{display:flex;align-items:center;gap:.5rem}.request-lock input{min-height:0;width:auto}
</style>
