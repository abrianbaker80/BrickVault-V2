import { ContractFailure, InvalidCommand, read } from './api'
import type { components } from './schema'
import * as valid from './validators.cjs'

type Schema = components['schemas']
export type StorageRules = Schema['StorageRules']
export type StorageCheck = Schema['StorageCheck']
export type StoragePolicy = Schema['StoragePolicy']
export type StorageBin = Schema['StorageBin']
export type StorageItem = Schema['StorageItem']
type StorageRow = StoragePolicy | StorageBin | StorageItem
export type StorageCommand = Schema['StoragePolicyCommand'] | Schema['StorageBinCommand'] | Schema['StorageItemCommand']

export function isStorageCommand(value: unknown): value is StorageCommand {
  return valid.StoragePolicyCommand(value) || valid.StorageBinCommand(value) || valid.StorageItemCommand(value)
}

export function currentStorageRow(rules: StorageRules, change: StorageCommand): StorageRow | undefined {
  if ('locationId' in change) return rules.bins.find(row => row.locationId === change.locationId)
  if ('catalogId' in change) return rules.items.find(row => row.catalogId === change.catalogId)
  return rules.policy
}

export function confirmsStorageChange(change: StorageCommand, row: StorageRow) {
  const { expectedVersion, ...fields } = change
  const current: Record<string, unknown> = row
  return row.version === expectedVersion + 1 && Object.entries(fields).every(([key, value]) => current[key] === value)
}

export async function readStorageRules(workspace: string) {
  const rules = await read('storage-rules', valid.StorageRules, { headers: { 'X-Workspace-Id': workspace } })
  if ((rules.policy.commandId === null) !== (rules.policy.version === 0) ||
      new Set(rules.bins.map(row => row.locationId)).size !== rules.bins.length ||
      new Set(rules.items.map(row => row.catalogId)).size !== rules.items.length) throw new ContractFailure()
  return rules
}

export async function saveStorageRules(workspace: string, csrf: string, change: StorageCommand) {
  if (!isStorageCommand(change)) throw new InvalidCommand('Review the storage settings before saving.')
  const options = { method: 'POST', body: JSON.stringify(change), headers: {
    'Content-Type': 'application/json', 'X-Workspace-Id': workspace, 'X-CSRF-Token': csrf
  } }
  const row = 'locationId' in change ? await read('storage-rules/bins', valid.StorageBin, options) :
    'catalogId' in change ? await read('storage-rules/items', valid.StorageItem, options) :
    await read('storage-rules/policy', valid.StoragePolicy, options)
  if (!confirmsStorageChange(change, row)) throw new ContractFailure()
}

export function checkStoragePlacement(workspace: string, location: string, catalog: string, revision: number,
  quantity: number, reviewedRevision?: number) {
  const query = new URLSearchParams({ locationId: location, catalogId: catalog,
    catalogRevision: String(revision), quantity: String(quantity) })
  if (reviewedRevision) query.set('reviewedCatalogRevision', String(reviewedRevision))
  return read('storage-rules/check?' + query, valid.StorageCheck, { headers: { 'X-Workspace-Id': workspace } })
}

const percent = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 })
export function storageFitLabel(fit: StorageCheck) {
  if (fit.projectedFill !== null) return 'Projected fill ' + percent.format(fit.projectedFill) + '%' +
    (fit.allowed && !fit.verified ? ' · Check fit by hand' : '')
  if (!fit.allowed) return 'Does not meet storage rules'
  if (!fit.verified) return 'Measurement coverage incomplete'
  return 'Measured fit'
}
