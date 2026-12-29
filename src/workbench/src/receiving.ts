import type { Catalog } from './api'
import { scaledMinor } from './minorAmounts'
import legacyCurrencies from '../../BrickVault.Api/legacy-offer-price-currencies.json' with { type: 'json' }
import offerCurrencyScales from '../../BrickVault.Api/offer-currency-scales.json' with { type: 'json' }

export function putawayLink(purchaseId: string, deliveryId: string) {
  return '#receiving/' + purchaseId + '/putaway/' + deliveryId
}

const compatibleCurrencies = new Set(legacyCurrencies)
export function legacyPriceCompatible(currency: string) {
  return compatibleCurrencies.has(currency)
}

export function recordedOfferPrice(offer: { currency: string; unitPriceMinor: number; priceScaleVerified?: boolean }) {
  if (offer.priceScaleVerified === true || legacyPriceCompatible(offer.currency)) {
    return money(offer.unitPriceMinor, offer.currency) + ' per unit'
  }
  return offer.currency + ' · ' + offer.unitPriceMinor + ' recorded minor units per unit. Verify the original price.'
}

export function itemLabel(catalog: Catalog[], id: string, recordedRevision?: number | null) {
  const row = catalog.find(item => item.id === id)
  if (!row) return 'Catalog record ' + id + (recordedRevision ? ' · Revision ' + recordedRevision : '')
  const color = row.colorState === 'known' ? 'color ' + row.colorId : row.colorState
  const description = [row.itemNumber, row.variant, row.name, color, row.condition, row.completeness].filter(Boolean).join(' · ')
  if (recordedRevision && recordedRevision !== row.revision) {
    return `Recorded catalog ${id} · Revision ${recordedRevision}. Current catalog (revision ${row.revision}) · ${description}`
  }
  return description
}

// Settlement and offer amounts use this scale. Item costs can retain fractions of a minor unit.
// Non-default minor units from ISO 4217 List One, published 2026-09-17.
const currencyScales: Readonly<Record<string, number>> = offerCurrencyScales

export function fractionDigits(currency: string) {
  return currencyScales[currency.toUpperCase()] ?? 2
}
export function money(minor: number | string | null, currency: string) {
  if (minor === null) return 'Unknown'
  const digits = fractionDigits(currency)
  const scaled = scaledMinor(minor)
  const negative = scaled < 0n
  const amount = (negative ? -scaled : scaled).toString().padStart(digits + 4, '0')
  const units = BigInt(amount.slice(0, -digits - 3))
  const fraction = amount.slice(-digits - 3).replace(/0+$/, '').padEnd(digits, '0')
  const format = new Intl.NumberFormat('en', {
    style: 'currency', currency, currencyDisplay: 'code',
    minimumFractionDigits: fraction.length, maximumFractionDigits: fraction.length
  })
  // Intl needs negative zero to retain the sign on amounts smaller than one whole unit.
  const signed = negative ? (units === 0n ? -0 : -units) : units
  return format.formatToParts(signed).map(part => part.type === 'fraction' ? fraction : part.value).join('')
}

export function knownReceiptCost(minor: number | string | null, currency: string, precision?: string) {
  if (minor === null) return false
  return precision === undefined ? /^0+(?:\.0+)?$/.test(String(minor)) || legacyPriceCompatible(currency) :
    precision === 'verified' || precision === 'legacy-compatible' || precision === 'invariant-zero'
}

export function receiptCost(minor: number | string | null, currency: string, precision?: string) {
  if (minor === null || knownReceiptCost(minor, currency, precision)) return money(minor, currency)
  return currency + ' · ' + minor + ' recorded units · precision unknown'
}

export function parseMoney(text: string, currency: string) {
  const digits = fractionDigits(currency)
  const parts = /^(\d+)(?:\.(\d+))?$/.exec(text.trim())
  if (!parts || (parts[2]?.length ?? 0) > digits) throw new Error('Enter a valid ' + currency + ' amount with up to ' + digits + ' decimal places.')
  const minor = Number(parts[1] + (parts[2] || '').padEnd(digits, '0'))
  if (!Number.isSafeInteger(minor) || minor > 100000000) throw new Error('Amount exceeds the allowed range.')
  return minor
}
