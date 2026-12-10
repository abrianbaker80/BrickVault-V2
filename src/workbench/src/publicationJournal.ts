import type { PublicationIntent, PublicationResolution } from './api'
import * as valid from './validators.cjs'

export type SavedPublication = {
  body: PublicationIntent | PublicationResolution
  intentId?: string
  needsReconciliation?: boolean
}

type ProfileRecord = Omit<SavedPublication, 'needsReconciliation'> & { scope: string }
const prefix = 'brickvault.v2.publication.'
const commands = prefix + 'pending.'
const reconciliation = prefix + 'reconciliation.'
const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i
const workspacePrefix = (workspace: string) => commands + workspace + '.'
const commandKey = (workspace: string, id: string) => workspacePrefix(workspace) + id
const reviewKey = (workspace: string, id: string) => reconciliation + workspace + '.' + id

function parse(content: string, scope: string): SavedPublication {
  const item = JSON.parse(content)
  if (!item || (item.needsReconciliation !== undefined && typeof item.needsReconciliation !== 'boolean') ||
      !(item.intentId ? typeof item.intentId === 'string' && uuid.test(item.intentId) && valid.PublicationResolutionCommand(item.body) :
        valid.PublicationIntentCommand(item.body) && item.body.offerId === scope)) throw new Error('Invalid publication recovery record')
  if (scope !== 'journal' && !uuid.test(scope) &&
      !(scope.startsWith('request.') && scope.slice('request.'.length) === item.intentId))
    throw new Error('Invalid publication recovery scope')
  return item
}

export function rememberPublication(workspace: string, scope: string, item: SavedPublication) {
  const key = commandKey(workspace, item.body.commandId)
  const existing = localStorage.getItem(key)
  if (existing === null) {
    const record: ProfileRecord = { body: item.body, intentId: item.intentId, scope }
    localStorage.setItem(key, JSON.stringify(record))
  } else {
    const record = JSON.parse(existing) as ProfileRecord
    const original = parse(existing, record.scope)
    if (original.intentId !== item.intentId || JSON.stringify(original.body) !== JSON.stringify(item.body))
      throw new Error('Conflicting publication recovery record')
  }
  if (item.needsReconciliation) localStorage.setItem(reviewKey(workspace, item.body.commandId), 'true')
}

export function migratePublicationJournal(workspace: string) {
  const legacy = prefix + workspace + '.'
  for (const key of Object.keys(sessionStorage)) {
    if (!key.startsWith(legacy)) continue
    const content = sessionStorage.getItem(key)
    if (content === null) continue
    const origin = key.slice(legacy.length)
    rememberPublication(workspace, origin, parse(content, origin))
    sessionStorage.removeItem(key)
  }
}

export function readPublicationJournal(workspace: string, scope: string) {
  migratePublicationJournal(workspace)
  return Object.keys(localStorage).filter(key => key.startsWith(workspacePrefix(workspace))).sort().flatMap(key => {
    const content = localStorage.getItem(key)
    if (content === null) return []
    const record = JSON.parse(content) as ProfileRecord
    const item = parse(content, record.scope)
    if (key !== commandKey(workspace, item.body.commandId)) throw new Error('Invalid publication recovery identity')
    if (scope !== 'journal' && record.scope !== scope &&
        (item.intentId ? 'request.' + item.intentId : 'offerId' in item.body ? item.body.offerId : '') !== scope) return []
    return [{ ...item, needsReconciliation: localStorage.getItem(reviewKey(workspace, item.body.commandId)) === 'true' }]
  })
}

export function markPublicationReconciliation(workspace: string, commandId: string) {
  localStorage.setItem(reviewKey(workspace, commandId), 'true')
}

export function forgetPublication(workspace: string, commandId: string) {
  localStorage.removeItem(commandKey(workspace, commandId))
  localStorage.removeItem(reviewKey(workspace, commandId))
}

export function publicationJournalChanged(event: StorageEvent, workspace: string) {
  return event.storageArea === localStorage && (event.key === null ||
    event.key.startsWith(workspacePrefix(workspace)) || event.key.startsWith(reconciliation + workspace + '.'))
}
