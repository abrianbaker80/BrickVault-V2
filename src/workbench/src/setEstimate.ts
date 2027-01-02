import type { Catalog, PartOutReview } from './api'
import { fractionDigits, knownReceiptCost } from './receiving'
import { parseAllocation, scaledMinor } from './minorAmounts'
import type { componentGuide } from './componentGuide'

export type OutputPlan = { catalog: string; revision: number; quantity: string; disposition: '' | 'stock' | 'retained' }
export type Component = { key: string; item: Catalog; quantity: number }
export type Reference = ReturnType<typeof componentGuide>
export type ComponentPlan = { components: Component[]; retained: number; unresolved: number }

// Price the exact catalog revision once, including when its units will be split across bins.
export function componentPlan(lines: OutputPlan[], catalog: Catalog[]): ComponentPlan {
  const items = new Map(catalog.map(item => [item.id, item]))
  const components = new Map<string, Component>()
  let retained = 0, unresolved = 0, total = 0
  for (const line of lines) {
    const item = items.get(line.catalog), quantity = Number(line.quantity)
    if (!item || item.revision !== line.revision || !line.disposition || !/^\d{1,7}$/.test(line.quantity) ||
        quantity < 1 || quantity > 1_000_000) {
      unresolved++
      continue
    }
    total += quantity
    if (line.disposition === 'retained') {
      retained += quantity
      continue
    }
    if (!item.integrationEligible || !['part', 'minifigure'].includes(item.itemType) || item.condition === 'unknown' ||
        (item.itemType === 'part' && (item.colorState !== 'known' || item.colorId === null))) {
      unresolved++
      continue
    }
    const key = item.id + '/' + item.revision
    const existing = components.get(key)
    if (existing) existing.quantity += quantity
    else components.set(key, { key, item, quantity })
  }
  return { components: [...components.values()], retained, unresolved: unresolved + Number(total > 1_000_000) }
}

export function quotedPrice(text: string, currency: string) {
  try { return scaledMinor(parseAllocation(text, fractionDigits(currency))) }
  catch { return undefined }
}

export function itemBasis(review: PartOutReview) {
  const { sourceItemCostMinor: cost, currency, sourceItemCostPrecision } = review
  return cost !== null && knownReceiptCost(cost, currency, sourceItemCostPrecision) ? scaledMinor(cost) : undefined
}

export function priceComponents(plan: ComponentPlan, currency: string, quotes: Record<string, string>,
  dated: boolean, guides: ReadonlyMap<string, Reference>, staleCatalog: ReadonlySet<string>) {
  let quantity = 0, covered = 0, subtotal = 0n
  const rules = new Set<string>()
  const rows = plan.components.map(row => {
    const stale = staleCatalog.has(row.key)
    const quote = quotes[row.key]?.trim()
    const guide = guides.get(row.key)
    const value = guide?.value
    // A half-entered manual quote cannot silently revert to a different source.
    const unit = stale ? undefined : quote ? (dated ? quotedPrice(quote, currency) : undefined) :
      value && scaledMinor(value.minor)
    const amount = unit === undefined ? undefined : unit * BigInt(row.quantity)
    quantity += row.quantity
    if (amount !== undefined) {
      subtotal += amount
      covered += row.quantity
      if (!quote && value) rules.add(value.rule)
    }
    return { ...row, stale, quote, guide, unit, amount }
  })
  const mixed = rules.size > 1
  const complete = !mixed && !plan.unresolved && covered === quantity && quantity > 0
  return { rows, mixed, quantity, covered, subtotal, complete }
}
