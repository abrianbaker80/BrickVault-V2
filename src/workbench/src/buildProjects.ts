import { ContractFailure, readWithCapabilities, type Catalog, type ProjectCommand, type TransferControls } from './api'
import type { components } from './schema'
import * as valid from './validators.cjs'
import { sameIdentity } from './catalogEntry'
import { sourceLabel } from './catalogVisuals'
import { validLabel } from './binLabels'

type Schema = components['schemas']
export type Project = Schema['BuildProjectRow']
export type Workflow = Schema['ProjectWorkflow']
export const statusLabels: Record<Workflow['status'], string> = {
  planned: 'Planned', 'in-progress': 'In progress', paused: 'Paused', completed: 'Completed'
}
export const useLabels: Record<Workflow['permanentUse'], string> = {
  undecided: 'Decide later', personal: 'Personal use', resale: 'Finished item for resale'
}
export const openPlan = (plan: Project) => !plan.archived && plan.workflow?.status !== 'completed'
export const combinedPlan = (plan: Project) => openPlan(plan) && plan.workflow?.status !== 'paused'
export const listPlan = (plan: Project, id?: string) => id ? openPlan(plan) && plan.id === id : combinedPlan(plan)
export type Projects = Schema['BuildProjectWorkspace'] & { openingCustodySupported?: boolean; openingUseSupported?: boolean; openingFinishedSupported?: boolean }
export type ProjectControls = TransferControls & {
  dispatch: (command: ProjectCommand) => Promise<{ entityId: string; revision: number } | undefined>
}

export type Requirement = Project['lines'][number]
export type OpeningReservation = Schema['ProjectOpeningReservation']
export type ProjectTarget = {
  id: string; revision: number; name: string; catalogId: string; catalogRevision: number
  purchaseId: string; remaining: number; stale: boolean
}

export const heldFor = (line: Requirement) => line.holds.reduce((n, hold) => n + hold.remainingQuantity, 0)
export const openingReservedFor = (line: Requirement) => (line.openingReservations ?? []).reduce((n, hold) => n + hold.remainingQuantity, 0)
export const protectedFor = (line: Requirement) => heldFor(line) + openingReservedFor(line) + (line.linkedOpeningQuantity ?? 0)
export const creditedReceipt = (line: Requirement) => line.holds.reduce((n, hold) => n + (hold.credited ? hold.remainingQuantity : 0), 0)
export const credited = (line: Requirement) => creditedReceipt(line) +
  (line.openingReservations ?? []).reduce((n, hold) => n + (hold.credited ? hold.remainingQuantity : 0), 0)

// Historical links identify an existing hold but do not reserve stock for this plan.
export const needsHoldReview = (line: Requirement) =>
  line.holds.some(hold => !hold.credited) || (line.openingReservations ?? []).some(hold => !hold.credited)

export function receiptPositions(line: Requirement) {
  const entries = new Map(line.positions.map(position => [position.positionId, position]))
  for (const hold of line.holds) {
    if (!entries.has(hold.positionId)) entries.set(hold.positionId, { ...hold, availableQuantity: 0 })
  }
  return [...entries.values()].map(position => ({
    ...position, holds: line.holds.filter(hold => hold.positionId === position.positionId)
  }))
}

export function partDescription(item: Catalog) {
  const color = item.colorId !== null ? 'Color ID ' + item.colorId :
    item.colorState === 'not-applicable' ? '' : item.colorState
  return [item.itemType, item.variant, color,
    item.condition, item.completeness, sourceLabel(item)].filter(Boolean).join(' · ')
}

export function totals(project: Project) {
  let required = 0, missing = 0, reviews = 0
  for (const line of project.lines) {
    required += line.quantity
    missing += line.missingQuantity
    if (line.currentRevision !== line.catalog.revision || needsHoldReview(line)) reviews++
  }
  const coverage = (required - missing) / required
  return { required, missing, reviews, coverage, score: Math.floor((required - missing) * 100 / required) }
}

export function byPriority(a: Project, b: Project) {
  return Number(a.priority > 10) - Number(b.priority > 10) ||
    b.priority - a.priority || a.name.localeCompare(b.name) || a.id.localeCompare(b.id)
}

