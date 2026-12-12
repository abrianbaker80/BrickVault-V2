import { computed, onScopeDispose, ref, shallowRef, watch } from 'vue'
import { ApiFailure, explain, InvalidCommand } from './api'
import { confirmsBinLock, readBinLocks, saveBinLock, type BinLockChange, type BinLockSnapshot } from './binLocks'

export function useBinLocks(workspaceId: () => string, connected: () => boolean, failure: (reason: unknown) => void,
  refreshKey: () => unknown = () => undefined, csrf: () => string = () => '') {
  const snapshot = shallowRef<BinLockSnapshot>()
  const byId = computed(() => new Map(snapshot.value?.locks.map(row => [row.locationId, row])))
  const loading = ref(false), saving = ref(false), error = ref('')
  const pending = shallowRef<BinLockChange>()
  const confirmed = shallowRef<BinLockChange>()
  const problem = ref(''), editedId = ref('')
  const notice = computed(() => {
    const change = confirmed.value
    if (!change) return ''
    const row = 'enabled' in change ? snapshot.value?.policy : byId.value.get(change.locationId)
    if (row?.commandId !== change.commandId) return ''
    return 'enabled' in change ? 'Setting saved.' : change.catalogId ? 'Bin locked.' : 'Bin unlocked.'
  })
  const ready = computed(() => !!workspaceId() && connected() && !!snapshot.value && !error.value &&
    !loading.value && !saving.value)
  let generation = 0

  function reconcile(change: BinLockChange) {
    const row = 'enabled' in change ? snapshot.value?.policy : byId.value.get(change.locationId)
    if (row && confirmsBinLock(change, row)) {
      confirmed.value = change
      pending.value = undefined
      problem.value = ''
    } else if (row && row.version > change.expectedVersion) {
      pending.value = undefined
      problem.value = 'Another change was recorded. Review the current setting before making another change.'
    }
  }

  async function refresh() {
    if (saving.value || !workspaceId() || !connected()) return
    const request = ++generation
    loading.value = true
    try {
      const latest = await readBinLocks(workspaceId())
      if (request !== generation) return
      snapshot.value = latest
      error.value = ''
      if (pending.value) reconcile(pending.value)
    } catch (reason) {
      if (request !== generation) return
      error.value = explain(reason)
      failure(reason)
    } finally {
      if (request === generation) loading.value = false
    }
  }

  async function save(change: BinLockChange) {
    if (!workspaceId() || !csrf() || !connected() || loading.value || saving.value ||
        (pending.value ? pending.value !== change : !ready.value)) return
    const request = ++generation
    saving.value = true
    pending.value = change
    editedId.value = 'locationId' in change ? change.locationId : ''
    confirmed.value = undefined
    problem.value = ''
    try {
      await saveBinLock(workspaceId(), csrf(), change)
    } catch (reason) {
      if (request !== generation) return
      failure(reason)
      if (reason instanceof InvalidCommand ||
          (reason instanceof ApiFailure && reason.status < 500 && reason.status !== 408)) {
        pending.value = undefined
        problem.value = reason instanceof InvalidCommand ? reason.message : explain(reason)
      }
    } finally {
      if (request === generation) saving.value = false
    }
    // Re-read even after a lost response. Only an exact command ID and version
    // confirm the write. Never submit a new action on an uncertain result.
    if (request === generation) await refresh()
  }

  function retry() {
    if (pending.value) return save(pending.value)
  }
  watch([workspaceId, csrf], () => {
    ++generation
    snapshot.value = pending.value = confirmed.value = undefined
    loading.value = saving.value = false
    editedId.value = error.value = problem.value = ''
  }, { flush: 'sync' })
  watch([workspaceId, csrf, connected, refreshKey], () => {
    if (!connected() && !saving.value) {
      ++generation
      loading.value = false
    } else void refresh()
  }, { immediate: true })
  onScopeDispose(() => ++generation)
  return { snapshot, byId, ready, loading, error, refresh, saving, pending, notice, problem, editedId, save, retry }
}

export type BinLockManager = ReturnType<typeof useBinLocks>
