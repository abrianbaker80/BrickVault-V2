import type { Catalog, PartOutReview } from './api'
import { parseSetList, setMatches, type SetItem } from './setList'
import type { OutputPlan } from './setEstimate'
import { contentKey } from './setContents'

type Match = { id: string; revision: number }
export type SetReference = {
  version: 1; edition: string; source: string; observed: string; rights: 'operator-owned' | 'permitted'
  xml: string; choices: (Match | null)[]
}
export type Count = { match: Match | null; found: string; held: boolean }
export type SetSheet = {
  reference: SetReference; units: number; items: SetItem[]; counts: Count[]
  extra: Count[]; allocations: Allocation[]
}
export type Allocation = OutputPlan & { bin: string; binRevision: number; basis: '' | 'known' | 'unassigned'; amount: string }

export function edition(set: Catalog) {
  return JSON.stringify([set.id, set.revision, set.itemNumber, set.variant, set.condition, set.completeness])
}
export function receiptKey(page: PartOutReview) {
  const { layer, location } = page.position
  return JSON.stringify([edition(layer.currentCatalog), layer.catalogRevision, layer.purchaseId, page.purchaseRevision,
    layer.deliveryId, location.id, location.revision, contentKey(layer.setContents), page.currency])
}
export function localDay(asOf: string) {
  const stamp = new Date(asOf)
  return new Date(stamp.getTime() - stamp.getTimezoneOffset() * 60_000).toISOString().slice(0, 10)
}
export const pin = (item: Catalog): Match => ({ id: item.id, revision: item.revision })
export const candidateKey = (kind: string, number: string, condition: string, color: number | null) =>
  JSON.stringify([kind, number, condition, kind === 'minifigure' ? null : color])
export function eligible(item: Catalog) {
  return (item.itemType === 'part' || item.itemType === 'minifigure') && item.condition !== 'unknown' &&
    setMatches(item, { kind: item.itemType, number: item.itemNumber, condition: item.condition,
      color: item.itemType === 'minifigure' ? null : item.colorId, quantity: 1 })
}
export function catalogIndex(catalog: Catalog[]) {
  const bySpec = new Map<string, Catalog[]>()
  const byId = new Map<string, Catalog>()
  for (const item of catalog) {
    if (!eligible(item)) continue
    const key = candidateKey(item.itemType, item.itemNumber, item.condition, item.colorId)
    if (!bySpec.has(key)) bySpec.set(key, [])
    bySpec.get(key)!.push(item)
    byId.set(item.id, item)
  }
  return { bySpec, byId }
}
type Index = ReturnType<typeof catalogIndex>
export const optionsFor = (item: SetItem, index: Index) =>
  index.bySpec.get(candidateKey(item.kind, item.number, item.condition, item.color)) ?? []

