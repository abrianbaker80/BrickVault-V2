import { ContractFailure, emptyId, read } from './api'
import type { components } from './schema'
import * as valid from './validators.cjs'
import { checkFinishedSources, checkFinishedParcels, sameFinishedSources, type OrderDetail } from './fulfillmentOrders'

type Schema = components['schemas']
export type Custody = Schema['FulfillmentCustodyPage']
export type PickSource = Schema['FulfillmentPickSource']
export type Balance = Schema['FulfillmentBalance']
export type Parcel = Schema['FulfillmentParcel']
export type CustodyCommand = Omit<Schema['FulfillmentCommand'], 'commandId'>
export type FinishedAction = 'finished-pick' | 'finished-restore' | 'finished-pack' | 'finished-unpack'
export type CustodyTarget =
  | { action: 'pick' | 'short' | 'substitution'; source: PickSource }
  | { action: 'pack' | 'recover' | 'return' | 'inspect'; balance: Balance }
  | { action: 'handoff'; parcel: Parcel }

export const custodyActions = {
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
    !page.sources.some(row => lots.has(row.inventoryId) || positions.has(row.positionId))
}
export async function readCustody(workspaceId: string, orderId: string) {
  const page = await read(custodyPath(orderId), valid.FulfillmentCustodyPage, { headers: { 'X-Workspace-Id':workspaceId } })
  if (page.orderId !== orderId || new Set(page.parcels.map(p => p.id)).size !== page.parcels.length) throw new ContractFailure()
  const documents = new Set<string>()
  for (const parcel of page.parcels) {
    for (const label of parcel.handoffLabels ?? []) {
      // The schema validates nonempty fields. JavaScript trim() also
      // strips U+FEFF from historical carrier names accepted by .NET.
      if (documents.has(label.documentId) || label.documentId === emptyId) throw new ContractFailure()
      documents.add(label.documentId)
    }
  }
  for (const event of page.events) {
    if (event.finishedReviewId && (!page.finishedReturnReview || event.finishedReviewId === emptyId ||
        event.action !== 'finished-restore' || !event.positionId || event.positionId === emptyId)) throw new ContractFailure()
    if (event.finishedObservedContents && !event.finishedReviewId) throw new ContractFailure()
  }
  checkFinishedSources(page.finished ?? [])
  checkFinishedParcels(page.finished ?? [], page.parcels)
  return page
}
