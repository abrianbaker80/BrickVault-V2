import type { components } from './schema'
import { read, addPartPath, checkedAddPart, type Catalog, type CatalogInput, type Location, type Purchase } from './api'
import { fractionDigits, legacyPriceCompatible } from './receiving'
import { receiptTotal } from './minorAmounts'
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

export { unitCostSyntax } from './minorAmounts'
export function exactReceiptCost(text: string, quantity: number, currency: string): number | null {
  return receiptTotal(text, quantity, fractionDigits(currency))
}

const scope = (workspaceId: string) => ({ headers: { 'X-Workspace-Id': workspaceId } })

export async function addPartReadback(workspaceId: string, body: AddPartBody) {
  const result = await read(addPartPath + '/' + encodeURIComponent(body.commandId), valid.AddPartReceipt, scope(workspaceId))
  return checkedAddPart(result, body)
}

export function suggestAddPartBins(workspaceId: string, catalogId: string, revision: number, quantity: number, excludeLocationId?: string) {
  const query = new URLSearchParams({ catalogId, catalogRevision: String(revision), quantity: String(quantity), limit: '10', includeFit: 'true' })
  if (excludeLocationId) query.set('excludeLocationId', excludeLocationId)
  return read(addPartPath + '/bins?' + query, valid.AddPartBinSuggestions, scope(workspaceId))
}

export function suggestAddPartPrice(workspaceId: string, catalogId: string, revision: number, currency: string) {
  const query = new URLSearchParams({ catalogId, catalogRevision: String(revision), currency })
  return read(addPartPath + '/price-guide?' + query, valid.AddPartPriceGuide, scope(workspaceId))
}
