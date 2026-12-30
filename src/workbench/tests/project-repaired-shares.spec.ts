import { randomUUID } from 'node:crypto'
import { expect } from '@playwright/test'
import { fixture, purchases } from './bin-fixture'
import { test } from './trusted'

test('a repaired figure allocates sale shares to the bag purchase and its tracked donor purchase', async ({ page }) => {
  const f = await fixture(page)
  const purchase = (reference: string, orderedQuantity: number) => f.write('receiving/purchases', 0, {
    reference, source: 'Fictional figure supplier', currency: 'USD', orderedQuantity, pendingChargeMinor: null
  })
  const bagPurchaseId = await purchase('BAG-' + f.a.code, 1)
  const donorPurchaseId = await purchase('DONOR-' + f.a.code, 3)
  const donorDeliveryId = await f.write('receiving/deliveries', 1, { purchaseId: donorPurchaseId,
    reference: 'Replacement pieces', catalogId: f.catalogId, quantity: 3, itemCostMinor: 1500, amountScaleVersion: 1 })
  const donorPositionId = await f.write('receiving/putaway', 2, { purchaseId: donorPurchaseId, deliveryId: donorDeliveryId,
    catalogId: f.catalogId, locationId: f.b.id, confirmedLocationCode: f.b.code, quantity: 3 })
  const figureId = await f.write('catalog', 0, { itemType: 'minifigure', itemNumber: 'REPAIR-' + f.a.code,
    variant: null, name: 'Fictional repaired figure', colorId: null, colorState: 'not-applicable', condition: 'used',
    completeness: 'complete', source: 'Fictional figure catalog', license: 'operator-owned', mapping: 'confirmed' })
  const headers = { ...f.headers, 'X-BV-Location-Contract': '2' }
  async function figureCommand(path: string, data: object) {
    const response = await page.request.post('/api/v1/receiving/intake/figures' + path, {
      headers, data: { commandId: randomUUID(), purchaseId: bagPurchaseId, catalogId: figureId, catalogRevision: 1, ...data }
    })
    expect(response.status(), await response.text()).toBe(200)
    return response.json()
  }
  const bag = await figureCommand('', { expectedRevision: 1, itemCostMinor: 1500, amountScaleVersion: 1,
    holdingLocation: 'Fictional repair tray', confirmed: true, inspection: [{ catalogId: f.catalogId, catalogRevision: 1,
      required: 1, present: 0, missing: 1, damaged: 0, wrong: 0, alternateId: null, alternateRevision: null }] })
  expect(bag).toMatchObject({ deliveryId: expect.any(String), outputDeliveryId: null, placementId: null })
  const repaired = await figureCommand('/complete', { expectedRevision: 2, deliveryId: bag.deliveryId, locationId: f.empty.id,
    confirmedLocationCode: f.empty.code, verified: true, replacements: [{ catalogId: f.catalogId, catalogRevision: 1,
      found: 0, untracked: 0, sources: [{ positionId: donorPositionId, purchaseId: donorPurchaseId, expectedRevision: 3,
        confirmedLocationCode: f.b.code, quantity: 1 }] }] })
  expect(repaired).toMatchObject({ deliveryId: bag.deliveryId, outputDeliveryId: expect.any(String), placementId: expect.any(String) })
  expect(repaired.outputDeliveryId).not.toBe(bag.deliveryId)
  expect(Number(repaired.itemCostMinor)).toBe(2000)

  const ids = [bagPurchaseId, donorPurchaseId]
  const stock = () => purchases(page, ids)
  const afterRepair = await stock()
  const bagPurchase = afterRepair.find(row => row.id === bagPurchaseId)!
  const donorPurchase = afterRepair.find(row => row.id === donorPurchaseId)!
  expect(bagPurchase).toMatchObject({ balances: { physicalOnHand: 1, unavailable: 0, reserved: 0, free: 1 } })
  expect(donorPurchase).toMatchObject({ balances: { physicalOnHand: 2, unavailable: 0, reserved: 0, free: 2 }, deliveries: [
    { id: donorDeliveryId, placements: [{ id: donorPositionId, quantity: 2 }] }
  ] })

  const name = 'Fictional resale project ' + f.a.code
  const projectId = randomUUID()
  expect(await f.write('build-projects', 0, { id: projectId, name, priority: 5, notes: '', archived: false,
    workflow: { status: 'in-progress', permanentUse: 'resale' }, lines: [{ catalogId: figureId, catalogRevision: 1, quantity: 1 }]
  })).toBe(projectId)
  const holdId = await f.write('receiving/holds', bagPurchase.revision, { purchaseId: bagPurchaseId, positionId: repaired.placementId,
    quantity: 1, locationId: f.empty.id, confirmedLocationCode: f.empty.code, purpose: name,
    reason: 'Protect the completed figure for the fictional build', project: { id: projectId, revision: 1 } })

  async function expectEstimate(donorMaterial: string, bagShare: number, donorShare: number, adjustment: string) {
    const path = `/api/v1/build-projects/${projectId}/material-costs?revision=1&saleMinor=10000&saleCurrency=USD`
    const response = await page.request.get(path, { headers })
    expect(response.status(), await response.text()).toBe(200)
    const preview = await response.json()
    expect(preview).toMatchObject({ projectId, revision: 1, receipts: [{ deliveryId: repaired.outputDeliveryId,
      itemCostMinor: '2000', adjustmentMinor: adjustment, quantity: 1,
      holds: [{ holdId, positionId: repaired.placementId, remainingQuantity: 1, credited: true }] }] })
    const shares: { purchaseId: string; materialMinor: string; shareMinor: number }[] = preview.resale.purchases
    expect(shares).toHaveLength(2)
    expect(shares).toEqual(expect.arrayContaining([
      expect.objectContaining({ purchaseId: bagPurchaseId, materialMinor: '1500', shareMinor: bagShare }),
      expect.objectContaining({ purchaseId: donorPurchaseId, materialMinor: donorMaterial, shareMinor: donorShare })
    ]))
    expect(shares.reduce((total, row) => total + row.shareMinor, 0)).toBe(10000)
  }

  const beforePreview = await stock()
  expect(beforePreview.find(row => row.id === bagPurchaseId)).toMatchObject({
    balances: { physicalOnHand: 1, reserved: 1, free: 0 }
  })
  await expectEstimate('500', 7500, 2500, '0')
  expect(await stock()).toEqual(beforePreview)

  // The one consumed donor slot carries one third of the later USD 15.00 freight component.
  await f.write('receiving/invoice-components', donorPurchase.revision, { purchaseId: donorPurchaseId,
    componentKind: 'freight', amountMinor: 1500, amountScaleVersion: 1, currency: 'USD', source: 'Fictional late freight' })
  const afterFreight = await stock()
  await expectEstimate('1000', 6000, 4000, '500')
  expect(await stock()).toEqual(afterFreight)
})
