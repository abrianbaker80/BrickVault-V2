import { ContractFailure, emptyId, isMarketplaceId, read } from './api'
import type { components } from './schema'
import * as valid from './validators.cjs'
import { contentKey } from './setContents'

type Schema = components['schemas']
export type AddressCommand = Schema['FulfillmentAddressCommand']
export type OrderDetail = Schema['FulfillmentOrderDetail']
export type FinishedSource = Schema['FinishedFulfillmentSource']
export function checkFinishedSources(rows: FinishedSource[]) {
  const lots = new Set<string>(), reservedPositions = new Set<string>()
  for (const row of rows) {
    if (!isMarketplaceId(row.inventoryId) || lots.has(row.inventoryId) || !row.binCode.trim() ||
        [row.eventId, row.positionId, row.bindingId, row.locationId].includes(emptyId) ||
        (row.reserved && reservedPositions.has(row.positionId)) ||
        Boolean(row.pickId) !== Boolean(row.toteCode) || (row.pickId && (!row.reserved || row.pickId === emptyId || !row.toteCode?.trim() || !row.catalog)) ||
        Boolean(row.packId) !== Boolean(row.parcelId) || Boolean(row.packId) !== Boolean(row.parcelLabel) ||
        (row.packId && (!row.pickId || row.packId === emptyId || row.parcelId === emptyId || !row.parcelLabel?.trim())) ||
        (row.catalog?.itemType === 'set') !== !!row.setContents) throw new ContractFailure()
    lots.add(row.inventoryId)
    if (row.reserved) reservedPositions.add(row.positionId)
  }
  return lots
}

export function checkFinishedParcels(rows: FinishedSource[], parcels: Schema['FulfillmentParcel'][]) {
  const packed = new Map<string, number>(), packIds = new Set<string>()
  const byId = new Map(parcels.map(p => [p.id, p]))
  for (const row of rows) {
    if (!row.packId) continue
    const parcel = byId.get(row.parcelId!)
    if (packIds.has(row.packId) || !parcel || parcel.handoffEventId ||
        parcel.toteCode !== row.toteCode || parcel.label !== row.parcelLabel) throw new ContractFailure()
    packIds.add(row.packId)
    const units = 1 + (packed.get(parcel.id) ?? 0)
    if (units > parcel.packedQuantity) throw new ContractFailure()
    packed.set(parcel.id, units)
  }
}

export function sameFinishedSources(first: FinishedSource[], second: FinishedSource[]) {
  if (first.length !== second.length) return false
  const expected = new Map(first.map(row => [row.inventoryId, row]))
  for (const row of second) {
    const match = expected.get(row.inventoryId)
    if (!match || match.eventId !== row.eventId || match.positionId !== row.positionId ||
        match.locationId !== row.locationId || match.binCode !== row.binCode || match.bindingId !== row.bindingId ||
        match.reserved !== row.reserved || match.review !== row.review || match.inspectionRequired !== row.inspectionRequired ||
        match.packId !== row.packId || match.parcelId !== row.parcelId || match.parcelLabel !== row.parcelLabel ||
        match.pickId !== row.pickId || match.toteCode !== row.toteCode || contentKey(match.setContents) !== contentKey(row.setContents) ||
        !sameFinishedCatalog(match.catalog, row.catalog))
      return false
    expected.delete(row.inventoryId)
  }
  return true
}
function sameFinishedCatalog(a: FinishedSource['catalog'], b: FinishedSource['catalog']) {
  if (!a || !b) return a === b
  return (Object.keys(a) as (keyof typeof a)[]).every(key => a[key] === b[key])
}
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
  'opening-protected': 'Opening stock reserved · Fulfillment on hold',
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
function checkOpeningDemand(detail: OrderDetail) {
  const seen = new Set<string>()
  for (const review of detail.openingDemandReviews) {
    const { orders, positions, blockers, incrementalQuantity, eligibleUnclaimedQuantity, shortfall } = review
    const current = orders.find(row => row.orderId === detail.order.orderId)
    if (seen.has(review.inventoryId) || !current ||
        new Set(orders.map(row => row.orderId)).size !== orders.length ||
        new Set(positions.map(row => row.positionId)).size !== positions.length ||
        [...orders, ...positions].some(row => row.blockers.some(reason => !blockers.includes(reason)))) throw new ContractFailure()
    seen.add(review.inventoryId)
    for (const row of orders) {
      if (row.blockers.length) {
        if (row.incrementalQuantity != null) throw new ContractFailure()
      } else if (row.requestedQuantity == null || row.revision == null || row.requestedQuantity < row.protectedQuantity ||
          row.incrementalQuantity !== row.requestedQuantity - row.protectedQuantity) throw new ContractFailure()
    }
    if (positions.some(p => p.binQuantity !== p.protectedQuantity + p.buildQuantity + p.unclaimedQuantity))
      throw new ContractFailure()

    const totals = [incrementalQuantity, eligibleUnclaimedQuantity, shortfall]
    if (blockers.some(reason => reason !== 'count-shortage' && reason !== 'archived-bin')) {
      if (totals.some(n => n != null)) throw new ContractFailure()
      continue
    }
    // A blocked bin can be excluded without losing corroboration of the order.
    if (!positions.length || orders.some(row => row.blockers.length) ||
        blockers.some(reason => !positions.some(p => p.blockers.includes(reason))) ||
        current.revision !== detail.order.revision ||
        current.requestedQuantity !== detail.lines.find(line => line.inventoryId === review.inventoryId)?.quantity ||
        current.protectedQuantity !== (detail.openingReservations.find(row => row.inventoryId === review.inventoryId)?.reserved ?? 0))
      throw new ContractFailure()
    const requested = orders.reduce((n, row) => n + row.incrementalQuantity!, 0)
    const eligible = positions.reduce((n, p) => n + (p.blockers.length ? 0 : p.unclaimedQuantity), 0)
    if (incrementalQuantity !== requested || eligibleUnclaimedQuantity !== eligible ||
        shortfall !== Math.max(0, requested - eligible)) throw new ContractFailure()
  }
}

