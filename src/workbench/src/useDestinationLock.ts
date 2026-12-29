import { computed } from 'vue'
import type { Catalog } from './api'
import { binLockLabel, matchesBinLock } from './binLocks'
import { useBinLocks } from './useBinLocks'

// A fresh snapshot makes scans and manual selection explainable. The database
// checks again in the placement transaction, including concurrent settings edits.
export function useDestinationLock(workspace: () => string, connected: () => boolean,
  failure: (error: unknown) => void, location: () => string, item: () => Catalog | undefined,
  refreshKey: () => unknown, recordedRevision?: () => number) {
  const { snapshot, byId, ready, error, refresh } = useBinLocks(workspace, connected, failure, refreshKey)
  const enabled = computed(() => ready.value && snapshot.value?.policy.enabled === true)
  const row = computed(() => byId.value.get(location()))
  const part = computed(() => row.value?.part)
  function lockStatus(id: string) {
    const assignment = byId.value.get(id)?.part
    const catalog = item()
    if (!enabled.value || !assignment || !catalog) return 'unrestricted'
    return catalog.integrationEligible && matchesBinLock(assignment, catalog) &&
      (!recordedRevision || recordedRevision() === catalog.revision) ? 'match' : 'conflict'
  }
  const blocked = computed(() => lockStatus(location()) === 'conflict')
  const allowed = computed(() => ready.value && !blocked.value)
  const description = computed(() => {
    if (!ready.value || !part.value) return ''
    const identity = binLockLabel(part.value)
    if (!enabled.value) return 'Locks off · Saved lock for ' + identity
    if (blocked.value) return 'Locked to ' + identity + '. Choose a different bin or unlock it in Locations.'
    return 'Locked to ' + identity
  })
  function suffix(id: string) {
    const lock = byId.value.get(id)?.part
    return enabled.value && lock ? ' · Locked to ' + binLockLabel(lock) : ''
  }
  return { snapshot, enabled, ready, allowed, blocked, description, error, refresh, suffix, row, lockStatus }
}
