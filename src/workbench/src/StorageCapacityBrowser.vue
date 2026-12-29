<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { Location } from './api'
import { matchesStorageType, occupancyTotals, occupancyTypeLabel, useStorageOccupancy, type OccupancyBin } from './storageOccupancy'
import StorageOccupancyFigures from './StorageOccupancyFigures.vue'
import { useBinRegistry } from './useBinRegistry'

const props = defineProps<{ workspaceId: string; asOf: string; connected: boolean; ready: boolean; locations: Location[]; choosing?: boolean }>()
const emit = defineEmits<{ inspect: [location: Location, event: MouseEvent]; failure: [reason: unknown] }>()
const panel = ref<HTMLDetailsElement>()
const opened = ref(false), query = ref(''), type = ref(''), limit = ref(16)
const cabinet = ref<string | null>(), drawer = ref<number | null>()
const heading = ref<HTMLElement>(), list = ref<HTMLUListElement>()
const registry = useBinRegistry()
const knownLocations = computed(() => new Map(props.locations.map(row => [row.id, row])))
const { snapshot, loading, error, stale, refresh } = useStorageOccupancy(() => props.workspaceId, () => opened.value,
  () => props.ready, () => props.asOf, () => undefined,
  row => knownLocations.value.get(row.id)?.revision === row.revision, reason => emit('failure', reason))
const words = computed(() => query.value.toLowerCase().match(/\b(?:drawer|slot)\s+\d+\b|\S+/g) ?? [])
const cabinetKey = (label: string | null) => label?.toUpperCase() ?? null
const cabinetNames = computed(() => {
  const names = new Map<string | null, string | null>()
  for (const bin of snapshot.value?.bins ?? []) {
    const key = cabinetKey(bin.cabinet)
    if (!names.has(key)) names.set(key, bin.cabinet)
  }
  return names
})
const rows = computed(() => (snapshot.value?.bins ?? []).filter(row => {
  if (props.choosing && row.storageType === 'container') return false
  if (!matchesStorageType(row.storageType, type.value)) return false
  if (cabinet.value !== undefined && cabinetKey(cabinet.value) !== cabinetKey(row.cabinet)) return false
  if (drawer.value !== undefined && drawer.value !== row.drawer) return false
  const text = [row.location.code, row.location.name, row.cabinet, row.drawer === null ? '' : 'Drawer ' + row.drawer,
    row.slot === null ? '' : 'Slot ' + row.slot, occupancyTypeLabel[row.storageType]].join(' ').toLowerCase()
  return words.value.every(word => {
    const coordinate = /^(drawer|slot)\s+(\d+)$/.exec(word)
    return coordinate ? (coordinate[1] === 'slot' ? row.slot : row.drawer) === Number(coordinate[2]) : text.includes(word)
  })
}).sort((a, b) => a.sortOrder - b.sortOrder || (a.slot ?? 0) - (b.slot ?? 0) ||
  a.location.code.localeCompare(b.location.code, undefined, { numeric: true })))

function grouped<T extends string | number | null>(key: (row: OccupancyBin) => T) {
  const groups = new Map<T, OccupancyBin[]>()
  for (const row of rows.value) {
    const id = key(row)
    const group = groups.get(id)
    if (group) group.push(row)
    else groups.set(id, [row])
  }
  return [...groups].map(([id, members]) => ({
    id, binCount: members.filter(bin => bin.storageType !== 'container').length, figures: occupancyTotals(members),
    misplaced: members.filter(bin => bin.storageType === 'container').reduce((sum, bin) => sum + bin.quantity, 0),
    missing: members.filter(bin => bin.storageType !== 'container' && bin.fillPercent === null).length,
    noLimit: members.filter(bin => bin.storageType !== 'container' && pieceLimit(bin) === null).length
  }))
}
const cabinets = computed(() => grouped(row => cabinetNames.value.get(cabinetKey(row.cabinet)) ?? null).sort((a, b) =>
  a.id === null ? 1 : b.id === null ? -1 : a.id.localeCompare(b.id, undefined, { numeric: true })))
