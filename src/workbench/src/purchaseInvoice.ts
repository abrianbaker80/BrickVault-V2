import type { Purchase } from './api'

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
export function validInvoice(purchase: Purchase) {
  const invoice = purchase.invoice
  if (!invoice) return false
  const original = invoice.components.filter(row => row.componentKind === 'unclassified')
  if (purchase.pendingChargeMinor === null ? original.length !== 0 :
    original.length !== 1 || original[0].id !== purchase.id || original[0].amountMinor !== purchase.pendingChargeMinor ||
    original[0].source !== purchase.source || original[0].revision !== 1) return false
  if (new Set(invoice.components.map(row => row.id)).size !== invoice.components.length ||
      new Set(invoice.components.map(row => row.revision)).size !== invoice.components.length ||
      invoice.components.some(row => row.revision > purchase.revision)) return false
  const receipts = purchase.deliveries.map(delivery => delivery.itemCostMinor)
  const components = invoice.components.map(componentValue)
  const known = (amounts: (number | null)[]) => {
    const values = amounts.filter(value => value !== null)
    return values.length ? values.reduce((sum, value) => sum + BigInt(value), 0n).toString() : null
  }
  return invoice.unknownReceiptCount === receipts.filter(value => value === null).length &&
    invoice.unknownComponentCount === components.filter(value => value === null).length &&
    invoice.knownNetMinor === known([...receipts, ...components]) && invoice.unappliedMinor === known(components)
}
