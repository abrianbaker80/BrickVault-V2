import type { InventorySweepSummary, InventorySweepDetail } from './api'

export function validSweep(attempt: InventorySweepSummary) {
  const { scopes, status, finishedAt } = attempt
  if (scopes.length !== 2 || scopes[0].scope !== 'Y' || scopes[1].scope !== 'S') return false
  if ((status === 'unfinished') !== (finishedAt === null) ||
      (status === 'complete') !== scopes.every(scope => scope.status === 'read')) return false
  return scopes.every(scope => {
    if (scope.status === 'read') return scope.observedAt !== null && scope.lotCount !== null && scope.reason === null
    if (scope.lotCount !== null) return false
    if (scope.status === 'failed') return scope.observedAt !== null
    return scope.observedAt === null && (scope.status !== 'pending' || status === 'unfinished')
  })
}

export function validSweepLots({ attempt, lots }: InventorySweepDetail) {
  if (new Set(lots.map(lot => lot.inventoryId)).size !== lots.length) return false
  const counts = { Y: 0, S: 0 }
  for (const lot of lots) {
    if (lot.isStockRoom !== (lot.scope === 'S') || lot.stockRoomId !== (lot.isStockRoom ? 'A' : null)) return false
    counts[lot.scope]++
  }
  return attempt.scopes.every(scope => counts[scope.scope] === (scope.lotCount ?? 0))
}
