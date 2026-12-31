import { computed, ref, shallowRef, watch } from 'vue'
import { explain } from './api'
import { checkStoragePlacement, type StorageCheck } from './storageRules'

export function useStoragePlacement(workspace: () => string, connected: () => boolean,
  location: () => string, catalog: () => string | undefined, revision: () => number | undefined,
  quantity: () => number | undefined, refreshKey: () => unknown, failure: (reason: unknown) => void, reviewedRevision?: number) {
  const check = shallowRef<StorageCheck>()
  const loading = ref(false), error = ref(''), retry = ref(0)
  const configured = computed(() => {
    const units = quantity()
    return !!(workspace() && connected() && location() && catalog() && revision() && units &&
      Number.isSafeInteger(units) && units >= 1 && units <= 1_000_000)
  })
  const allowed = computed(() => configured.value && check.value?.allowed === true)
  watch([workspace, connected, location, catalog, revision, quantity, refreshKey, retry], (_, __, cleanup) => {
    check.value = undefined
    error.value = ''
    loading.value = configured.value
    if (!configured.value) return
    const id = workspace(), bin = location(), item = catalog()!, version = revision()!, units = quantity()!
    let current = true
    const timer = window.setTimeout(async () => {
      try {
        const result = await checkStoragePlacement(id, bin, item, version, units, reviewedRevision)
        if (current) check.value = result
      } catch (reason) {
        if (current) { error.value = explain(reason); failure(reason) }
      } finally {
        if (current) loading.value = false
      }
    }, 150)
    cleanup(() => { current = false; window.clearTimeout(timer) })
  }, { immediate: true, flush: 'sync' })
  return { check, loading, error, allowed, refresh: () => { retry.value++ } }
}
