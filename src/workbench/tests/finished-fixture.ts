import { randomUUID } from 'node:crypto'
import { expect, type Page } from '@playwright/test'
import { fixture } from './bin-fixture'

export async function createFinishedSet(page: Page) {
  const f = await fixture(page)
  const headers = { ...f.headers, 'X-BrickVault-Finished-Stock': '1', 'X-BrickVault-Set-Contents': '1',
    'X-BrickVault-Finished-Inspections': '1', 'X-BrickVault-Finished-Dispositions': '1' }
  const projectId = randomUUID(), positionId = randomUUID(), checkoutId = randomUUID(), name = 'Recovery hall ' + f.a.code
  const { purchaseId } = f.paid
  const catalogId = await f.write('catalog', 0, { itemType: 'set', itemNumber: 'RECOVERY-' + f.a.code, name,
    variant: null, colorState: 'not-applicable', colorId: null, condition: 'used', completeness: 'complete',
    source: 'Fictional repair workspace', license: 'operator-owned', mapping: 'confirmed' })
  const contents = { includesBox: true, includesInstructions: false }
  await f.write('build-projects', 0, { id: projectId, name, priority: 4, notes: '', archived: false,
    workflow: { status: 'in-progress', permanentUse: 'resale' },
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 2 }] })
  const holdId = await f.write('receiving/holds', 5, { purchaseId, positionId: f.position, locationId: f.a.id,
    confirmedLocationCode: f.a.code, quantity: 2, purpose: name, reason: 'Set materials', project: { id: projectId, revision: 1 } })
  const material = await f.write('build-projects/custody', 6, { commandId: checkoutId, projectId,
    projectRevision: 1, purchaseId, holdId, sourcePlacementId: f.position,
    sourceLocationId: f.a.id, confirmedSourceLocationCode: f.a.code, destinationLocationId: f.empty.id,
    confirmedDestinationLocationCode: f.empty.code, quantity: 2, action: 'checkout', inspected: false })
  const custody = await page.request.get('/api/v1/build-projects/' + projectId + '/custody/' + checkoutId, { headers })
  expect(custody.status(), await custody.text()).toBe(200)
  const { replacementHoldId, receipt } = await custody.json()
  const use = await page.request.post('/api/v1/build-projects/use', { headers, data: {
    commandId: positionId, projectId, projectRevision: 1, confirmed: true,
    inputs: [{ holdId: replacementHoldId, positionId: material, locationId: f.empty.id,
      confirmedLocationCode: f.empty.code, quantity: 2, purchaseId, expectedRevision: receipt.revision }],
    output: { catalogId, catalogRevision: 1, locationId: f.b.id, confirmedLocationCode: f.b.code, setContents: contents }
  } })
  expect(use.status(), await use.text()).toBe(200)
  const link = '/#inventory/finished/' + positionId
  return { f, headers, projectId, catalogId, positionId, contents, link, name }
}
