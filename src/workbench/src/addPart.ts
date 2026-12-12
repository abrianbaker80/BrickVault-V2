import type { components } from './schema'
import { read, addPartPath, checkedAddPart, type Catalog, type CatalogInput, type Location, type Purchase } from './api'
import { fractionDigits, legacyPriceCompatible } from './receiving'
import { contentKey, type Contents } from './setContents'
import * as valid from './validators.cjs'

type Schema = components['schemas']
export type AddPartBody = Schema['AddPartCommand']
export type AddPartReceipt = Schema['AddPartReceipt']
export type AddPartBins = Schema['AddPartBinSuggestions']
export type AddPartGuide = Schema['AddPartPriceGuide']
export type AddPartSaved = { commandId: string; entityId: string; revision: number; correlationId: string; kind: 'add-part'; addPart: AddPartReceipt }
export type AddPartNotice = { receipt: AddPartReceipt; catalogId: string; catalogRevision: number; quantity: number; binCode: string }
export type AddPartDestination = { location: Location; confirmedCode: string; lockBin?: AddPartBody['lockBin'] }
export type CatalogSeed = Partial<Pick<CatalogInput, 'itemNumber' | 'name' | 'itemType' | 'condition'>>

// A pool is repeated on each contributing purchase. Count its full quantity
// once, even when the original purchase no longer contributes any units.
export function matchingOfferPrices(purchases: Purchase[], item: Catalog, currency: string,
  contents: Contents | undefined, description: string) {
  const prices = new Map<number, number>()
  if (!item.integrationEligible || (item.itemType === 'set' && !contents)) return []
  for (const purchase of purchases) {
    for (const offer of purchase.offers) {
      if (!offer.backingCurrent || offer.catalogId !== item.id || offer.catalogRevision !== item.revision ||
          offer.currency !== currency || (!offer.priceScaleVerified && !legacyPriceCompatible(currency)) ||
          contentKey(offer.setContents) !== contentKey(contents) || (offer.buyerDescription ?? '') !== description ||
          (offer.pool && offer.pool.originPurchaseId !== purchase.id)) continue
      const units = offer.pool?.totalBackedQuantity ?? offer.backedQuantity
      if (units > 0) prices.set(offer.unitPriceMinor, (prices.get(offer.unitPriceMinor) ?? 0) + units)
    }
  }
  return Array.from(prices, ([minor, units]) => ({ minor, units })).sort((a, b) => b.units - a.units || a.minor - b.minor)
}

export const unitCostSyntax = /^\d{1,10}(?:\.\d{1,10})?$/
export function exactReceiptCost(text: string, quantity: number, currency: string): number | null {
  const entered = text.trim()
  if (!entered) return null
  if (!unitCostSyntax.test(entered)) throw new Error('Enter a nonnegative cost per piece or leave it unknown.')
  const [whole, fraction = ''] = entered.split('.')
  const pieces = BigInt(quantity)
  const denominator = 10n ** BigInt(fraction.length)
  const numerator = BigInt(whole + fraction) * pieces * 10n ** BigInt(fractionDigits(currency))
  if (numerator % denominator !== 0n)
    throw new Error('The exact receipt total cannot be represented in ' + currency + ' minor units. Adjust the cost or quantity.')
  const result = numerator / denominator
  if (result > 100000000n) throw new Error('Total item cost exceeds the allowed range.')
  return Number(result)
}

const scope = (workspaceId: string) => ({ headers: { 'X-Workspace-Id': workspaceId } })

export async function addPartReadback(workspaceId: string, body: AddPartBody) {
  const result = await read(addPartPath + '/' + encodeURIComponent(body.commandId), valid.AddPartReceipt, scope(workspaceId))
  return checkedAddPart(result, body)
}

export function suggestAddPartBins(workspaceId: string, catalogId: string, revision: number, quantity: number) {
  const query = new URLSearchParams({ catalogId, catalogRevision: String(revision), quantity: String(quantity), limit: '8' })
  return read(addPartPath + '/bins?' + query, valid.AddPartBinSuggestions, scope(workspaceId))
}

export function suggestAddPartPrice(workspaceId: string, catalogId: string, revision: number, currency: string) {
  const query = new URLSearchParams({ catalogId, catalogRevision: String(revision), currency })
  return read(addPartPath + '/price-guide?' + query, valid.AddPartPriceGuide, scope(workspaceId))
}
