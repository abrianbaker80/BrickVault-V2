import { ContractFailure, read, type Catalog, type ProjectCommand } from './api'
import type { components } from './schema'
import * as valid from './validators.cjs'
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
  return { required, missing, reviews }
}

export async function getProjects(workspaceId: string) {
  const result = await read('build-projects', valid.BuildProjectWorkspace, { headers: { 'X-Workspace-Id': workspaceId } })
  const projects = new Set<string>()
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
      items.add(catalog.id)
    }
  }
  return result
}
