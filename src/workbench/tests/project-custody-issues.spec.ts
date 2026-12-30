import { randomUUID } from 'node:crypto'
import { expect, type Page } from '@playwright/test'
import { countReceiptLink, lossCaseLink, lossReceiptLink, quarantineLink } from '../src/countLinks'
import { audit, fixture, purchases } from './bin-fixture'
import { test } from './trusted'

const projectsPath = '/api/v1/build-projects'
const posted = (page: Page, path: string) => page.waitForResponse(response => response.request().method() === 'POST' &&
  new URL(response.url()).pathname === '/api/v1/' + path)

test('damage and witnessed loss remove only the affected pieces from one checked-out project hold', async ({ page }) => {
  page.setDefaultTimeout(12_000)
  const f = await fixture(page)
  const headers = { ...f.headers, 'X-BV-Location-Contract': '2', 'X-BrickVault-Project-Custody': '1',
    'X-BrickVault-Project-Holds': '1', 'X-BrickVault-Project-Workflow': '1', 'X-BrickVault-Project-Putaway': '1' }
  const name = 'Fictional checked-out build ' + f.a.code
  const projectId = randomUUID()
  expect(await f.write('build-projects', 0, { id: projectId, name, priority: 5, notes: '', archived: false,
    workflow: { status: 'in-progress', permanentUse: 'personal' }, lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 10 }]
  })).toBe(projectId)
  const purchaseId = f.paid.purchaseId
  const holdId = await f.write('receiving/holds', 5, { purchaseId, positionId: f.position,
    locationId: f.a.id, confirmedLocationCode: f.a.code, quantity: 3, purpose: name,
    reason: 'Protect three pieces for the fictional build', project: { id: projectId, revision: 1 } })
  const commandId = randomUUID()
  const checkout = await page.request.post(projectsPath + '/custody', { headers, data: {
    commandId, purchaseId, expectedRevision: 6, projectId, projectRevision: 1, holdId,
    sourcePlacementId: f.position, sourceLocationId: f.a.id, confirmedSourceLocationCode: f.a.code,
    destinationLocationId: f.empty.id, confirmedDestinationLocationCode: f.empty.code, action: 'checkout', inspected: false, quantity: 3
  } })
  expect(checkout.status(), await checkout.text()).toBe(200)
  const { entityId: positionId, revision } = await checkout.json()
  expect(revision).toBe(9)
  const custody = await page.request.get(`${projectsPath}/${projectId}/custody/${commandId}`, { headers })
  expect(custody.status()).toBe(200)
  const { replacementHoldId } = await custody.json()
  expect(replacementHoldId).toEqual(expect.any(String))
  const projectRelease = { holdId: replacementHoldId, projectId, projectRevision: 1 }
  const position = { purchaseId, positionId, locationId: f.empty.id, confirmedLocationCode: f.empty.code }

  async function readRequirement() {
    const result = await page.request.get(projectsPath, { headers })
    expect(result.status()).toBe(200)
    const workspace = await result.json()
    expect(workspace.complete).toBe(true)
    const project = workspace.projects.find((row: { id: string }) => row.id === projectId)
    expect(project.revision).toBe(1)
    expect(project.lines).toHaveLength(1)
    return project.lines[0]
  }
  async function quarantineStock() {
    const result = await page.request.get(`/api/v1/inventory/positions/${positionId}/quarantine`, { headers })
    expect(result.status()).toBe(200)
    return result.json()
  }
  const ids = [purchaseId, f.unknown.purchaseId]
  const start = await purchases(page, ids)
  const original = start.find(row => row.id === purchaseId)!
  expect(await readRequirement()).toMatchObject({ availableQuantity: 5, missingQuantity: 2,
    holds: [{ holdId: replacementHoldId, positionId, remainingQuantity: 3, checkedOut: true, credited: true }] })

  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  await page.getByRole('button', { name: 'Open ' + name, exact: true }).click()
  const projectHolds = page.getByRole('region', { name: /^Project holds for / })
  await projectHolds.getByRole('button', { name: 'Quarantine pieces', exact: true }).click()
  const quarantineForm = page.getByRole('dialog', { name: 'Quarantine checked-out pieces', exact: true })
  const damageReason = 'One checked-out plate has a cracked edge'
  const confirm = quarantineForm.getByRole('button', { name: 'Confirm quarantine', exact: true })
  await quarantineForm.getByLabel('Pieces to quarantine', { exact: true }).fill('1')
  await quarantineForm.getByLabel('Reason', { exact: true }).fill(damageReason)
  await quarantineForm.getByLabel('Confirm bin label', { exact: true }).fill(f.a.code)
  await expect(confirm).toBeDisabled()
  await quarantineForm.getByLabel('Confirm bin label', { exact: true }).fill(f.empty.code)
  const damageSaved = posted(page, 'inventory/quarantines')
  await confirm.click()
  const damageResponse = await damageSaved
  expect(damageResponse.status(), await damageResponse.text()).toBe(200)
  const damageCommand = damageResponse.request().postDataJSON()
  expect(damageCommand).toMatchObject({ ...position, expectedRevision: 9, catalogId: f.catalogId, catalogRevision: 1,
    quantity: 1, reason: damageReason, projectRelease: { ...projectRelease, quantity: 1 } })
  const damage = await damageResponse.json()
  expect(damage).toMatchObject({ commandId: damageCommand.commandId, revision: 11, kind: 'quarantine' })
  const quarantineRow = { id: damage.entityId, commandId: damage.commandId, correlationId: damage.correlationId,
    quantity: 1, remainingQuantity: 1, releasedQuantity: 0 }
  expect(await quarantineStock()).toMatchObject({ complete: true, purchaseRevision: 11, hasOpenShortage: false,
    onHandQuantity: 3, quarantinedQuantity: 1, heldQuantity: 2, quarantines: [quarantineRow] })
  expect(await readRequirement()).toMatchObject({ availableQuantity: 5, missingQuantity: 3,
    holds: [{ holdId: replacementHoldId, positionId, remainingQuantity: 2, checkedOut: true, credited: true }] })
  const afterDamage = (await purchases(page, ids)).find(row => row.id === purchaseId)!
  expect(afterDamage.balances).toMatchObject({ physicalOnHand: 8, unavailable: 1, reserved: 2, backedQuantity: 3 })
  expect(afterDamage.deliveries[0]).toMatchObject({ itemCostMinor: original.deliveries[0].itemCostMinor })
  expect(afterDamage.offers).toEqual(original.offers)

  const witness = await f.write('receiving/counts', damage.revision, { ...position, countedQuantity: 1,
    reason: 'Witnessed one quarantined plate and two missing checked-out plates' })
  await page.goto('/#projects/' + projectId)
  await page.reload()
  await page.getByRole('button', { name: 'Pick by bin' }).click()
  const checklist = page.getByRole('region', { name: 'Project pick list' })
  await expect(checklist).toContainText('2 to review')
  await expect(checklist.getByRole('button', { name: 'Return pieces' })).toHaveCount(0)
  await checklist.getByRole('button', { name: 'Review hold' }).click()
  const shortage = page.getByRole('link', { name: 'Review shortage', exact: true })
  await expect(shortage).toHaveAttribute('href', lossCaseLink(f.empty.id, positionId, witness))
  await shortage.click()
  const lossForm = page.getByRole('dialog', { name: 'Post stock loss', exact: true })
  await expect(lossForm.getByRole('link', { name: 'Latest witnessed count', exact: true })).toHaveAttribute('href', countReceiptLink(f.empty.id, witness))
  await lossForm.getByRole('radio', { name: 'None of the missing pieces were in quarantine', exact: true }).check()
  const release = lossForm.getByRole('checkbox', { name: 'Release missing pieces from this checkout', exact: true })
  const post = lossForm.getByRole('button', { name: 'Post stock loss and selected reductions', exact: true })
  await expect(release).not.toBeChecked()
  await expect(post).toBeDisabled()
  await release.check()
  const lossReason = 'Verified the two missing pieces were outside quarantine'
  await lossForm.getByLabel('Confirm physical bin code', { exact: true }).fill(f.empty.code)
  await lossForm.getByLabel('Reason for posting', { exact: true }).fill(lossReason)
  const lossSaved = posted(page, 'receiving/stock-losses')
  await post.click()
  const lossResponse = await lossSaved
  expect(lossResponse.status(), await lossResponse.text()).toBe(200)
  const lossCommand = lossResponse.request().postDataJSON()
  expect(lossCommand).toMatchObject({ ...position, expectedRevision: 12, caseId: witness, expectedObservationId: witness,
    reason: lossReason, offerReductions: [], quarantineAttributions: [], projectRelease: { ...projectRelease, quantity: 2 } })
  const loss = await lossResponse.json()
  expect(loss).toMatchObject({ commandId: lossCommand.commandId, revision: 14, kind: 'stock-loss' })
  await expect(page).toHaveURL(new RegExp(lossReceiptLink(f.empty.id, positionId, loss.entityId) + '$'))
  const proof = page.getByRole('dialog', { name: 'Posted stock loss', exact: true })
  await expect(proof).toContainText('2 units of stock loss posted')
  await expect(proof.getByRole('link', { name: 'Witnessed count used for this posting', exact: true }))
    .toHaveAttribute('href', countReceiptLink(f.empty.id, witness))
  await expect(proof).toContainText('none of the missing pieces were in quarantine')

  expect(await quarantineStock()).toMatchObject({ complete: true, purchaseRevision: 14, hasOpenShortage: false,
    onHandQuantity: 1, quarantinedQuantity: 1, heldQuantity: 0, quarantines: [quarantineRow] })
  expect(await readRequirement()).toMatchObject({ availableQuantity: 5, missingQuantity: 5, holds: [] })
  const end = await purchases(page, ids)
  const paid = end.find(row => row.id === purchaseId)!
  expect(paid.balances).toMatchObject({ physicalOnHand: 6, unavailable: 1, reserved: 0, backedQuantity: 3 })
  expect(paid.offers).toEqual(original.offers)
  expect(end.find(row => row.id === f.unknown.purchaseId)).toEqual(start.find(row => row.id === f.unknown.purchaseId))
  const [lot] = paid.deliveries
  expect(lot).toMatchObject({ id: f.paid.deliveryId, quantity: 8, lostQuantity: 2, itemCostMinor: original.deliveries[0].itemCostMinor })
  expect(Number(lot.allocatedLostItemCostMinor) + Number(lot.remainingItemCostMinor)).toBe(Number(lot.itemCostMinor))

  await page.setViewportSize({ width: 320, height: 800 })
  await page.goto('/#projects/' + projectId)
  const history = page.getByRole('region', { name: 'Project movements', exact: true })
  await history.getByRole('button', { name: 'Project movements' }).click()
  const moves = history.getByRole('listitem')
  await expect(moves).toHaveCount(3)
  await expect(moves.nth(0)).toContainText('Witnessed loss · 2')
  await expect(moves.nth(0)).toContainText(lossReason)
  await expect(moves.nth(0).getByText('View receipt')).toHaveAttribute('href', lossReceiptLink(f.empty.id, positionId, loss.entityId))
  await expect(moves.nth(1)).toContainText('Quarantined · 1')
  await expect(moves.nth(1).getByText('View receipt')).toHaveAttribute('href', quarantineLink(f.empty.id, positionId, damage.entityId))
  await expect(moves.nth(2)).toContainText('Checked out · 3')
  for (const movement of await moves.all()) await expect(movement).toContainText(commandId)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
  await audit(page)
  await moves.nth(0).getByText('View receipt').click()
  await expect(proof).toContainText('2 units of stock loss posted')
  expect(await purchases(page, ids)).toEqual(end)
})