const drawers = computed(() => grouped(row => row.drawer).sort((a, b) => (a.id ?? Infinity) - (b.id ?? Infinity)))
const mode = computed(() => words.value.length || drawer.value !== undefined ? 'bins' : cabinet.value !== undefined ? 'drawers' : 'cabinets')
const available = computed(() => mode.value === 'bins' ? rows.value.length : mode.value === 'drawers' ? drawers.value.length : cabinets.value.length)
function pieceLimit(bin: OccupancyBin) {
  const row = registry.rows.value.get(bin.location.id)
  return registry.confirmed.value && row?.location.revision === bin.location.revision ? row.capacity?.pieceLimit : undefined
}
watch([query, type, cabinet, drawer], () => { limit.value = 16 })
watch(() => props.workspaceId, () => { query.value = type.value = ''; cabinet.value = drawer.value = undefined })
async function browse(nextCabinet?: string | null, nextDrawer?: number | null) {
  cabinet.value = nextCabinet
  drawer.value = nextDrawer
  await nextTick()
  heading.value?.focus()
}
async function more() {
  const first = limit.value
  limit.value += 16
  await nextTick()
  list.value?.querySelectorAll<HTMLButtonElement>('li > button')[first]?.focus()
}
function inspect(row: Location, event: MouseEvent) {
  if (props.choosing) {
    if (!props.connected || !props.ready || !registry.isActive(row.id) || !panel.value) return
    panel.value.open = false
    panel.value.querySelector('summary')?.focus()
  }
  emit('inspect', row, event)
}
const cabinetLabel = (value: string | null) => value ?? 'No cabinet'
const drawerLabel = (value: number | null) => value === null ? 'No drawer' : 'Drawer ' + value
</script>

