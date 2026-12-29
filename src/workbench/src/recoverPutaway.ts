import { api, ContractFailure, type ReceivingCommand, type StockPosition } from './api'
import { sameLabel } from './binLabels'
import { contentKey } from './setContents'

type Putaway = Extract<ReceivingCommand, { kind: 'putaway' }>['body']

export async function recoverPutaway(body: Putaway) {
  const audit = await api.workspace(true)
  if (!audit.complete) throw new ContractFailure()
  const matches = audit.audit.filter(row => row.commandId === body.commandId)
  if (!matches.length) return
  const entry = matches[0]
  if (matches.length !== 1 || entry.kind !== 'putaway' || entry.revision !== body.expectedRevision + 1)
    throw new ContractFailure()

  // A later transfer can empty this position. Verify the original count at its
  // recorded revision, never the balance currently visible in the bin.
  let after = ''
  let previous: StockPosition | undefined
  const seen = new Set<string>()
  while (!seen.has(after)) {
    seen.add(after)
    const page = await api.positionTimeline(entry.entityId, after, previous)
    const layer = page.position.layer
    if (!page.complete || page.originPlacementId !== entry.entityId ||
        page.purchaseId !== body.purchaseId || page.deliveryId !== body.deliveryId ||
        page.location.id !== body.locationId || layer.catalogId !== body.catalogId ||
        (body.confirmedCatalogRevision != null && layer.catalogRevision !== body.confirmedCatalogRevision) ||
        (body.setContents && contentKey(layer.setContents) !== contentKey(body.setContents))) throw new ContractFailure()
    const rows = page.events.filter(event => event.commandId === body.commandId)
    if (rows.length) {
      const row = rows[0]
      if (rows.length !== 1 || row.kind !== 'putaway' || row.id !== entry.entityId ||
          row.purchaseRevision !== entry.revision || row.correlationId !== entry.correlationId ||
          row.quantity !== body.quantity || row.physicalDelta !== body.quantity ||
          !row.locationCodeAtEvent || !sameLabel(row.locationCodeAtEvent, body.confirmedLocationCode))
        throw new ContractFailure()
      return entry
    }
    if (!page.nextAfter) break
    previous = page.position
    after = page.nextAfter
  }
  throw new ContractFailure()
}
