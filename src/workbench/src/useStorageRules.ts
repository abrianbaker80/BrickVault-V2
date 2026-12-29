import { computed, inject, onScopeDispose, provide, ref, shallowRef, watch, type InjectionKey } from 'vue'
import { ApiFailure, explain, InvalidCommand } from './api'
import { confirmsStorageChange, currentStorageRow, isStorageCommand, readStorageRules, saveStorageRules,
  type StorageCommand, type StorageRules } from './storageRules'

function createStorageRules(workspace: () => string | undefined, actor: () => string | undefined, csrf: () => string | undefined,
  active: () => boolean, connected: () => boolean, enabled: () => boolean, refreshKey: () => unknown, failure: (reason: unknown) => void) {
  const journalKey = computed(() => workspace() && actor()
    ? 'brickvault.storage-rules.v1:' + encodeURIComponent(workspace()!) + ':' + encodeURIComponent(actor()!) : '')
  const snapshot = shallowRef<StorageRules>()
  const pending = shallowRef<StorageCommand>()
  const loading = ref(false), saving = ref(false)
  const error = ref(''), problem = ref(''), notice = ref(''), journalError = ref('')
  const ready = computed(() => !!snapshot.value && connected() && !error.value && !loading.value)
  const canEdit = computed(() => ready.value && enabled() && !pending.value && !saving.value && !journalError.value)
  const canRetry = computed(() => connected() && enabled() && !!csrf() && !!pending.value && !saving.value && !loading.value)
  let generation = 0

  watch(journalKey, key => {
    ++generation
    snapshot.value = pending.value = undefined
    loading.value = saving.value = false
    error.value = problem.value = notice.value = journalError.value = ''
    if (!key) return
    try {
      const stored = sessionStorage.getItem(key)
      if (stored === null) return
      const change: unknown = JSON.parse(stored)
      if (!isStorageCommand(change)) throw new Error()
      pending.value = change
    } catch {
      journalError.value = 'Could not read storage settings recovery. Changes are paused in this tab.'
    }
  }, { immediate: true, flush: 'sync' })

  function clearPending() {
    try { sessionStorage.removeItem(journalKey.value) }
    catch { journalError.value = 'Could not update storage settings recovery. Changes are paused in this tab.' }
    pending.value = undefined
  }

  async function refresh() {
    const id = workspace()
    if (!id || !connected() || saving.value) return
    const request = ++generation
    loading.value = true
    try {
      const latest = await readStorageRules(id)
      if (request !== generation) return
      snapshot.value = latest
      error.value = ''
      const change = pending.value
      const row = change && currentStorageRow(latest, change)
      if (change && row && confirmsStorageChange(change, row)) {
        clearPending()
        notice.value = 'Storage settings saved.'
      }
    } catch (reason) {
      if (request !== generation) return
      error.value = explain(reason)
      failure(reason)
    } finally {
      if (request === generation) loading.value = false
    }
  }

  async function save(change: StorageCommand) {
    const id = workspace(), token = csrf(), key = journalKey.value
    if (!id || !token || !key || (pending.value ? pending.value !== change || !canRetry.value : !canEdit.value)) return
    try { sessionStorage.setItem(key, JSON.stringify(change)) }
    catch {
      journalError.value = 'Could not record storage settings recovery. The change was not sent.'
      return
    }
    const request = ++generation
    pending.value = change
    saving.value = true
    problem.value = notice.value = ''
    let confirmed = false
    try {
      await saveStorageRules(id, token, change)
      confirmed = true
      if (request === generation) clearPending()
    } catch (reason) {
      if (request !== generation) return
      if (reason instanceof InvalidCommand ||
          (reason instanceof ApiFailure && ((reason.status === 400 && reason.detail?.code === 'invalid_storage_rule') ||
            (reason.status === 409 && ['storage_rule_stale', 'command_mismatch'].includes(reason.detail?.code ?? ''))))) {
        clearPending()
        problem.value = reason instanceof InvalidCommand ? reason.message : explain(reason)
      }
      failure(reason)
    } finally {
      if (request === generation) saving.value = false
    }
    if (request !== generation) return
    const reconciliation = refresh()
    const reading = generation
    await reconciliation
    if (!confirmed || reading !== generation) return
    const row = snapshot.value && currentStorageRow(snapshot.value, change)
    notice.value = error.value
      ? 'Storage settings saved. Reload to verify the current settings.'
      : row && confirmsStorageChange(change, row)
        ? 'Storage settings saved.'
        : 'Storage settings saved. Review the current settings, which have since changed.'
  }

  watch([workspace, connected, active, refreshKey], () => {
    if (!connected() && !saving.value) {
      ++generation
      loading.value = false
    } else if (active() || pending.value) void refresh()
  }, { immediate: true })
  onScopeDispose(() => ++generation)

  function retry() {
    if (pending.value) return save(pending.value)
  }

  return { snapshot, ready, loading, saving, pending, error, problem, notice, journalError, canEdit, canRetry, save, refresh, retry }
}

const key: InjectionKey<ReturnType<typeof createStorageRules>> = Symbol('storage rules')

export function provideStorageRules(...options: Parameters<typeof createStorageRules>) {
  const rules = createStorageRules(...options)
  provide(key, rules)
  return rules
}

export function useStorageRules() {
  const rules = inject(key)
  if (!rules) throw new Error('Storage rules require a workspace.')
  return rules
}
