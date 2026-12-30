import { ContractFailure, read, type Catalog, type ProjectCommand } from './api'
import type { components } from './schema'
import * as valid from './validators.cjs'
import { sameIdentity } from './catalogEntry'
import { sourceLabel } from './catalogVisuals'

type Schema = components['schemas']
export type Project = Schema['BuildProjectRow']
export type Projects = Schema['BuildProjectWorkspace']
export type ProjectControls = {
  enabled: boolean; pending: boolean; feedback: string; workspaceId: string
  dispatch: (command: ProjectCommand) => Promise<{ entityId: string; revision: number } | undefined>
}

export function partDescription(item: Catalog) {
  return [item.itemType, item.variant, item.colorId === null ? item.colorState : 'Color ID ' + item.colorId,
    item.condition, item.completeness, sourceLabel(item)].filter(Boolean).join(' · ')
}

export function totals(project: Project) {
  let required = 0, missing = 0, reviews = 0
  for (const line of project.lines) {
    required += line.quantity
    missing += line.missingQuantity
    if (line.currentRevision !== line.catalog.revision) reviews++
  }
  const coverage = (required - missing) / required
  return { required, missing, reviews, coverage, score: Math.floor((required - missing) * 100 / required) }
}

export function byPriority(a: Project, b: Project) {
  return Number(a.priority > 10) - Number(b.priority > 10) ||
    b.priority - a.priority || a.name.localeCompare(b.name) || a.id.localeCompare(b.id)
}

type Shared = {
  catalog: Catalog; required: number; available: number
  plans: { id: string; name: string; priority: number; quantity: number }[]
}

// Each matching line sees the same stock. Sum the requirements and count that stock once.
export function activeDemand(projects: Project[]) {
  const demand = new Map<string, Shared>()
  for (const plan of projects.filter(row => !row.archived).sort(byPriority)) {
    for (const line of plan.lines) {
      if (line.catalog.revision !== line.currentRevision) continue
      const { id, name, priority } = plan
      const group: Shared = demand.get(line.catalog.id) ?? {
        catalog: line.catalog, required: 0, available: line.availableQuantity, plans: []
      }
      group.required += line.quantity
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
  const result = await read('build-projects', valid.BuildProjectWorkspace, { headers: { 'X-Workspace-Id': workspaceId } })
  const projects = new Set<string>()
  const revisions = new Map<string, number>()
  const current = new Map<string, Project['lines'][number]>()
  if (!result.complete || result.scope !== 'build-projects') throw new ContractFailure()
  for (const project of result.projects) {
    if (projects.has(project.id) || !project.lines.length) throw new ContractFailure()
    projects.add(project.id)
    const items = new Set<string>()
    for (const line of project.lines) {
      const { catalog, currentRevision, bins, availableQuantity, missingQuantity, quantity } = line
      if (items.has(catalog.id) || !catalog.integrationEligible || (currentRevision !== 0 && currentRevision < catalog.revision) ||
          (currentRevision !== catalog.revision && availableQuantity !== 0) ||
          !Number.isSafeInteger(availableQuantity) || availableQuantity < 0 ||
          missingQuantity !== Math.max(0, quantity - availableQuantity) ||
          new Set(bins.map(bin => bin.locationId)).size !== bins.length ||
          bins.some(bin => !Number.isSafeInteger(bin.availableQuantity) || bin.availableQuantity <= 0) ||
          bins.reduce((count, bin) => count + bin.availableQuantity, 0) !== availableQuantity) throw new ContractFailure()
      if (revisions.has(catalog.id) && revisions.get(catalog.id) !== currentRevision) throw new ContractFailure()
      revisions.set(catalog.id, currentRevision)
      if (currentRevision === catalog.revision) {
        const prior = current.get(catalog.id)
        if (prior && (!sameIdentity(prior.catalog, catalog) || prior.availableQuantity !== availableQuantity ||
            prior.bins.length !== bins.length || bins.some((bin, index) => {
              const other = prior.bins[index]
              return other.locationId !== bin.locationId || other.code !== bin.code || other.availableQuantity !== bin.availableQuantity
            }))) throw new ContractFailure()
        current.set(catalog.id, line)
      }
      items.add(catalog.id)
    }
  }
  return result
}
