import { randomUUID } from 'node:crypto'
import { expect, type Page } from '@playwright/test'
import { fixture, purchases } from './bin-fixture'
import { test } from './trusted'

async function prepare(page: Page) {
  const f = await fixture(page)
  const headers = { ...f.headers, 'X-BV-Location-Contract': '2', 'X-BrickVault-Project-Custody': '1',
    'X-BrickVault-Project-Holds': '1', 'X-BrickVault-Project-Workflow': '1', 'X-BrickVault-Project-Putaway': '1' }
  const projectId = randomUUID()
  const name = 'Fictional checked-out project ' + f.a.code
  const purchaseId = f.paid.purchaseId
  expect(await f.write('build-projects', 0, { id: projectId, name, priority: 5, notes: '', archived: false,
    workflow: { status: 'in-progress', permanentUse: 'personal' }, lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 3 }]
  })).toBe(projectId)
  const holdId = await f.write('receiving/holds', 5, { purchaseId, positionId: f.position, locationId: f.a.id,
    confirmedLocationCode: f.a.code, quantity: 3, purpose: name, reason: 'Protect the exact build pieces',
    project: { id: projectId, revision: 1 } })

  async function post(path: string, data: object, commandId: string = randomUUID()) {
    return page.request.post('/api/v1/' + path, { headers, data: { commandId, purchaseId, ...data } })
  }
  async function saved(path: string, data: object, commandId?: string) {
    const response = await post(path, data, commandId)
    expect(response.status(), await response.text()).toBe(200)
    return response.json()
  }
  const commandId = randomUUID()
  const root = { projectId, projectRevision: 1 }
  const checkout = await saved('build-projects/custody', { ...root, holdId, expectedRevision: 6, sourcePlacementId: f.position,
    sourceLocationId: f.a.id, confirmedSourceLocationCode: f.a.code, destinationLocationId: f.empty.id,
    confirmedDestinationLocationCode: f.empty.code, quantity: 3, action: 'checkout', inspected: false }, commandId)
  expect(checkout).toMatchObject({ kind: 'project-checkout', revision: 9 })
  const receipt = await page.request.get(`/api/v1/build-projects/${projectId}/custody/${commandId}`, { headers })
  expect(receipt.status()).toBe(200)
  const { replacementHoldId } = await receipt.json()
  expect(replacementHoldId).toEqual(expect.any(String))
  const positionId = checkout.entityId as string
  const identity = { positionId, locationId: f.empty.id, confirmedLocationCode: f.empty.code, catalogId: f.catalogId, catalogRevision: 1 }
  const damaged = await saved('inventory/quarantines', { ...identity, expectedRevision: 9, quantity: 1,
    reason: 'One checked-out piece needs inspection', projectRelease: { ...root, holdId: replacementHoldId, quantity: 1 } })
  expect(damaged).toMatchObject({ kind: 'quarantine', revision: 11 })
  const released = await saved('inventory/quarantine-releases', { ...identity, expectedRevision: 11, quantity: 1,
    quarantineId: damaged.entityId, inspectionResult: 'passed', reason: 'The piece passed inspection' })
  expect(released).toMatchObject({ kind: 'quarantine-release', revision: 12 })

  async function backableLayer(binId: string, placementId: string) {
    const response = await page.request.get(`/api/v1/receiving/bins/${binId}?quarantine=true&opening=true`, { headers })
    expect(response.status()).toBe(200)
    const result = await response.json()
    expect(result).toMatchObject({ complete: true, location: { id: binId } })
    return result.layers.find((layer: { placementId: string }) => layer.placementId === placementId)
  }
  async function positionHolds() {
    const path = `/api/v1/receiving/bins/${f.empty.id}/positions/${positionId}/holds?buyerDemand=true&quarantine=true&projectHolds=true`
    const response = await page.request.get(path, { headers })
    expect(response.status()).toBe(200)
    return response.json()
  }
  async function returnRemaining(expectedRevision: number) {
    const returned = await saved('build-projects/custody', { ...root, holdId: replacementHoldId, expectedRevision,
      sourcePlacementId: positionId, sourceLocationId: f.empty.id, confirmedSourceLocationCode: f.empty.code,
      destinationLocationId: f.a.id, confirmedDestinationLocationCode: f.a.code, quantity: 2, action: 'return', inspected: true })
    expect(returned).toMatchObject({ kind: 'project-return', revision: expectedRevision + 2 })
    return returned
  }
  return { f, purchaseId, positionId, post, saved, backableLayer, positionHolds, returnRemaining }
}