export async function readOrder(workspace: string, orderId: string, before?: string) {
  const query = before ? '?' + new URLSearchParams({ before }) : ''
  const result = await read('fulfillment/orders/' + encodeURIComponent(orderId) + query, valid.FulfillmentOrderDetail,
    { headers: { 'X-Workspace-Id': workspace } })
  if (result.order.orderId !== orderId || (result.order.addressState === 'approved' && !result.addressReview) ||
      new Set(result.openingReservations.map(row => row.inventoryId)).size !== result.openingReservations.length ||
      result.openingReservations.some(row => row.inBin + row.inTote + row.packed !== row.reserved) ||
      new Set(result.lines.map(line => line.inventoryId)).size !== result.lines.length) throw new ContractFailure()
  checkOpeningDemand(result)
  checkFinishedSources(result.lines.flatMap(line => line.finished ? [line.finished] : []))
  for (const line of result.lines) {
    const source = line.finished
    if (!source) continue
    if (source.inventoryId !== line.inventoryId || line.sources.length || line.quantity < 0 || line.shortfall < 0 ||
        line.reserved !== Number(source.reserved) ||
        (!source.review && line.shortfall !== Math.max(0, line.quantity - line.reserved))) throw new ContractFailure()
  }
  const held = result.protection
  if (!!held !== (result.order.nextAction === 'opening-protected') ||
      (held && (result.reservationChoices.length || !result.openingReservations.some(
        row => row.inventoryId === held.inventoryId && row.reserved === held.quantity && row.inBin === held.quantity))))
    throw new ContractFailure()
  if (new Set(result.reservationChoices.map(row => row.positionId)).size !== result.reservationChoices.length)
    throw new ContractFailure()
  for (const choice of result.reservationChoices) {
    const view = result.openingDemandReviews[0]
    const buyer = view?.orders.find(row => row.orderId === orderId)
    const bin = view?.positions.find(row => row.positionId === choice.positionId)
    if (result.openingDemandReviews.length !== 1 || !view || view.inventoryId !== choice.inventoryId ||
        view.blockers.length || view.shortfall !== 0 || view.incrementalQuantity !== choice.quantity ||
        choice.orderId !== orderId || !buyer || buyer.revision !== 1 || buyer.protectedQuantity !== 0 ||
        buyer.incrementalQuantity !== choice.quantity || !bin || bin.unclaimedQuantity < choice.quantity)
      throw new ContractFailure()
  }
  return result
}
