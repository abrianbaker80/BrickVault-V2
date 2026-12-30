import { randomUUID } from 'node:crypto'
import { expect, type Response } from '@playwright/test'
import { audit, duringBackgroundRead, fixture, purchases } from './bin-fixture'
import { test } from './trusted'

test('material costs distinguish known and unknown receipt basis and clear stale totals after a hold changes', async ({ page }) => {
  page.setDefaultTimeout(12_000)
  const f = await fixture(page)
  const paidReference = 'COST-' + f.a.code
  const paidDeliveryReference = 'Documented material costs'
  const paidId = await f.write('receiving/purchases', 0, {
    reference: paidReference, source: 'Fictional material supplier', currency: 'USD', orderedQuantity: 4, pendingChargeMinor: null
  })
  const deliveryId = await f.write('receiving/deliveries', 1, {
    purchaseId: paidId, reference: paidDeliveryReference, catalogId: f.catalogId, quantity: 4, itemCostMinor: 1200
  })
  const paidPosition = await f.write('receiving/putaway', 2, {
    purchaseId: paidId, deliveryId, catalogId: f.catalogId, locationId: f.empty.id, confirmedLocationCode: f.empty.code, quantity: 4
  })
  const [unknown] = await purchases(page, [f.unknown.purchaseId])
  expect(unknown.deliveries).toHaveLength(1)
  const [unknownLot] = unknown.deliveries
  expect(unknownLot.itemCostMinor).toBeNull()
  expect(unknownLot.placements).toHaveLength(1)
  const [unknownPosition] = unknownLot.placements

  const name = 'Fictional material plan ' + f.a.code
  const id = randomUUID()
  expect(await f.write('build-projects', 0, {
    id, name, priority: 5, notes: '', archived: false, workflow: { status: 'in-progress', permanentUse: 'personal' },
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 5 }]
  })).toBe(id)
  const hold = { project: { id, revision: 1 }, purpose: name, reason: 'Reserve this exact material for the fictional build' }
  const paidHold = await f.write('receiving/holds', 3, { ...hold, purchaseId: paidId, positionId: paidPosition,
    locationId: f.empty.id, confirmedLocationCode: f.empty.code, quantity: 2 })
  const unknownHold = await f.write('receiving/holds', unknown.revision, { ...hold, purchaseId: f.unknown.purchaseId,
    positionId: unknownPosition.id, locationId: f.a.id, confirmedLocationCode: f.a.code, quantity: 1 })

  const purchaseIds = [paidId, f.unknown.purchaseId]
  const before = await purchases(page, purchaseIds)
  async function positionHolds(binId: string, positionId: string) {
    const path = `/api/v1/receiving/bins/${binId}/positions/${positionId}/holds?buyerDemand=true&quarantine=true&projectHolds=true`
    const response = await page.request.get(path, { headers: f.headers })
    expect(response.status()).toBe(200)
    const { holds } = await response.json()
    return holds
  }
  const paidHoldsBefore = await positionHolds(f.empty.id, paidPosition)
  const unknownHoldsBefore = await positionHolds(f.a.id, unknownPosition.id)
  expect(paidHoldsBefore).toMatchObject([{ id: paidHold, remainingQuantity: 2, project: hold.project }])
  expect(unknownHoldsBefore).toMatchObject([{ id: unknownHold, remainingQuantity: 1, project: hold.project }])

  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  await page.getByRole('button', { name: 'Open ' + name, exact: true }).click()
  const details = page.getByRole('region', { name: 'Project details', exact: true })
  await expect(details).toContainText('3 held for this project')
  const materialCosts = page.getByRole('region', { name: 'Material costs', exact: true })
  const isCostRead = (response: Response) => {
    const url = new URL(response.url())
    return response.request().method() === 'GET' && url.pathname === `/api/v1/build-projects/${id}/material-costs` &&
      url.searchParams.get('revision') === '1'
  }
  const opened = page.waitForResponse(isCostRead)
  await details.getByRole('button', { name: 'Review material costs', exact: true }).click()
  expect((await opened).status()).toBe(200)
  await expect(materialCosts).toContainText('Personal use')
  await expect(materialCosts).toContainText('Known item cost')
  await expect(materialCosts).toContainText('Unknown item cost')
  await expect(materialCosts).toContainText(paidReference)
  await expect(materialCosts).toContainText(paidDeliveryReference)
  await expect(materialCosts).toContainText(f.unknown.purchase)
  await expect(materialCosts).toContainText(f.unknown.delivery)
  const paidAmount = /(?:USD\s*6\.00|6\.00\s*USD)/
  await expect(materialCosts).toContainText(paidAmount)
  await expect(materialCosts).not.toContainText(/(?:EUR\s*0\.00|0\.00\s*EUR)/)
  expect(await purchases(page, purchaseIds)).toEqual(before)
  expect(await positionHolds(f.empty.id, paidPosition)).toEqual(paidHoldsBefore)
  expect(await positionHolds(f.a.id, unknownPosition.id)).toEqual(unknownHoldsBefore)

  // A separate request partially releases this held layer without changing the project revision.
  await f.write('receiving/holds/release', 4, {
    purchaseId: paidId, holdId: paidHold, quantity: 1, reason: 'Return one documented piece to free inventory'
  })
  const afterRelease = await purchases(page, purchaseIds)
  expect(afterRelease.find(purchase => purchase.id === paidId)).toMatchObject({ revision: 5,
    balances: { physicalOnHand: 4, unavailable: 0, reserved: 1, free: 3 } })
  const paidHoldsAfter = await positionHolds(f.empty.id, paidPosition)
  expect(paidHoldsAfter).toMatchObject([{ id: paidHold, remainingQuantity: 1, project: hold.project }])

  const refreshed = page.waitForResponse(isCostRead)
  await materialCosts.getByRole('button', { name: 'Refresh costs', exact: true }).click()
  expect((await refreshed).status()).toBe(200)
  await expect(materialCosts).toContainText('Refresh projects')
  await expect(materialCosts).not.toContainText(paidAmount)
  await expect(materialCosts).not.toContainText(/(?:USD\s*3\.00|3\.00\s*USD)/)
  expect(await purchases(page, purchaseIds)).toEqual(afterRelease)
  expect(await positionHolds(f.empty.id, paidPosition)).toEqual(paidHoldsAfter)
  expect(await positionHolds(f.a.id, unknownPosition.id)).toEqual(unknownHoldsBefore)
  await materialCosts.getByRole('button', { name: 'Refresh projects' }).click()
  await expect(details).toContainText('2 held for this project')
  await details.getByRole('button', { name: 'Review material costs' }).click()
  await expect(materialCosts).toContainText(/USD\s*3\.00/)
  await expect(materialCosts).toContainText('Unknown item cost')
})