type Shared = {
  catalog: Catalog; required: number; available: number; held: number
  awaitingPutaway: Requirement['awaitingPutaway']
  plans: { id: string; name: string; priority: number; quantity: number }[]
}

// Each matching line sees the same stock. Sum the requirements and count that stock once.
export function activeDemand(projects: Project[], projectId?: string) {
  const demand = new Map<string, Shared>()
  for (const plan of projects.filter(row => listPlan(row, projectId)).sort(byPriority)) {
    for (const line of plan.lines) {
      if (line.catalog.revision !== line.currentRevision) continue
      const reserved = credited(line)
      if (reserved === line.quantity) continue
      const { id, name, priority } = plan
      const group: Shared = demand.get(line.catalog.id) ?? {
        catalog: line.catalog, required: 0, available: line.availableQuantity, held: 0, plans: [],
        awaitingPutaway: line.awaitingPutaway
      }
      group.required += line.quantity
      group.held += reserved
      group.available += reserved
      group.plans.push({ id, name, priority, quantity: line.quantity })
      demand.set(line.catalog.id, group)
    }
  }
  return [...demand.values()]
}

export function sharedShortages(projects: Project[]) {
  const shortages = new Map<string, Shared[]>()
  for (const group of activeDemand(projects)) {
    if (group.plans.length < 2 || group.required <= group.available) continue
    for (const plan of group.plans) {
      const rows = shortages.get(plan.id) ?? []
      rows.push(group)
      shortages.set(plan.id, rows)
    }
  }
  return shortages
}