<template>
  <details ref="panel" class="capacity-browser" @toggle="opened = ($event.currentTarget as HTMLDetailsElement).open">
    <summary>{{ choosing ? 'Choose by cabinet or drawer' : 'Browse storage capacity' }}</summary>
    <section aria-label="Storage capacity browser" class="browser">
      <p v-if="!connected" role="status">Connect to read storage capacity.</p>
      <p v-else-if="loading || !ready" role="status">Checking storage capacity…</p>
      <p v-else-if="error || stale" role="alert" class="warning">{{ stale ? 'The location register changed. Refresh the workspace to verify capacity.' : error }}
        <button type="button" @click="refresh">Retry capacity read</button></p>
      <template v-else-if="snapshot">
        <div class="filters">
          <label>Search capacity<input v-model="query" type="search" placeholder="Bin code, cabinet, drawer or slot"></label>
          <label>Storage type<select v-model="type"><option value="">All storage types</option>
            <template v-for="(label, key) in occupancyTypeLabel" :key="key">
              <option v-if="!choosing || key !== 'container'" :value="key">{{ label }}</option>
            </template>
          </select></label>
        </div>
        <nav v-if="cabinet !== undefined" aria-label="Capacity path">
          <button type="button" @click="browse()">All cabinets</button>
          <button v-if="drawer !== undefined" type="button" @click="browse(cabinet)">{{ cabinetLabel(cabinet) }}</button>
          <template v-else>{{ cabinetLabel(cabinet) }}</template>
          <span v-if="drawer !== undefined">{{ drawerLabel(drawer) }}</span>
        </nav>
        <p v-if="!registry.confirmed.value" class="field-hint">{{ registry.error.value ? 'Piece limits are unavailable.' : 'Checking piece limits…' }}</p>
        <h3 ref="heading" tabindex="-1">{{ mode === 'bins' ? 'Bins' : mode === 'drawers' ? 'Drawers' : 'Cabinets' }}</h3>
        <p v-if="!available" role="status">{{ snapshot.bins.length ? 'No locations match this view.' : 'No active storage locations.' }}</p>
        <ul v-else ref="list" class="capacity-list">
          <template v-if="mode === 'cabinets'">
            <li v-for="group in cabinets.slice(0, limit)" :key="group.id ?? ''">
              <button type="button" @click="browse(group.id)">{{ cabinetLabel(group.id) }}</button>
              <span>{{ group.binCount }} {{ group.binCount === 1 ? 'bin' : 'bins' }}</span>
              <span v-if="group.misplaced" class="warning">Review {{ group.misplaced }} pieces at grouping locations</span>
              <StorageOccupancyFigures :figures="group.figures" :packing="snapshot.packingMode" :ceiling="snapshot.maxFillPercent"
                grouped :bins-missing-measurement="group.missing" :bins-missing-piece-limit="group.noLimit" />
            </li>
          </template>
          <template v-else-if="mode === 'drawers'">
            <li v-for="group in drawers.slice(0, limit)" :key="group.id ?? 0">
              <button type="button" @click="browse(cabinet, group.id)">{{ drawerLabel(group.id) }}</button>
              <span>{{ group.binCount }} {{ group.binCount === 1 ? 'bin' : 'bins' }}</span>
              <span v-if="group.misplaced" class="warning">Review {{ group.misplaced }} pieces at grouping locations</span>
              <StorageOccupancyFigures :figures="group.figures" :packing="snapshot.packingMode" :ceiling="snapshot.maxFillPercent"
                grouped :bins-missing-measurement="group.missing" :bins-missing-piece-limit="group.noLimit" />
            </li>
          </template>
          <template v-else>
            <li v-for="bin in rows.slice(0, limit)" :key="bin.location.id">
              <button type="button" :data-record-id="bin.location.id" @click="inspect(bin.location, $event)">
                {{ bin.location.code }} · {{ bin.location.name }}
              </button>
              <span>{{ cabinetLabel(bin.cabinet) }} · {{ drawerLabel(bin.drawer) }}<template v-if="bin.slot !== null"> · Slot {{ bin.slot }}</template></span>
              <span v-if="bin.storageType !== 'container'">{{ occupancyTypeLabel[bin.storageType] }}</span>
              <span v-if="bin.storageType === 'container'">Grouping location
                <strong v-if="bin.quantity" class="warning"> · Review {{ bin.quantity }} pieces still recorded here</strong>
              </span>
              <StorageOccupancyFigures v-else :figures="bin" :packing="snapshot.packingMode" :ceiling="snapshot.maxFillPercent"
                :piece-limit="pieceLimit(bin)" />
            </li>
          </template>
        </ul>
        <button v-if="available > limit" type="button" @click="more">Show more ({{ available - limit }} remaining)</button>
      </template>
    </section>
  </details>
</template>

<style scoped>
.capacity-browser { margin: .35rem .8rem .8rem; border: 1px solid var(--line); border-radius: .5rem; min-width: 0; overflow-wrap: anywhere }
summary { cursor: pointer; font-weight: 650; padding: .6rem .7rem }
.browser { display: grid; gap: .6rem; padding: 0 .7rem .7rem; min-width: 0 }
.browser h3, .browser p { margin: 0 }
.filters, .capacity-list { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 13rem), 1fr)); gap: .5rem }
.filters label { display: grid; gap: .25rem; min-width: 0 }
.filters input, .filters select { width: 100%; min-width: 0 }
.capacity-list { list-style: none; padding: 0; margin: 0 }
.capacity-list li { display: grid; align-content: start; gap: .35rem; padding: .55rem; border: 1px solid var(--line); border-radius: .35rem; min-width: 0 }
.capacity-list button { text-align: left; white-space: normal; overflow-wrap: anywhere }
.browser nav { display: flex; flex-wrap: wrap; align-items: center; gap: .35rem }
.browser > button { justify-self: start }
</style>
