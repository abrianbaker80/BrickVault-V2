import { ref, shallowRef, watch } from 'vue'
import { useStorageRules } from './useStorageRules'
import { ContractFailure, explain, read, type Location } from './api'
import type { components } from './schema'
import { StorageOccupancy as validOccupancy } from './validators.cjs'

export type Occupancy = components['schemas']['StorageOccupancy']
export type OccupancyBin = Occupancy['bins'][number]
export type OccupancyFigures = Pick<OccupancyBin, 'quantity' | 'newLots' | 'usedLots' | 'unknownLots' |
  'unmeasuredQuantity' | 'knownMl' | 'capacityMl' | 'fillPercent'>

export function useStorageOccupancy(workspace: () => string, active: () => boolean, ready: () => boolean,
  refreshKey: () => string, location: () => Location | undefined, matches: (location: Location) => boolean,
  failure: (reason: unknown) => void) {
  const settings = useStorageRules()
  const snapshot = shallowRef<Occupancy>()
  const loading = ref(false), error = ref(''), stale = ref(false), attempt = ref(0)
  watch([workspace, active, ready, refreshKey, () => location()?.id, () => location()?.revision, attempt,
    settings.snapshot, settings.saving, settings.loading],
    async ([id, open, connected, , locationId], _, cleanup) => {
      let current = true
      cleanup(() => { current = false })
      snapshot.value = undefined
      error.value = ''
      stale.value = false
      loading.value = !!(id && open && connected)
      if (!loading.value || settings.saving.value || settings.loading.value) return
      try {
        const query = locationId ? '?' + new URLSearchParams({ locationId }) : ''
        const result = await read('storage-rules/occupancy' + query, validOccupancy, { headers: { 'X-Workspace-Id': id } })
        if (!current) return
        const bins = result.bins
        if (new Set(bins.map(row => row.location.id)).size !== bins.length ||
            (locationId && (bins.length > 1 || bins.some(row => row.location.id !== locationId))) ||
            bins.some(row => row.unmeasuredQuantity > row.quantity || (!locationId && row.lockChoices.length))) throw new ContractFailure()
        if (bins.some(row => !matches(row.location))) { stale.value = true; return }
        snapshot.value = result
      } catch (reason) {
        if (!current) return
        error.value = explain(reason)
        failure(reason)
      } finally {
        if (current) loading.value = false
      }
    }, { immediate: true })
  return { snapshot, loading, stale, error, refresh: () => { attempt.value++ } }
}

export function occupancyTotals(bins: OccupancyBin[]): OccupancyFigures {
  const total = { quantity: 0, newLots: 0, usedLots: 0, unknownLots: 0, unmeasuredQuantity: 0, knownMl: 0 }
  let capacity = 0, measured = true, count = 0
  for (const bin of bins) {
    // Changing a location to grouping-only does not move existing stock.
    // Show that stock and withhold fill until its placement is reconciled.
    if (bin.storageType === 'container' && bin.quantity === 0) continue
    if (bin.storageType === 'container') measured = false
    count++
    total.quantity += bin.quantity
    total.newLots += bin.newLots
    total.usedLots += bin.usedLots
    total.unknownLots += bin.unknownLots
    total.unmeasuredQuantity += bin.unmeasuredQuantity
    total.knownMl += bin.knownMl
    if (bin.storageType !== 'container' && bin.capacityMl !== null) capacity += bin.capacityMl
    if (bin.fillPercent === null || !bin.capacityMl) measured = false
  }
  return { ...total,
    capacityMl: count && bins.every(bin => bin.storageType === 'container' ? !bin.quantity : bin.capacityMl !== null) ? capacity : null,
    fillPercent: count && measured && capacity > 0 ? total.knownMl / capacity * 100 : null }
}

export const occupancyTypeLabel = {
  any: 'Any item type', part: 'Parts', set: 'Sets', minifigure: 'Minifigures',
  'part+minifigure': 'Parts and minifigures', 'part+set': 'Parts and sets',
  'minifigure+set': 'Minifigures and sets', 'part+minifigure+set': 'Parts, minifigures and sets',
  container: 'Grouping location'
} satisfies Record<OccupancyBin['storageType'], string>

export function matchesStorageType(profile: OccupancyBin['storageType'], filter: string) {
  if (!filter || profile === filter) return true
  // A single type finds compatible locations. An explicit combination
  // selects that exact profile so the operator can audit its boundaries.
  if (filter !== 'part' && filter !== 'minifigure' && filter !== 'set') return false
  return profile === 'any' || profile.split('+').includes(filter)
}
