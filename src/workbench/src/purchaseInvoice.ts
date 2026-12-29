import type { Purchase } from './api'
import { knownReceiptCost } from './receiving'
import { scaledMinor, sumMinor } from './minorAmounts'

type Invoice = NonNullable<Purchase['invoice']>
type Component = Invoice['components'][number]

export const componentNames = {
  freight: 'Freight',
  fee: 'Fee',
  discount: 'Discount',
  unclassified: 'Unclassified purchase charge'
} as const

export function componentValue(row: Component) {
  return row.componentKind === 'discount' && row.amountMinor ? -row.amountMinor : row.amountMinor
}

// On complete reads verify the signed subtotals against the original supplier receipts and invoice entries.
// Derived stock layers carry costs forward from those receipts.
export function validInvoice(purchase: Purchase, allocationSupported: boolean) {
  const invoice = purchase.invoice
  if (!invoice) return false
  const original = invoice.components.filter(row => row.componentKind === 'unclassified')
  if (purchase.pendingChargeMinor === null ? original.length !== 0 :
    original.length !== 1 || original[0].id !== purchase.id || original[0].amountMinor !== purchase.pendingChargeMinor ||
    original[0].source !== purchase.source || original[0].revision !== 1) return false
  if (new Set(invoice.components.map(row => row.id)).size !== invoice.components.length ||
      new Set(invoice.components.map(row => row.revision)).size !== invoice.components.length ||
      invoice.components.some(row => row.revision > purchase.revision)) return false
  const receipts = purchase.deliveries.map(delivery =>
    knownReceiptCost(delivery.itemCostMinor,purchase.currency,delivery.itemCostPrecision) ? delivery.itemCostMinor : null)
  const components = invoice.components.map(row =>
    knownReceiptCost(row.amountMinor,purchase.currency,row.amountPrecision) ? componentValue(row) : null)
  const remaining = components.slice()
  for (const [index,row] of invoice.components.entries()) {
    if (row.effectiveDate !== undefined && (!allocationSupported || row.componentKind === 'unclassified')) return false
    if (row.allocatedMinor === undefined) continue
    const amount = components[index]
    if (!allocationSupported || row.componentKind === 'unclassified' || amount === null ||
        Math.sign(row.allocatedMinor) !== Math.sign(amount) || Math.abs(row.allocatedMinor) > Math.abs(amount)) return false
    remaining[index] = amount - row.allocatedMinor
  }
  const matches = (reported: string | null, amounts: (number | null)[]) => {
    const values = amounts.filter(value => value !== null)
    return values.length ? reported !== null && scaledMinor(reported) === sumMinor(values) : reported === null
  }
  return invoice.unknownReceiptCount === receipts.filter(value => value === null).length &&
    invoice.unknownComponentCount === components.filter(value => value === null).length &&
    matches(invoice.knownNetMinor, [...receipts, ...components]) && matches(invoice.unappliedMinor, remaining)
}
