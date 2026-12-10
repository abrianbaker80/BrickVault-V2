import { ContractFailure, read } from './api'
import type { components } from './schema'
import * as valid from './validators.cjs'

type Schema = components['schemas']
export type Custody = Schema['FulfillmentCustodyPage']
export type PickSource = Schema['FulfillmentPickSource']
export type Balance = Schema['FulfillmentBalance']
export type Parcel = Schema['FulfillmentParcel']
export type CustodyCommand = Omit<Schema['FulfillmentCommand'], 'commandId'>
export type CustodyTarget =
  | { action: 'pick' | 'short' | 'substitution'; source: PickSource }
  | { action: 'pack' | 'recover' | 'return' | 'inspect'; balance: Balance }
  | { action: 'handoff'; parcel: Parcel }

export const custodyActions = {
  pick: 'Confirm pick', short: 'Report short pick', substitution: 'Record proposed substitution',
  pack: 'Verify and pack', handoff: 'Record carrier handoff', recover: 'Recover stock',
  return: 'Receive return', inspect: 'Inspect returned stock'
} as const

export const balanceStates: Record<string,string> = {
  picked: 'In tote', packed: 'Packed on hand', shipped: 'Handed to carrier',
  recovery: 'Awaiting recovery', quarantine: 'Quarantined'
}
export function custodyPath(orderId: string) { return 'fulfillment/orders/' + encodeURIComponent(orderId) + '/custody' }
export async function readCustody(workspaceId: string, orderId: string) {
  const page = await read(custodyPath(orderId), valid.FulfillmentCustodyPage, { headers: { 'X-Workspace-Id':workspaceId } })
  if (page.orderId !== orderId || new Set(page.parcels.map(p => p.id)).size !== page.parcels.length) throw new ContractFailure()
  return page
}
