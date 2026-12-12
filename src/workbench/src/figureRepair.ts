import type { Catalog } from './api'
import type { FigureBoard, FigureRepairCommand } from './figures'
import { unchecked } from './figureInspection'

export type Bag = FigureBoard['bags'][number]
export type Source = FigureBoard['sources'][number]
export type Replacement = FigureRepairCommand['replacements'][number]
type Piece = Bag['inspection'][number]
export type Choice = { catalogId: string; untracked: string; found: string; sources: { positionId: string; quantity: string }[] }
export type RepairDraft = { locationId: string; rows: Choice[] }

export function effective(piece: Piece) { return piece.alternate ?? piece.part }

export function sameIdentity(recorded: Catalog, latest?: Catalog) {
  return !!latest?.integrationEligible && latest.id === recorded.id && latest.itemType === recorded.itemType &&
    latest.itemNumber === recorded.itemNumber && latest.variant === recorded.variant && latest.source === recorded.source &&
    latest.completeness === recorded.completeness && latest.condition === recorded.condition && latest.colorState === recorded.colorState && latest.colorId === recorded.colorId
}

export function combinedShortages(bags: Bag[]) {
  const groups = new Map<string, { key: string; part: Catalog; missing: number; wrong: number; damaged: number;
    unchecked: number; bags: string[] }>()
  for (const bag of bags) {
    if (bag.completed) continue
    for (const piece of bag.inspection) {
      const part = effective(piece), check = piece.check
      if (check.required === check.present) continue
      const key = part.id + ':' + part.revision
      const group = groups.get(key) ?? { key, part, missing: 0, wrong: 0, damaged: 0, unchecked: 0, bags: [] as string[] }
      group.missing += check.missing
      group.damaged += check.damaged
      group.wrong += check.wrong
      group.unchecked += unchecked(check)
      group.bags.push(bag.reference)
      groups.set(key, group)
    }
  }
  return [...groups.values()].sort((a, b) => a.part.itemNumber.localeCompare(b.part.itemNumber))
}

export const draftName = (key: string, bag: Bag) => key + ':repair:' + bag.deliveryId

export function newDraft(bag: Bag): RepairDraft {
  return { locationId: '', rows: bag.inspection.map(piece => ({
    catalogId: effective(piece).id, untracked: '', found: '', sources: []
  })) }
}

// Read back only choices, never command IDs, physical checks, bin confirmations or revisions.
export function restoreDraft(bag: Bag, raw: string): RepairDraft {
  const parsed: RepairDraft = JSON.parse(raw)
  if (typeof parsed.locationId !== 'string' || !Array.isArray(parsed.rows) || parsed.rows.length !== bag.inspection.length)
    throw new Error('Incomplete draft.')
  const positions = new Set<string>()
  const rows = parsed.rows.map(({ catalogId, found, untracked, sources }, index) => {
    const check = bag.inspection[index].check
    if (catalogId !== effective(bag.inspection[index]).id || typeof found !== 'string' || typeof untracked !== 'string' ||
        !Array.isArray(sources) || sources.length > check.required || (!unchecked(check) && found) ||
        (check.required === check.present && (untracked || sources.length))) throw new Error('Invalid part.')
    return { catalogId, found, untracked, sources: sources.map(({ positionId, quantity }) => {
      if (typeof positionId !== 'string' || typeof quantity !== 'string' || positions.has(positionId))
        throw new Error('Invalid stock position.')
      positions.add(positionId)
      return { positionId, quantity }
    }) }
  })
  return { locationId: parsed.locationId, rows }
}

export const count = (value: string) => value === '' ? 0 : /^\d{1,3}$/.test(value) ? Number(value) : NaN

export function coverage(piece: Piece, choice: Choice) {
  return piece.check.required - piece.check.present - count(choice.found) - count(choice.untracked) -
    choice.sources.reduce((total, donor) => total + count(donor.quantity), 0)
}

export function usableSources(sources: Source[], currency: string, current?: Catalog) {
  if (!current) return []
  return sources.filter(source => source.currency === currency && source.freeQuantity > 0 &&
    source.catalogId === current.id && source.catalogRevision === current.revision)
}