test('a paused resale project keeps thousandths and refreshes known and unresolved invoice adjustments at phone width', async ({ page }, info) => {
  const f = await fixture(page)
  const purchaseId = await f.write('receiving/purchases', 0, {
    reference: 'SMALL-' + f.a.code, source: 'Fictional supplier', currency: 'USD', orderedQuantity: 3, pendingChargeMinor: null
  })
  const deliveryId = await f.write('receiving/deliveries', 1, { purchaseId, reference: 'Fictional exact receipt',
    catalogId: f.catalogId, quantity: 3, itemCostMinor: 0.3, amountScaleVersion: 2 })
  const positionId = await f.write('receiving/putaway', 2, { purchaseId, deliveryId, catalogId: f.catalogId,
    locationId: f.empty.id, confirmedLocationCode: f.empty.code, quantity: 3 })
  const id = randomUUID()
  const name = 'Fictional resale project ' + f.a.code
  await f.write('build-projects', 0, { id, name, priority: 5, notes: '', archived: false,
    workflow: { status: 'paused', permanentUse: 'resale' },
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 3 }] })
  await f.write('receiving/holds', 3, { project: { id, revision: 1 }, purpose: name, reason: 'Fictional resale build',
    purchaseId, positionId, locationId: f.empty.id, confirmedLocationCode: f.empty.code, quantity: 3 })
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  await page.getByRole('button', { name: 'Open ' + name, exact: true }).click()
  await page.getByRole('button', { name: 'Review material costs' }).click()
  const costs = page.getByRole('region', { name: 'Material costs' })
  await expect(costs).toContainText('Finished item for resale')
  await expect(costs).toContainText(/USD\s*0\.003 estimated cost/)
  await f.write('receiving/invoice-components', 4, { purchaseId, currency: 'USD',
    componentKind: 'freight', amountMinor: 10, source: 'Fictional freight' })
  await costs.getByRole('button', { name: 'Refresh costs' }).click()
  await expect(costs).toContainText(/USD\s*0\.103 estimated cost/)
  await page.setViewportSize({ width: 320, height: 750 })
  await expect(costs).toContainText(/Known adjustments · USD\s*0\.10/)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await costs.screenshot({ path: info.outputPath('material-preview.png') })
  await audit(page)
  await f.write('receiving/invoice-components', 5, { purchaseId, currency: 'USD',
    componentKind: 'fee', amountMinor: null, source: 'Amount pending' })
  await costs.getByRole('button', { name: 'Refresh costs' }).click()
  await expect(costs).toContainText('Incomplete cost')
  await expect(costs).toContainText('Some invoice charges are unresolved.')
  await expect(costs).not.toContainText('estimated cost')
  await expect(costs).toContainText(/Known item cost · USD\s*0\.003/)
  await f.revise()
  await costs.getByRole('button', { name: 'Refresh costs' }).click()
  await expect(costs).toContainText('Refresh projects')
  await expect(costs).not.toContainText(/USD\s*0\.003/)
  await costs.getByRole('button', { name: 'Refresh projects' }).click()
  await page.getByRole('button', { name: 'Review material costs' }).click()
  await expect(costs).toContainText('3 held pieces excluded pending review.')
  await expect(costs).not.toContainText('Known item cost')
  await expect(costs).not.toContainText('estimated cost')
})

