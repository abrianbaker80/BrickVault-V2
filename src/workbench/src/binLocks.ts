import { ContractFailure, InvalidCommand, read, type Catalog } from './api'
import type { components } from './schema'
import * as valid from './validators.cjs'

type Schema = components['schemas']
export type BinLockSnapshot = Schema['BinLockSnapshot']
export type BinLockRow = Schema['BinLockRow']
export type BinLockPart = Schema['BinLockPart']
export type BinLockChange = Schema['BinLockCommand'] | Schema['BinLockPolicyCommand']

export function matchesBinLock(part: BinLockPart, item: Catalog): boolean {
  return item.itemType === 'part' && item.colorState === 'known' && item.colorId === part.colorId &&
    item.source === part.source && item.itemNumber === part.itemNumber && item.variant === part.variant
}

export function binLockLabel(part: BinLockPart): string {
  return [part.itemNumber, part.variant, 'Color ID ' + part.colorId, part.source.replaceAll('\uFEFF', '⟨BOM⟩')]
    .filter(Boolean).join(' · ')
}

export async function readBinLocks(workspaceId: string): Promise<BinLockSnapshot> {
  const snapshot = await read('bin-locks', valid.BinLockSnapshot, { headers: { 'X-Workspace-Id': workspaceId } })
  const { policy, locks } = snapshot
  if (new Set(locks.map(row => row.locationId)).size !== locks.length ||
      (policy.version === 0 ? policy.commandId !== null || !policy.enabled : !policy.commandId)) throw new ContractFailure()
  return snapshot
}

export function confirmsBinLock(change: BinLockChange, result: BinLockRow | BinLockSnapshot['policy']) {
  if (result.commandId !== change.commandId || result.version !== change.expectedVersion + 1) return false
  if ('enabled' in change) return 'enabled' in result && result.enabled === change.enabled
  return 'locationId' in result && result.locationId === change.locationId && (result.part?.catalogId ?? null) === change.catalogId
}

export async function saveBinLock(workspaceId: string, csrf: string, change: BinLockChange) {
  const options = { method: 'POST', body: JSON.stringify(change), headers: {
    'Content-Type': 'application/json', 'X-Workspace-Id': workspaceId, 'X-CSRF-Token': csrf
  } }
  if (!workspaceId || !csrf) throw new InvalidCommand('Sign in to change bin locks.')
  if ('enabled' in change) {
    if (!valid.BinLockPolicyCommand(change)) throw new InvalidCommand('Refresh the bin lock setting before changing it.')
    const policy = await read('bin-locks/policy', valid.BinLockPolicy, options)
    if (!confirmsBinLock(change, policy)) throw new ContractFailure()
  } else {
    if (!valid.BinLockCommand(change)) throw new InvalidCommand('Review the selected bin and part before saving.')
    const row = await read('bin-locks', valid.BinLockRow, options)
    if (!confirmsBinLock(change, row)) throw new ContractFailure()
  }
}