test('a released piece can back a draft offer at its exact position only after the final checkout return', async ({ page }) => {
  const { f, purchaseId, positionId, post, saved, backableLayer, positionHolds, returnRemaining } = await prepare(page)
  const [before] = await purchases(page, [purchaseId])
  expect(before).toMatchObject({ revision: 12, balances: { physicalOnHand: 8, reserved: 2, unavailable: 0, backedQuantity: 3 } })
  expect(before.deliveries[0].placements.find(row => row.id === positionId)).toMatchObject({ quantity: 3, backedQuantity: 0, freeToBackQuantity: 0 })
  expect(await backableLayer(f.empty.id, positionId)).toMatchObject({ quantity: 3, backedQuantity: 0, unbackedQuantity: 3, freeToBackQuantity: 0 })
  expect(await positionHolds()).toMatchObject({ purchaseRevision: 12, ledgerQuantity: 3, reservedQuantity: 2, quarantinedQuantity: 0 })

  const backing = [{ placementId: positionId, quantity: 1 }]
  const offer = { catalogId: f.catalogId, unitPriceMinor: 175, backing }
  const denied = await post('receiving/offers', { ...offer, expectedRevision: 12 })
  expect(denied.status(), await denied.text()).toBe(409)
  expect(await purchases(page, [purchaseId])).toEqual([before])

  const returned = await returnRemaining(12)
  const [afterReturn] = await purchases(page, [purchaseId])
  expect(afterReturn).toMatchObject({ revision: 14, balances: { physicalOnHand: 8, reserved: 0, unavailable: 0, backedQuantity: 3 } })
  expect(afterReturn.deliveries[0].placements.find(row => row.id === positionId)).toMatchObject({ quantity: 1, backedQuantity: 0, freeToBackQuantity: 1 })
  expect(await backableLayer(f.empty.id, positionId)).toMatchObject({ quantity: 1, unbackedQuantity: 1, freeToBackQuantity: 1 })

  const added = await saved('receiving/offers', { ...offer, expectedRevision: returned.revision })
  expect(added).toMatchObject({ kind: 'offer', revision: 15 })
  const [backed] = await purchases(page, [purchaseId])
  expect(backed.offers.find(row => row.id === added.entityId)).toMatchObject({ backing, backedQuantity: 1, publishedQuantity: 0 })
  expect(await backableLayer(f.empty.id, positionId)).toMatchObject({ quantity: 1, backedQuantity: 1, freeToBackQuantity: 0 })
})

test('the free inspected piece remains movable while the other two pieces stay checked out', async ({ page }) => {
  const { f, purchaseId, positionId, saved, backableLayer, positionHolds, returnRemaining } = await prepare(page)
  expect(await backableLayer(f.empty.id, positionId)).toMatchObject({ quantity: 3, backedQuantity: 0, freeToBackQuantity: 0 })
  const moved = await saved('receiving/transfers', { expectedRevision: 12, sourcePlacementId: positionId,
    sourceLocationId: f.empty.id, confirmedSourceLocationCode: f.empty.code, destinationLocationId: f.b.id,
    confirmedDestinationLocationCode: f.b.code, quantity: 1, backing: [], reason: 'Move the inspected free piece to stock' })
  expect(moved).toMatchObject({ kind: 'transfer', revision: 13 })
  expect(await positionHolds()).toMatchObject({ purchaseRevision: 13, ledgerQuantity: 2, reservedQuantity: 2, quarantinedQuantity: 0 })
  expect(await backableLayer(f.b.id, moved.entityId)).toMatchObject({ quantity: 1, backedQuantity: 0, freeToBackQuantity: 1 })
  await returnRemaining(13)
  const [cleaned] = await purchases(page, [purchaseId])
  expect(cleaned.balances).toMatchObject({ physicalOnHand: 8, reserved: 0, unavailable: 0, backedQuantity: 3 })
})