export async function getProjects(workspaceId: string) {
  const { value: result, supports } = await readWithCapabilities('build-projects', valid.BuildProjectWorkspace,
    { headers: { 'X-BrickVault-Project-Custody': '1', 'X-Workspace-Id': workspaceId, 'X-BrickVault-Project-Holds': '1', 'X-BrickVault-Project-Putaway': '1', 'X-BrickVault-Project-Workflow': '1', 'X-BrickVault-Project-Use': '1', 'X-BrickVault-Project-Opening-Links': '1', 'X-BrickVault-Project-Opening-Reservations': '1' } })
  const supported = supports('X-BrickVault-Project-Opening-Custody')
  const projects = new Set<string>()
  const holdIds = new Set<string>()
  const emptyId = '00000000-0000-0000-0000-000000000000'
  const revisions = new Map<string, number>()
  const current = new Map<string, Project['lines'][number]>()
  if (!result.complete || result.scope !== 'build-projects') throw new ContractFailure()
  for (const project of result.projects) {
    if (!project.workflow || projects.has(project.id) || !project.lines.length) throw new ContractFailure()
    if (project.useCommandId && (project.workflow.status !== 'completed' || project.workflow.permanentUse === 'undecided'))
      throw new ContractFailure()
    projects.add(project.id)
    const items = new Set<string>()
    for (const line of project.lines) {
      const { catalog, currentRevision, bins, availableQuantity, missingQuantity, quantity, openingClaimQuantity, linkedOpeningQuantity } = line
      const pending = line.awaitingPutaway
      if (!pending || (pending.length > 0 && currentRevision !== catalog.revision) ||
          new Set(pending.map(delivery => delivery.deliveryId)).size !== pending.length ||
          pending.some(delivery => !Number.isSafeInteger(delivery.intakeQuantity))) throw new ContractFailure()
      const byBin = new Map<string, number>()
      const positionIds = new Set<string>()
      for (const position of line.positions) {
        if (positionIds.has(position.positionId) || !Number.isSafeInteger(position.availableQuantity) ||
            !bins.some(bin => bin.locationId === position.locationId && bin.code === position.code)) throw new ContractFailure()
        positionIds.add(position.positionId)
        byBin.set(position.locationId, (byBin.get(position.locationId) ?? 0) + position.availableQuantity)
      }
      for (const hold of line.holds) {
        if (hold.purchaseRevision === undefined || hold.checkedOut === undefined || !openPlan(project) || holdIds.has(hold.holdId) || hold.projectRevision > project.revision ||
            (hold.credited && currentRevision !== catalog.revision)) throw new ContractFailure()
        holdIds.add(hold.holdId)
      }
      for (const hold of line.openingReservations ?? []) {
        const out = hold.checkedOut ?? 0
        if (!Number.isSafeInteger(out) || out < 0 || out > hold.remainingQuantity ||
            (out > 0 && (!supported || !hold.projectLocationId || hold.projectLocationId === emptyId ||
              hold.projectLocationId === hold.locationId || !validLabel(hold.projectBinCode ?? ''))) ||
            (out === 0 && (hold.projectLocationId != null || hold.projectBinCode != null))) throw new ContractFailure()
        if (!openPlan(project) || holdIds.has(hold.holdId) ||
            [hold.holdId, hold.runId, hold.positionId, hold.locationId].includes(emptyId) ||
            !validLabel(hold.binCode) || !Number.isSafeInteger(hold.remainingQuantity) || hold.remainingQuantity < 1 ||
            !Number.isSafeInteger(hold.revision) || hold.revision < 1 || !Number.isSafeInteger(hold.projectRevision) ||
            hold.projectRevision < 1 || hold.projectRevision > project.revision ||
            (hold.credited && currentRevision !== catalog.revision)) throw new ContractFailure()
        holdIds.add(hold.holdId)
      }
      if (items.has(catalog.id) || !catalog.integrationEligible || (currentRevision !== 0 && currentRevision < catalog.revision) ||
          (currentRevision !== catalog.revision && availableQuantity !== 0) ||
          !Number.isSafeInteger(availableQuantity) || availableQuantity < 0 ||
          (openingClaimQuantity !== undefined && (!Number.isSafeInteger(openingClaimQuantity) || openingClaimQuantity < 1)) ||
          (linkedOpeningQuantity !== undefined && (!Number.isSafeInteger(linkedOpeningQuantity) || linkedOpeningQuantity < 1 ||
            linkedOpeningQuantity > (openingClaimQuantity ?? 0) || !openPlan(project))) ||
          protectedFor(line) > quantity || missingQuantity !== Math.max(0, quantity - availableQuantity - credited(line)) ||
          bins.some(bin => byBin.get(bin.locationId) !== bin.availableQuantity) ||
          new Set(bins.map(bin => bin.locationId)).size !== bins.length ||
          bins.some(bin => !Number.isSafeInteger(bin.availableQuantity) || bin.availableQuantity <= 0) ||
          bins.reduce((count, bin) => count + bin.availableQuantity, 0) !== availableQuantity) throw new ContractFailure()
      if (revisions.has(catalog.id) && revisions.get(catalog.id) !== currentRevision) throw new ContractFailure()
      revisions.set(catalog.id, currentRevision)
      if (currentRevision === catalog.revision) {
        const prior = current.get(catalog.id)
        if (prior && (!sameIdentity(prior.catalog, catalog) || prior.availableQuantity !== availableQuantity ||
            JSON.stringify(prior.awaitingPutaway) !== JSON.stringify(pending) ||
            JSON.stringify(prior.positions) !== JSON.stringify(line.positions) || prior.bins.length !== bins.length || bins.some((bin, index) => {
              const other = prior.bins[index]
              return other.locationId !== bin.locationId || other.code !== bin.code || other.availableQuantity !== bin.availableQuantity
            }))) throw new ContractFailure()
        current.set(catalog.id, line)
      }
      items.add(catalog.id)
    }
  }
  return { ...result, openingCustodySupported: supported, openingUseSupported: supports('X-BrickVault-Project-Opening-Use'),
    openingFinishedSupported: supports('X-BrickVault-Project-Opening-Finished') }
}

// A changed name can be reviewed during inspection. All physical and
// integration fields must still match the original requirement.
export function reviewedName(line: Requirement, current?: Catalog) {
  const recorded = line.catalog
  if (!recorded.integrationEligible || !current?.integrationEligible || current.revision <= recorded.revision ||
      current.revision !== line.currentRevision) return
  const fields = new Set<keyof Catalog>([...Object.keys(recorded), ...Object.keys(current)] as (keyof Catalog)[])
  fields.delete('name')
  fields.delete('revision')
  if ([...fields].every(field => recorded[field] === current[field])) return current
}
