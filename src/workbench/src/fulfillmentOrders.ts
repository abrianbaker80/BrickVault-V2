import { ContractFailure, read } from './api'
import type { components } from './schema'
import * as valid from './validators.cjs'

type Schema = components['schemas']
export type AddressCommand = Schema['FulfillmentAddressCommand']
export type OrderDetail = Schema['FulfillmentOrderDetail']
export type FulfillmentQueue = Schema['FulfillmentQueue']
export type QueueFilter = 'all' | 'ready' | 'review' | 'shortage' | 'pickup' | 'closed'
export const actionLabels: Record<string, string> = {
  'await-contents': 'Await first accepted order', 'review-contents': 'Review order intake',
  'review-shipping': 'Review shipping details', 'review-pickup': 'Review local pickup',
  'await-allocation': 'Await allocation', 'review-line': 'Review order lines', 'review-status': 'Review provider status',
  'review-handoff': 'Reconcile external shipment with local handoff',
  'opening-pick': 'Pick reserved opening stock', 'opening-pack': 'Verify tote and pack opening stock',
  'opening-packed': 'Packed and reserved · Verify postage and tracking',
  'opening-handoff': 'Verify tracked parcels for carrier handoff',
  'opening-local': 'Review earlier handoffs before reconciling the shipment',
  'opening-dispatch': 'Check tracking, shipment status and Drive Thru in the simulator',
  'opening-sent': 'Shipment confirmed in the simulator. Refresh order discovery.',
  'opening-closed': 'Shipment and buyer notice verified in the simulator',
  'opening-dispatch-review': 'Review tracking for the shipped parcel before continuing',
  'opening-reconcile': 'Reconcile the changed order with its shipped parcels',
  'opening-unpack': 'Inspect packed pieces before returning them to the tote',
  'opening-count-review': 'Review the opening count shortage in Inventory',
  'opening-review': 'Review protected opening reservations',
  'opening-inspect': 'Inspect pieces in totes before returning them',
  'review-restock': 'Review the observed marketplace restock',
  'review-dispatch': 'Review tracking and shipment status',
  'review-refund': 'Review refund evidence',
  'short-pick': 'Resolve short pick', 'resolve-shortage': 'Resolve shortage', pick: 'Pick from bin',
  pack: 'Verify tote and pack', handoff: 'Review parcel for handoff', dispatch: 'Review marketplace confirmation',
  closed: 'View closed order', recover: 'Inspect and recover stock'
}
export const addressLabels: Record<string, string> = {
  original: 'Original destination', approved: 'Operator approved', changed: 'Changed since earlier intake', missing: 'Incomplete destination'
}

export async function readQueue(workspace: string, filter: QueueFilter, before?: string) {
  const query = new URLSearchParams({ filter })
  if (before) query.set('before', before)
  const result = await read('fulfillment/orders?' + query, valid.FulfillmentQueue, { headers: { 'X-Workspace-Id': workspace } })
  if (result.filter !== filter || new Set(result.orders.map(row => row.orderId)).size !== result.orders.length ||
      (result.nextBefore && result.nextBefore !== result.orders.at(-1)?.orderId)) throw new ContractFailure()
  return result
}
export async function readOrder(workspace: string, orderId: string, before?: string) {
  const query = before ? '?' + new URLSearchParams({ before }) : ''
  const result = await read('fulfillment/orders/' + encodeURIComponent(orderId) + query, valid.FulfillmentOrderDetail,
    { headers: { 'X-Workspace-Id': workspace } })
  if (result.order.orderId !== orderId || (result.order.addressState === 'approved' && !result.addressReview) ||
      new Set(result.openingReservations.map(row => row.inventoryId)).size !== result.openingReservations.length ||
      result.openingReservations.some(row => row.inBin + row.inTote + row.packed !== row.reserved) ||
      new Set(result.lines.map(line => line.inventoryId)).size !== result.lines.length) throw new ContractFailure()
  return result
}
