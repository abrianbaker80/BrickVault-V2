import { api, ContractFailure, type BinTransferSnapshot, type TransferCommand } from './api'
import { sameLabel } from './binLabels'

type Movement = BinTransferSnapshot['movements'][number]
type Allocation = Pick<Movement['backing'][number], 'offerId' | 'quantity'>

function matchesBacking(recorded: Allocation[], expected: Allocation[], count: number) {
  if (recorded.length !== expected.length) return false
  const amounts = new Map(expected.map(row => [row.offerId, row.quantity]))
  for (const row of recorded) {
    if (row.quantity < 1 || row.quantity > count || amounts.get(row.offerId) !== row.quantity) return false
    amounts.delete(row.offerId)
    count -= row.quantity
  }
  return !amounts.size
}

function matchesMovement(row: Movement, body: TransferCommand) {
  return row.id === row.destinationPlacementId && row.destinationPlacementId !== body.sourcePlacementId &&
    row.purchaseId === body.purchaseId && row.sourcePlacementId === body.sourcePlacementId &&
    row.sourceLocationId === body.sourceLocationId && row.destinationLocationId === body.destinationLocationId &&
    sameLabel(row.sourceLocationCode, body.confirmedSourceLocationCode) &&
    sameLabel(row.destinationLocationCode, body.confirmedDestinationLocationCode) &&
    row.quantity === body.quantity && row.reason === body.reason
}

// A size rejection describes only this retry. The original may still be in flight.
export async function recoverTransfer(workspaceId: string, body: TransferCommand) {
  const source = await api.binTransfers(body.sourceLocationId, workspaceId)
  if (!source.complete) throw new ContractFailure()
  const matches = source.movements.filter(row => row.commandId === body.commandId)
  if (!matches.length) return
  const row = matches[0]
  if (matches.length !== 1 || !matchesMovement(row, body)) throw new ContractFailure()

  if (body.moveAllBacking) {
    // The request delegates allocation to the server. Use the immutable inbound
    // movement, since later withdrawals or moves can change the live position.
    const destination = await api.binTransfers(body.destinationLocationId, workspaceId)
    const inbound = destination.movements.filter(entry => entry.commandId === body.commandId)
    if (body.backing.length || !destination.complete || inbound.length !== 1 ||
        inbound[0].id !== row.id || inbound[0].correlationId !== row.correlationId ||
        inbound[0].deliveryId !== row.deliveryId || !matchesMovement(inbound[0], body) ||
        !matchesBacking(row.backing, inbound[0].backing, body.quantity)) throw new ContractFailure()
  } else if (!matchesBacking(row.backing, body.backing, body.quantity)) throw new ContractFailure()

  const receipt = await api.diagnostic(row.correlationId)
  if (receipt.kind !== 'transfer' || receipt.commandId !== body.commandId ||
      receipt.correlationId !== row.correlationId || receipt.entityId !== row.id ||
      receipt.revision !== body.expectedRevision + 1) throw new ContractFailure()
  return receipt
}
