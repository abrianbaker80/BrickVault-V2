import { computed, onBeforeUnmount, ref, shallowRef, watch, type ComputedRef } from 'vue'
import { ContractFailure, explain, read, type Catalog, type Purchase } from './api'
import { emptyCounts, isInspectionPart, summarizePieces, type PieceCheck } from './figureInspection'
import type { components } from './schema'
import * as valid from './validators.cjs'

type Schema = components['schemas']
export type FigureBoard = Schema['FigureBoard']
export type FigureRepairCommand = Schema['FigureRepairCommand']
export type FigureBagCommand = Schema['FigureBagCommand']

export function inspectionStorage(bench: string, purchase: string, figure: string) {
  return bench + ':inspection:' + purchase + ':' + figure
}

// Only the confirmed command may retire its inspection, including after navigation or reload.
export function retireInspection(key: string, commandId: string) {
  const stored = localStorage.getItem(key)
  if (stored && JSON.parse(stored).commandId === commandId) localStorage.removeItem(key)
}

export function useFigures(options: {
  key: string; workspaceId: string; ready: () => boolean; failure: (reason: unknown) => void
  invalidate: () => void; item: ComputedRef<Catalog | undefined>; purchase: ComputedRef<Purchase | undefined>
  catalog: () => Catalog[]; reset: () => number; purchases: () => Purchase[]
}) {
  const board = shallowRef<FigureBoard>()
  const opened = ref(false), loading = ref(false), error = ref('')
  const inspecting = ref(false), expanded = ref(false), confirmed = ref(false)
  const checks = shallowRef<PieceCheck[]>([])
  const commandId = ref(crypto.randomUUID())
  const inspectedRevision = ref(0)
  const holding = ref(''), draftWarning = ref('')
  const figure = computed(() => options.item.value?.itemType === 'minifigure' ? options.item.value : undefined)
  const key = computed(() => figure.value && options.purchase.value
    ? inspectionStorage(options.key, options.purchase.value.id, figure.value.id) : '')
  const revised = computed(() => inspecting.value && inspectedRevision.value !== figure.value?.revision)
  const previous = computed(() => board.value?.bags.find(bag => bag.figure.id === figure.value?.id &&
    bag.figure.revision === figure.value?.revision))
  const pending = computed(() => board.value?.bags.filter(row => !row.completed).length)
  const totals = computed(() => summarizePieces(checks.value))
  const stale = computed(() => {
    const item = figure.value
    if (!item) return true
    const parts = new Map(options.catalog().filter(x => isInspectionPart(x, item)).map(x => [x.id, x.revision]))
    return checks.value.some(row => parts.get(row.catalogId) !== row.catalogRevision ||
      (row.alternateId && parts.get(row.alternateId) !== row.alternateRevision))
  })
  let generation = 0
  function anotherTab(event: StorageEvent) {
    if (!inspecting.value || !key.value || (event.key !== null && event.key !== key.value)) return
    // Do not allow a stale tab to issue a second payload for a saved physical figure.
    inspecting.value = expanded.value = confirmed.value = false
    checks.value = []
    holding.value = ''
    commandId.value = crypto.randomUUID()
    draftWarning.value = 'The inspection changed in another tab. Clear the selection and choose the figure again to review it.'
    options.invalidate()
  }
  window.addEventListener('storage', anotherTab)
  onBeforeUnmount(() => { generation++; window.removeEventListener('storage', anotherTab) })
  async function refresh() {
    if (!options.ready()) return
    const id = ++generation
    loading.value = true
    error.value = ''
    try {
      const result = await read('receiving/intake/figures', valid.FigureBoard,
        { headers: { 'X-Workspace-Id': options.workspaceId } })
      if (id !== generation) return
      if (new Set(result.bags.map(b => b.deliveryId)).size !== result.bags.length ||
          new Set(result.sources.map(row => row.positionId)).size !== result.sources.length ||
          result.bags.some(b => b.inspection.some(p => p.part.id !== p.check.catalogId || p.part.revision !== p.check.catalogRevision ||
            (p.alternate?.id ?? null) !== p.check.alternateId || (p.alternate?.revision ?? null) !== p.check.alternateRevision)))
        throw new ContractFailure()
      board.value = result
    } catch (reason) {
      if (id === generation) {
        board.value = undefined
        error.value = explain(reason)
        options.failure(reason)
      }
    } finally { if (id === generation) loading.value = false }
  }
  const purchases = computed(() => opened.value ? options.purchases().map(p => p.id + ':' + p.revision).join(',') : '')
  watch([options.ready, opened, inspecting, purchases], ([ready, show, inspect]) => {
    if (!ready) { generation++; loading.value = false }
    else if (show || inspect) void refresh()
  }, { immediate: true })

  // Never reuse physical checks for a different purchase or the next bag.
  function start(rows: PieceCheck[] = []) {
    commandId.value = crypto.randomUUID()
    inspectedRevision.value = figure.value?.revision ?? 0
    draftWarning.value = ''
    checks.value = rows
    inspecting.value = expanded.value = true
    confirmed.value = false
  }
  function reuse() {
    if (!previous.value || checks.value.length) return
    start(previous.value.inspection.map(({ check }) => ({ ...check, ...emptyCounts })))
  }
  function recheck() {
    start(checks.value.map(row => ({ ...row, ...emptyCounts })))
  }
  function clear(storageKey = key.value) {
    if (storageKey) {
      try { retireInspection(storageKey,commandId.value) }
      catch { draftWarning.value = 'Could not clear this browser’s saved inspection. Recheck before reuse.' }
    }
    inspecting.value = expanded.value = confirmed.value = false
    checks.value = []
    holding.value = ''
  }
  watch([key, options.reset], () => {
    inspecting.value = expanded.value = confirmed.value = false
    checks.value = []
    holding.value = draftWarning.value = ''
    if (!key.value) return
    try {
      const raw = localStorage.getItem(key.value)
      if (raw) {
        const draft = JSON.parse(raw)
        if (!Array.isArray(draft.checks) || !draft.checks.length || draft.checks.length > 64 ||
            !draft.checks.every(valid.PieceCheck) || typeof draft.holding !== 'string') throw new ContractFailure()
        if (!Number.isInteger(draft.revision) || typeof draft.commandId !== 'string' || !/^[0-9a-f-]{36}$/.test(draft.commandId))
          throw new ContractFailure()
        start(draft.checks)
        inspectedRevision.value = draft.revision
        commandId.value = draft.commandId
        holding.value = draft.holding
        draftWarning.value = 'Resumed the unsaved inspection on this browser. Confirm the same physical figure before saving.'
      }
    } catch { draftWarning.value = 'Could not restore this inspection. Check each piece again.' }
  }, { immediate: true })
  watch([checks, holding], () => {
    confirmed.value = false
    if (!key.value || !inspecting.value) return
    try {
      if (checks.value.length) localStorage.setItem(key.value, JSON.stringify({
        checks: checks.value, holding: holding.value, commandId: commandId.value, revision: inspectedRevision.value }))
      else retireInspection(key.value, commandId.value)
    } catch { draftWarning.value = 'This browser could not retain your inspection. Keep it open until saved.' }
  })
  return { board, opened, loading, error, pending, refresh, inspecting, expanded, confirmed, checks, holding, draftWarning,
    previous, totals, stale, revised, commandId, start, reuse, clear, recheck }
}
