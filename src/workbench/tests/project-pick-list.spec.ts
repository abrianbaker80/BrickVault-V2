import { randomUUID } from 'node:crypto'
import { expect } from '@playwright/test'
import { audit, fixture, purchases } from './bin-fixture'
import { test } from './trusted'

test('pick by bin follows natural labels and preserves the selected receipts through checkout and return', async ({ page }) => {
  page.setDefaultTimeout(12_000)
  const f = await fixture(page)
  const headers = { ...f.headers, 'X-BV-Location-Contract': '2', 'X-BrickVault-Project-Custody': '1',
    'X-BrickVault-Project-Holds': '1', 'X-BrickVault-Project-Workflow': '1', 'X-BrickVault-Project-Putaway': '1' }
  async function createBin(number: number) {
    const code = 'PICK-' + f.a.code + '-' + number
    const name = 'Fictional shelf ' + number
    return { id: await f.write('locations', 0, { code, name }), code, name }
  }
  const later = await createBin(10)
  const earlier = await createBin(2)
  const unknownPosition = await f.write('receiving/putaway', 3, { purchaseId: f.unknown.purchaseId, deliveryId: f.unknown.deliveryId,
    catalogId: f.catalogId, locationId: later.id, confirmedLocationCode: later.code, quantity: 1 })
  const seedMove = await page.request.post('/api/v1/receiving/transfers', { headers, data: {
    commandId: randomUUID(), purchaseId: f.paid.purchaseId, expectedRevision: 5, sourcePlacementId: f.position,
    sourceLocationId: f.a.id, confirmedSourceLocationCode: f.a.code, destinationLocationId: earlier.id,
    confirmedDestinationLocationCode: earlier.code, quantity: 2, backing: [], reason: 'Stage two fictional pieces on the earlier shelf'
  } })
  expect(seedMove.status(), await seedMove.text()).toBe(200)
  const { entityId: paidPosition } = await seedMove.json()

  const project = { id: randomUUID(), name: 'Fictional pick list ' + f.a.code, priority: 5, notes: '', archived: false,
    workflow: { status: 'in-progress', permanentUse: 'personal' },
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 5 }] }
  const competitor = { ...project, id: randomUUID(), name: 'Fictional competing plan ' + f.a.code,
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 10 }] }
  expect(await f.write('build-projects', 0, project)).toBe(project.id)
  expect(await f.write('build-projects', 0, competitor)).toBe(competitor.id)
  const paid = { ...f.paid, bin: earlier, positionId: paidPosition, quantity: 2 }
  const unknown = { ...f.unknown, bin: later, positionId: unknownPosition, quantity: 1 }
  async function reserve(receipt: typeof paid, expectedRevision: number) {
    return f.write('receiving/holds', expectedRevision, { purchaseId: receipt.purchaseId, positionId: receipt.positionId,
      locationId: receipt.bin.id, confirmedLocationCode: receipt.bin.code, quantity: receipt.quantity, purpose: project.name,
      reason: 'Reserve the exact fictional receipt pieces', project: { id: project.id, revision: 1 } })
  }
  const unknownHold = await reserve(unknown, 4)
  const paidHold = await reserve(paid, 6)
  const ids = [f.paid.purchaseId, f.unknown.purchaseId]
  const initialStock = await purchases(page, ids)

  async function readPlans() {
    const response = await page.request.get('/api/v1/build-projects', { headers })
    expect(response.status()).toBe(200)
    const result = await response.json()
    expect(result.complete).toBe(true)
    return result.projects as { id: string; lines: unknown[] }[]
  }
  const competitorBefore = (await readPlans()).find(row => row.id === competitor.id)
  expect(competitorBefore).toMatchObject({ lines: [{ availableQuantity: 6, missingQuantity: 4, holds: [] }] })
  async function binStock(bin: typeof f.a) {
    const response = await page.request.get(`/api/v1/receiving/bins/${bin.id}?quarantine=true&opening=true`, { headers })
    expect(response.status()).toBe(200)
    const result = await response.json()
    expect(result).toMatchObject({ complete: true, location: { id: bin.id } })
    return result
  }

  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  await page.getByRole('button', { name: 'Open ' + project.name, exact: true }).click()
  const details = page.getByRole('region', { name: 'Project details', exact: true })
  await page.setViewportSize({ width: 320, height: 760 })
  await details.getByRole('button', { name: 'Pick by bin', exact: true }).press('Enter')
  const list = page.getByRole('region', { name: 'Project pick list', exact: true })
  const group = (bin: typeof f.a) => list.getByRole('region', { name: bin.code, exact: true })
  const row = (bin: typeof f.a, receipt: typeof paid) => group(bin).getByRole('listitem').filter({ hasText: receipt.purchase })
  async function summary(checkedOut: number, toPick: number, toReserve: number) {
    for (const text of [`${checkedOut} of 5 checked out`, `${toPick} to pick`, `${toReserve} to reserve`, '0 to review']) {
      await expect(list.getByText(text, { exact: true })).toBeVisible()
    }
  }
  await summary(0, 3, 2)
  await expect(list.getByRole('heading', { level: 4, name: /^PICK-/ })).toHaveText([earlier.code, later.code])
  await expect(row(earlier, paid)).toContainText(paid.delivery)
  await expect(row(later, unknown)).toContainText(unknown.delivery)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
  await audit(page)

  async function move(action: 'checkout' | 'return', receipt: typeof paid, source: typeof f.a, destination: typeof f.a,
    sourcePlacementId: string, expectedRevision: number, holdId?: string) {
    const returning = action === 'return'
    await row(source, receipt).getByRole('button', { name: returning ? 'Return pieces' : 'Check out', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: returning ? 'Return pieces' : 'Check out pieces', exact: true })
    await expect(dialog).toContainText(receipt.purchase + ' · ' + receipt.delivery)
    await dialog.getByLabel('Destination bin', { exact: true }).selectOption(destination.id)
    await dialog.getByLabel('Confirm source label', { exact: true }).fill(source.code)
    await dialog.getByLabel('Confirm destination label', { exact: true }).fill(destination.code)
    const count = dialog.getByLabel('Pieces to move', { exact: true })
    await expect(count).toHaveAttribute('max', String(receipt.quantity))
    await count.fill(String(receipt.quantity))
    if (returning) await dialog.getByRole('checkbox', { name: 'I checked the item, color and condition', exact: true }).check()
    const posted = page.waitForResponse(response => response.request().method() === 'POST' &&
      new URL(response.url()).pathname === '/api/v1/build-projects/custody')
    await dialog.getByRole('button', { name: returning ? 'Confirm return' : 'Confirm checkout', exact: true }).click()
    const response = await posted
    expect(response.status(), await response.text()).toBe(200)
    expect(response.request().postDataJSON()).toMatchObject({ action, inspected: returning, expectedRevision,
      purchaseId: receipt.purchaseId, projectId: project.id, projectRevision: 1, sourcePlacementId,
      sourceLocationId: source.id, confirmedSourceLocationCode: source.code, destinationLocationId: destination.id,
      confirmedDestinationLocationCode: destination.code, quantity: receipt.quantity, ...(holdId ? { holdId } : {}) })
    const saved = await response.json()
    expect(saved).toMatchObject({ kind: 'project-' + action, revision: expectedRevision + (returning ? 2 : 3) })
    await expect(dialog).toHaveCount(0)
    return saved
  }

  const paidCheckout = await move('checkout', paid, earlier, f.empty, paid.positionId, 7, paidHold)
  await summary(2, 1, 2)
  await expect(row(f.empty, paid).getByRole('button', { name: 'Return pieces', exact: true })).toBeVisible()
  expect((await readPlans()).find(record => record.id === competitor.id)).toEqual(competitorBefore)
  const picking = list.getByRole('checkbox', { name: 'Show only pieces to pick' })
  await picking.check()
  await expect(group(f.empty)).toHaveCount(0)
  await expect(row(later, unknown)).toBeVisible()
  const unknownCheckout = await move('checkout', unknown, later, f.empty, unknown.positionId, 5, unknownHold)
  await summary(3, 0, 2)
  await expect(list).toContainText('No reserved pieces are ready to pick.')
  await picking.uncheck()
  await expect(row(f.empty, unknown).getByRole('button', { name: 'Return pieces', exact: true })).toBeVisible()
  await expect(list.getByRole('button', { name: 'Check out', exact: true })).toHaveCount(0)
  expect((await readPlans()).find(record => record.id === competitor.id)).toEqual(competitorBefore)
  expect(await binStock(earlier)).toMatchObject({ physicalOnHand: 0 })
  expect(await binStock(later)).toMatchObject({ physicalOnHand: 0 })
  const checkedOut = await binStock(f.empty)
  expect(checkedOut).toMatchObject({ physicalOnHand: 3, freeToBackQuantity: 0 })
  expect(checkedOut.layers).toHaveLength(2)
  expect(checkedOut.layers).toEqual(expect.arrayContaining([
    expect.objectContaining({ placementId: paidCheckout.entityId, purchaseId: paid.purchaseId, deliveryId: paid.deliveryId, quantity: 2 }),
    expect.objectContaining({ placementId: unknownCheckout.entityId, purchaseId: unknown.purchaseId, deliveryId: unknown.deliveryId, quantity: 1 })
  ]))

  const paidReturn = await move('return', paid, f.empty, earlier, paidCheckout.entityId, paidCheckout.revision)
  await summary(1, 0, 4)
  const unknownReturn = await move('return', unknown, f.empty, later, unknownCheckout.entityId, unknownCheckout.revision)
  await summary(0, 0, 5)
  await expect(list.getByRole('button', { name: 'Return pieces', exact: true })).toHaveCount(0)
  expect(await binStock(f.empty)).toMatchObject({ physicalOnHand: 0, layers: [] })
  expect(await binStock(earlier)).toMatchObject({ physicalOnHand: 2, layers: [{ placementId: paidReturn.entityId, deliveryId: paid.deliveryId, quantity: 2 }] })
  expect(await binStock(later)).toMatchObject({ physicalOnHand: 1, layers: [{ placementId: unknownReturn.entityId, deliveryId: unknown.deliveryId, quantity: 1 }] })
  const finalPlans = await readPlans()
  expect(finalPlans.find(record => record.id === project.id)).toMatchObject({ lines: [{ holds: [], availableQuantity: 9 }] })
  expect(finalPlans.find(record => record.id === competitor.id)).toMatchObject({ lines: [{ holds: [], availableQuantity: 9, missingQuantity: 1 }] })
  const finalStock = await purchases(page, ids)
  for (const original of initialStock) {
    const final = finalStock.find(record => record.id === original.id)!
    expect(final).toMatchObject({ balances: { physicalOnHand: original.balances.physicalOnHand, reserved: 0 }, offers: original.offers })
    expect(final.deliveries[0]).toMatchObject({ id: original.deliveries[0].id, itemCostMinor: original.deliveries[0].itemCostMinor })
  }
})
