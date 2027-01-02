import { ContractFailure, emptyId, read } from './api'
import type { components } from './schema'
import * as valid from './validators.cjs'
import { checkFinishedSources, checkFinishedParcels, sameFinishedSources, type FinishedSource, type OrderDetail } from './fulfillmentOrders'

type Schema = components['schemas']
export type Custody = Schema['FulfillmentCustodyPage']
export type PickSource = Schema['FulfillmentPickSource']
export type Balance = Schema['FulfillmentBalance']
export type Parcel = Schema['FulfillmentParcel']
export type ShippedBuild = Schema['ShippedBuild']
export type CustodyCommand = Omit<Schema['FulfillmentCommand'], 'commandId'>
export type FinishedAction = 'finished-pick' | 'finished-restore' | 'finished-pack' | 'finished-unpack'
export type CustodyTarget =
  | { action: 'pick' | 'short' | 'substitution'; source: PickSource }
  | { action: 'pack' | 'recover' | 'return' | 'inspect'; balance: Balance }
  | { action: 'handoff'; parcel: Parcel; finished: FinishedSource[] }

export const custodyActions = {
  'finished-return': 'Received finished item into quarantine',
  'finished-pack': 'Packed finished item into parcel', 'finished-unpack': 'Unpacked finished item into tote',
  'finished-pick': 'Picked finished item into tote', 'finished-restore': 'Returned inspected finished item to bin',
  pick: 'Confirm pick', short: 'Report short pick', substitution: 'Record proposed substitution',
  pack: 'Verify and pack', handoff: 'Record carrier handoff', recover: 'Recover stock',
  return: 'Receive return', inspect: 'Inspect returned stock'
} as const

export const balanceStates: Record<string,string> = {
  picked: 'In tote', packed: 'Packed on hand', shipped: 'Handed to carrier',
  recovery: 'Awaiting recovery', quarantine: 'Quarantined'
}
export function custodyPath(orderId: string) { return 'fulfillment/orders/' + encodeURIComponent(orderId) + '/custody' }
export function matchesFinishedSources(order: OrderDetail, page: Custody) {
  const expected = order.lines.flatMap(line => line.finished ? [line.finished] : [])
  const lots = new Set(expected.map(row => row.inventoryId)), positions = new Set(expected.map(row => row.positionId))
  return sameFinishedSources(expected, page.finished ?? []) &&
    ![...page.sources, ...page.balances].some(row => lots.has(row.inventoryId) || positions.has(row.positionId))
}

export function finishedInParcel(page: Custody, parcel: Parcel) {
  return page.finished?.filter(row => row.parcelId === parcel.id) ?? []
}

export function handoffHold(page: Custody, parcel: Parcel) {
  if (parcel.handoffEventId || !parcel.packedQuantity) return ''
  if (page.balances.some(row => row.parcelId === parcel.id && row.state === 'recovery'))
    return 'Recover the affected stock before confirming this parcel.'
  const finished = finishedInParcel(page, parcel)
  if (finished.length && page.finishedHandoff !== true)
    return 'Carrier handoff is on hold while this parcel contains a finished item.'
  const packed = page.balances.filter(row => row.parcelId === parcel.id && row.state === 'packed')
  if (packed.reduce((quantity, row) => quantity + row.quantity, finished.length) !== parcel.packedQuantity ||
      packed.some(row => row.toteCode !== parcel.toteCode || row.parcelLabel !== parcel.label))
    return 'The packed contents could not be verified. Refresh custody and review this parcel.'
  if (finished.some(row => !row.catalog?.integrationEligible || !row.reserved || row.review || row.inspectionRequired))
    return 'Review the finished buyer reservation before confirming this parcel.'
  if (finished.length && !parcel.handoffLabels?.length)
    return 'Verify postage for this parcel before recording carrier handoff.'
  return ''
}
export async function readCustody(workspaceId: string, orderId: string) {
  const page = await read(custodyPath(orderId), valid.FulfillmentCustodyPage, { headers: {
    'X-Workspace-Id': workspaceId, 'X-BrickVault-Finished-Manifest': '1',
  } })
  if (page.orderId !== orderId || new Set(page.parcels.map(p => p.id)).size !== page.parcels.length) throw new ContractFailure()
  const documents = new Set<string>()
  const packs = new Set<string>(), positions = new Set<string>()
  const history = new Map(page.events.map(event => [event.id, event]))
  const receipts = new Set<string>()
  if (history.size !== page.events.length || (page.finishedReturns && !page.finishedHandoff)) throw new ContractFailure()
  for (const parcel of page.parcels) {
    const builds = parcel.shippedBuilds ?? []
    if (builds.length > parcel.packedQuantity) throw new ContractFailure()
    for (const build of builds) {
      const handoff = history.get(build.handoffId), pack = history.get(build.packId)
      if (!page.finishedHandoff || parcel.handoffEventId !== build.handoffId || build.handoffId === emptyId ||
          handoff?.action !== 'handoff' || handoff.parcelId !== parcel.id || handoff.orderRevision !== build.orderRevision ||
          handoff.recordedAt !== build.handedAt || pack?.action !== 'finished-pack' || pack.parcelId !== parcel.id ||
          pack.positionId !== build.positionId || pack.inventoryId !== build.inventoryId ||
          build.packId === emptyId || build.positionId === emptyId || packs.has(build.packId) || positions.has(build.positionId))
        throw new ContractFailure()
      const receipt = build.returned
      if (receipt) {
        const event = history.get(receipt.id)
        if (!page.finishedReturns || receipt.id === emptyId || receipt.locationId === emptyId || receipts.has(receipt.id) ||
            event?.action !== 'finished-return' || event.parcelId !== parcel.id || event.positionId !== build.positionId ||
            event.inventoryId !== build.inventoryId || event.recordedAt !== receipt.receivedAt ||
            !!receipt.observedContents !== !!build.setContents) throw new ContractFailure()
        receipts.add(receipt.id)
      }
      packs.add(build.packId)
      positions.add(build.positionId)
    }
    for (const label of parcel.handoffLabels ?? []) {
      // The schema validates nonempty fields. JavaScript trim() also
      // strips U+FEFF from historical carrier names accepted by .NET.
      if (documents.has(label.documentId) || label.documentId === emptyId) throw new ContractFailure()
      documents.add(label.documentId)
    }
  }
  for (const event of page.events) {
    if (event.action === 'finished-return' && !receipts.has(event.id)) throw new ContractFailure()
    if (event.finishedReviewId && (!page.finishedReturnReview || event.finishedReviewId === emptyId ||
        event.action !== 'finished-restore' || !event.positionId || event.positionId === emptyId)) throw new ContractFailure()
    if (event.finishedObservedContents && !event.finishedReviewId) throw new ContractFailure()
  }
  checkFinishedSources(page.finished ?? [])
  checkFinishedParcels(page.finished ?? [], page.parcels)
  return page
}