test('one mixed receipt shows the exact item at each bin and retains focus across an unchanged background read', async ({ page }) => {
  const f = await fixture(page)
  const otherNumber = 'CLIP-' + f.b.code
  const other = await f.write('catalog', 0, { itemNumber: otherNumber, itemType: 'part', variant: null, name: 'Fictional clip',
    colorState: 'known', colorId: 5, condition: 'used', completeness: 'complete',
    source: 'Fictional supplier catalog', license: 'operator-owned', mapping: 'confirmed' })
  const purchaseId = await f.write('receiving/purchases', 0, {
    reference: 'MIX-' + f.a.code, source: 'Fictional supplier', currency: 'USD', orderedQuantity: 2, pendingChargeMinor: null
  })
  const deliveryId = await f.write('receiving/deliveries', 1, { purchaseId, reference: 'Mixed materials',
    catalogId: null, quantity: 2, itemCostMinor: null })
  const items = [{ catalogId: f.catalogId, bin: f.a }, { catalogId: other, bin: f.empty }]
  const id = randomUUID(), name = 'Fictional mixed build ' + f.a.code
  await f.write('build-projects', 0, { id, name, priority: 5, notes: '', archived: false,
    lines: items.map(({ catalogId }) => ({ catalogId, catalogRevision: 1, quantity: 1 })) })
  let revision = 2
  for (const { catalogId, bin } of items) {
    const placement = { purchaseId, locationId: bin.id, confirmedLocationCode: bin.code, quantity: 1 }
    const positionId = await f.write('receiving/putaway', revision++, {
      ...placement, deliveryId, catalogId, confirmedCatalogRevision: 1
    })
    await f.write('receiving/holds', revision++, { ...placement, project: { id, revision: 1 }, purpose: name,
      reason: 'Fictional material reservation', positionId })
  }
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  await page.getByRole('button', { name: 'Open ' + name, exact: true }).click()
  await page.getByRole('button', { name: 'Review material costs' }).click()
  const costs = page.getByRole('region', { name: 'Material costs' })
  await expect(costs.getByRole('listitem')).toHaveCount(1)
  const first = costs.locator('.material').filter({ hasText: f.a.code + ' × 1' })
  const second = costs.locator('.material').filter({ hasText: f.empty.code + ' × 1' })
  await expect(first).toContainText(f.item)
  await expect(first).toContainText('Color ID 7 · new')
  await expect(second).toContainText(otherNumber)
  await expect(second).toContainText('Color ID 5 · used')
  const refresh = costs.getByRole('button', { name: 'Refresh costs' })
  await refresh.focus()
  await duringBackgroundRead(page, url => url.pathname === '/api/v1/build-projects', async () => {
    await expect(refresh).toBeFocused()
    await expect(second).toBeVisible()
  })
  await expect(refresh).toBeEnabled()
  await expect(refresh).toBeFocused()
  await expect(first).toBeVisible()
  await f.revise()
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(costs.getByRole('listitem')).toHaveCount(0)
  await expect(costs.getByRole('button', { name: 'Review material costs' })).toBeVisible()
})
