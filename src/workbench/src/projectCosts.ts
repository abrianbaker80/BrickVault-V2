import { ContractFailure, read } from './api'
import type { Project } from './buildProjects'
import { scaledMinor } from './minorAmounts'
import type { components } from './schema'
import * as valid from './validators.cjs'

type Preview = components['schemas']['ProjectMaterialCosts']
export type ProjectCost = Pick<Preview['receipts'][number],
  'currency' | 'quantity' | 'itemCostMinor' | 'adjustmentMinor' | 'adjustmentsComplete' | 'untrackedMaterials'>

export async function readProjectMaterialCosts(workspaceId: string, id: string, revision: number, sale?: { amount: number; currency: string }) {
  const query = new URLSearchParams({ revision: String(revision) })
  if (sale) {
    query.set('saleMinor', String(sale.amount))
    query.set('saleCurrency', sale.currency)
  }
  const result = await read('build-projects/' + encodeURIComponent(id) + '/material-costs?' + query,
    valid.ProjectMaterialCosts, { headers: { 'X-BrickVault-Project-Custody': '1', 'X-Workspace-Id': workspaceId,
      'X-BrickVault-Project-Sources': '1', 'X-BrickVault-Project-Opening-Reservations': '1' } })
  if (result.projectId !== id || result.revision !== revision) throw new ContractFailure()
  for (const material of result.openingMaterials ?? []) {
    let amount: bigint
    try { amount = scaledMinor(material.itemCostMinor) }
    catch { throw new ContractFailure() }
    if (amount < 0n) throw new ContractFailure()
  }
  return result
}

export function materialHoldsMatch(project: Project, result: Preview, exactPurchaseRevision = false) {
  const remaining = new Map(project.lines.flatMap(line => line.holds.map(hold => [hold.holdId, hold] as const)))
  const deliveries = new Set<string>()
  for (const row of result.receipts) {
    if (deliveries.has(row.deliveryId)) throw new ContractFailure()
    deliveries.add(row.deliveryId)
    let units = 0, review = 0
    for (const hold of row.holds) {
      const original = remaining.get(hold.holdId)
      if (!original || (Object.keys(original) as (keyof typeof hold)[]).some(field =>
        (field !== 'purchaseRevision' || exactPurchaseRevision) && original[field] !== hold[field])) return false
      remaining.delete(hold.holdId)
      if (hold.credited) units += hold.remainingQuantity
      else review += hold.remainingQuantity
    }
    if (units !== row.quantity || review !== row.reviewQuantity ||
        (!units && (row.itemCostMinor !== null || row.adjustmentMinor !== '0'))) throw new ContractFailure()
  }
  const opening = new Map(project.lines.flatMap(line => (line.openingReservations ?? []).map(hold => [hold.holdId, hold] as const)))
  for (const material of result.openingMaterials ?? []) {
    const hold = opening.get(material.holdId)
    if (!hold || hold.revision !== material.revision || hold.remainingQuantity !== material.quantity || hold.credited !== material.credited)
      return false
    opening.delete(material.holdId)
  }
  return remaining.size === 0 && opening.size === 0
}

export function materialTotals(receipts: readonly ProjectCost[]) {
  const rows = new Map<string, { units: number; unknown: number; untracked: boolean; known: bigint; adjustments: bigint; incomplete: boolean }>()
  for (const receipt of receipts) {
    if (!receipt.quantity) continue
    const row = rows.get(receipt.currency) ?? { units: 0, unknown: 0, untracked: false, known: 0n, adjustments: 0n, incomplete: false }
    row.untracked ||= !!receipt.untrackedMaterials
    row.units += receipt.quantity
    if (receipt.itemCostMinor === null) row.unknown += receipt.quantity
    else row.known += scaledMinor(receipt.itemCostMinor)
    row.adjustments += scaledMinor(receipt.adjustmentMinor)
    row.incomplete ||= !receipt.adjustmentsComplete
    rows.set(receipt.currency, row)
  }
  return rows
}