export function expectedItems(ref: SetReference, set: Catalog, today: string) {
  if (ref?.version !== 1 || ref.edition !== edition(set) || typeof ref.xml !== 'string' ||
      typeof ref.source !== 'string' || !ref.source.trim() || ref.source.length > 120 ||
      !['operator-owned', 'permitted'].includes(ref.rights) || typeof ref.observed !== 'string' ||
      !/^\d{4}-\d\d-\d\d$/.test(ref.observed) || !Number.isFinite(Date.parse(ref.observed)) ||
      new Date(ref.observed).toISOString().slice(0,10) !== ref.observed || ref.observed > today)
    throw new Error('Check the set edition, list source, rights and observation date.')
  const items = parseSetList(ref.xml)
  if (!Array.isArray(ref.choices) || ref.choices.length !== items.length || !ref.choices.every(validMatch))
    throw new Error('Check the catalog choices on the contents list.')
  return items
}
function validMatch(m: Match | null) {
  return m === null || (m && typeof m.id === 'string' && m.id.length === 36 && Number.isInteger(m.revision) && m.revision > 0)
}
function validCount(row: Count) {
  return row && validMatch(row.match) && typeof row.found === 'string' && row.found.length <= 7 && typeof row.held === 'boolean'
}
export function validSize(items: SetItem[], units: number) {
  return Number.isInteger(units) && units > 0 && items.reduce((n, i) => n + i.quantity, 0) * units <= 1_000_000
}
export function startSheet(reference: SetReference, items: SetItem[], units: number, index: Index): SetSheet {
  if (!validSize(items, units)) throw new Error('Choose fewer sets. The expected total cannot exceed 1,000,000 pieces.')
  const counts = items.map((item, i) => {
    const choices = optionsFor(item, index)
    const unique = choices.length === 1 && choices[0].variant === null
    const match = reference.choices[i] ?? (unique ? pin(choices[0]) : null)
    return { match, found: '', held: false }
  })
  return { reference, items, units, counts, extra: [], allocations: [] }
}
export function restoreSheet(raw: string, receipt: string, set: Catalog, today: string) {
  const saved = JSON.parse(raw)
  if (saved?.version !== 1 || typeof saved.id !== 'string' || saved.id.length !== 36 || saved.receipt !== receipt) throw new Error('The receipt or its bin has changed. Start a new count.')
  const { reference, units, counts, extra, allocations } = saved as SetSheet
  const items = expectedItems(reference, set, today)
  if (!validSize(items, units) || !Array.isArray(counts) || items.length !== counts.length || !counts.every(validCount) ||
      !Array.isArray(extra) || extra.length + items.length > 2000 || !extra.every(validCount) ||
      !Array.isArray(allocations) || allocations.length > 2000 || !allocations.every(a => a &&
        typeof a.bin === 'string' && Number.isInteger(a.binRevision) && typeof a.amount === 'string' && a.amount.length <= 40 &&
        (a.basis === '' || a.basis === 'known' || a.basis === 'unassigned')))
    throw new Error('The saved count is incomplete. Start a new count.')
  return { reference, units, counts, extra, allocations, items } as SetSheet
}

// Expected pieces inform the estimate only. Blank counts never authorize physical outputs.
export function reviewSheet(sheet: SetSheet, index: Index) {
  const estimate: OutputPlan[] = [], outputs: OutputPlan[] = []
  let pending = 0, missing = 0, extra = 0, expected = 0, found = 0
  const ids = new Set<string>()
  const rows = [...sheet.counts, ...sheet.extra].map((row, i) => {
    const spec = sheet.items[i] as SetItem | undefined
    const target = spec ? spec.quantity * sheet.units : 0
    const choices = spec ? optionsFor(spec, index) : []
    const chosen = row.match && index.byId.get(row.match.id)
    const item = chosen && chosen.revision === row.match?.revision && (!spec || setMatches(chosen, spec)) ? chosen : undefined
    const valid = /^\d{1,7}$/.test(row.found) && Number(row.found) <= 1_000_000
    const actual = valid ? Number(row.found) : undefined
    const duplicate = !!item && ids.has(item.id)
    if (item) ids.add(item.id)
    else if (spec) for (const candidate of choices) ids.add(candidate.id)
    const matched = !!item && !duplicate
    const verified = (spec && actual === 0) || (matched && actual !== undefined && actual > 0)
    if (!verified) pending++
    expected += target
    if (!duplicate && actual !== undefined) {
      found += actual
      missing += Math.max(0, target - actual)
      extra += Math.max(0, actual - target)
    }
    if (!(spec && actual === 0)) {
      const line: OutputPlan = { catalog: matched ? item.id : '', revision: matched ? item.revision : 0,
        quantity: row.found === '' && spec ? String(target) : row.found,
        disposition: row.held ? 'retained' : 'stock' }
      estimate.push(line)
      if (verified) outputs.push(line)
    }
    return { row, spec, target, choices, item, actual, duplicate, verified, index: i }
  })
  return { rows, estimate, outputs, pending, missing, extra, expected, found,
    complete: pending === 0 && found > 0 && found <= 1_000_000 }
}

export function allocationFor(line: OutputPlan, allocations: Allocation[]) {
  return allocations.find(a => line.catalog === a.catalog && line.revision === a.revision &&
    line.disposition === a.disposition && line.quantity === a.quantity)
}
