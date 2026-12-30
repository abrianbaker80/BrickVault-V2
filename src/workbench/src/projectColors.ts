import { ContractFailure, read, type Catalog } from './api'
import { sameIdentity } from './catalogEntry'
import * as valid from './validators.cjs'
import type { components } from './schema'

export function alternateColor(original: Catalog, other: Catalog) {
  return original.itemType === 'part' && original.colorState === 'known' && other.colorState === 'known' &&
    original.colorId !== null && other.colorId !== null && original.colorId !== other.colorId &&
    original.id !== other.id && original.integrationEligible && other.integrationEligible &&
    sameIdentity({ ...original, colorId: other.colorId }, other)
}

export type ColorChange = components['schemas']['ProjectColorPage']['changes'][number]

export async function colorChanges(workspaceId: string, id: string, revision: number, before?: number) {
  const query = new URLSearchParams({ through: String(revision) })
  if (before !== undefined) query.set('before', String(before))
  const result = await read('build-projects/' + encodeURIComponent(id) + '/color-changes?' + query,
    valid.ProjectColorPage, { headers: { 'X-Workspace-Id': workspaceId } })
  if (result.projectId !== id || result.throughRevision !== revision || (result.more && result.changes.length !== 25))
    throw new ContractFailure()
  let previous = before ?? revision + 1
  for (const row of result.changes) {
    if (row.revision >= previous || !alternateColor(row.change.original, row.change.replacement)) throw new ContractFailure()
    previous = row.revision
  }
  return result
}
