import { computed, ref, shallowRef, watch } from 'vue'
import { ContractFailure, explain, type Catalog } from './api'
import { suggestAddPartBins, type AddPartBins } from './addPart'
import type { useDestinationLock } from './useDestinationLock'

export function useRankedBins(workspace: () => string, catalog: () => Catalog | undefined,
  quantity: () => number | undefined, connected: () => boolean, lock: ReturnType<typeof useDestinationLock>,
  failure: (reason: unknown) => void,
  draft?: { key: () => string; load: () => Promise<AddPartBins> }) {
  const page = shallowRef<AddPartBins>()
  const busy = ref(false), error = ref('')
  const rows = computed(() => page.value?.bins ?? [])
  let retriedConflict = false
  const scope = [workspace, () => catalog()?.id, () => catalog()?.revision, quantity, connected, () => draft?.key()] as const
  watch(scope, () => { retriedConflict = false })
  watch([...scope, lock.snapshot, lock.ready], ([id, item, revision, units, online], _, cleanup) => {
    page.value = undefined
    busy.value = false
    error.value = ''
    if (!id || !item || !revision || !units || !Number.isSafeInteger(units) || units < 1 || units > 1_000_000 || !online || !lock.ready.value) return
    busy.value = true
    let current = true
    const timer = window.setTimeout(async () => {
      try {
        const ranked = await (draft ? draft.load() : suggestAddPartBins(id, item, revision, units))
        if (!current || !lock.ready.value) return
        if (ranked.bins.some(bin => !bin.fit?.allowed)) throw new ContractFailure()
        // Ranking and lock reads can straddle another operator's edit.
        if (ranked.bins.some(bin => lock.lockStatus(bin.location.id) === 'conflict')) {
          if (retriedConflict) error.value = 'Bin locks and suggestions disagree. Refresh to check the available bins again.'
          else {
            retriedConflict = true
            await lock.refresh()
          }
          return
        }
        retriedConflict = false
        page.value = ranked
      } catch (reason) {
        if (current) { error.value = explain(reason); failure(reason) }
      } finally {
        if (current) busy.value = false
      }
    }, 180)
    cleanup(() => { current = false; window.clearTimeout(timer) })
  }, { immediate: true })

  function refresh() {
    retriedConflict = false
    // Refreshing the lock snapshot invalidates the ranking and schedules one new read.
    void lock.refresh()
  }
  return { page, rows, busy, error, refresh }
}
