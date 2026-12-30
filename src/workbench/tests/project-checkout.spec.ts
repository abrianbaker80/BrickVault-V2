import { randomUUID } from 'node:crypto'
import { expect, type Locator, type Page, type Request } from '@playwright/test'
import { fixture, purchases } from './bin-fixture'
import { test } from './trusted'

const projectsPath = '/api/v1/build-projects'
const custodyPath = projectsPath + '/custody'
const isCustodyWrite = (request: Request) => request.method() === 'POST' && new URL(request.url()).pathname === custodyPath
const pending = (page: Page) => page.getByRole('region', { name: 'Pending confirmations', exact: true })
const retry = (page: Page) => pending(page).getByRole('button', { name: 'Retry command', exact: true })

type Receipt = { commandId: string; entityId: string; kind: 'project-checkout' | 'project-return'; correlationId: string; revision: number }

async function loseReply(page: Page, confirm: Locator) {
  let receipt: Receipt | undefined
  await page.route(url => url.pathname === custodyPath, async route => {
    if (!isCustodyWrite(route.request())) return route.continue()
    const response = await route.fetch()
    try {
      expect(response.status(), await response.text()).toBe(200)
      receipt = await response.json()
    } finally { await response.dispose() }
    await route.abort('connectionreset')
  }, { times: 1 })
  const issued = page.waitForRequest(isCustodyWrite)
  await confirm.click()
  const request = await issued
  const command = request.postDataJSON()
  await expect(pending(page)).toContainText(command.commandId)
  expect(receipt).toMatchObject({ commandId: command.commandId, entityId: expect.any(String), correlationId: expect.any(String) })
  return { body: request.postData()!, command, receipt: receipt! }
}

async function reopenPending(page: Page, commandId: string) {
  await page.reload()
  await expect(pending(page)).toContainText(commandId)
  await expect(retry(page)).toBeEnabled()
}

async function retryWithLimit(page: Page, original: Awaited<ReturnType<typeof loseReply>>, receiptPath: string, mismatch: boolean) {
  if (mismatch) {
    await page.route(url => url.pathname === receiptPath, async route => {
      const response = await route.fetch()
      try {
        expect(response.status()).toBe(200)
        const row = await response.json()
        await route.fulfill({ response, json: { ...row, command: { ...row.command, quantity: row.command.quantity + 1 } } })
      } finally { await response.dispose() }
    }, { times: 1 })
  }
  await page.route(url => url.pathname === custodyPath, async route => {
    expect(route.request().postData()).toBe(original.body)
    await route.fulfill({ status: 413, json: { code: 'request_too_large', message: 'Retry exceeds the request limit', correlationId: randomUUID() } })
  }, { times: 1 })
  const posted = page.waitForResponse(response => isCustodyWrite(response.request()))
  const lookedUp = page.waitForResponse(response => response.request().method() === 'GET' && new URL(response.url()).pathname === receiptPath)
  await retry(page).click()
  expect((await posted).status()).toBe(413)
  const lookup = await lookedUp
  expect(lookup.status()).toBe(200)
  return lookup.json()
}

test('partial checkout and inspected return retain exact custody across lost replies and a mismatched receipt', async ({ page }) => {
  page.setDefaultTimeout(12_000)
  const f = await fixture(page)
  const headers = { ...f.headers, 'X-BrickVault-Project-Holds': '1', 'X-BrickVault-Project-Workflow': '1',
    'X-BrickVault-Project-Putaway': '1', 'X-BrickVault-Project-Custody': '1' }
  const project = { id: randomUUID(), name: 'Fictional checkout plan ' + f.a.code, priority: 5, notes: '', archived: false,
    workflow: { status: 'in-progress', permanentUse: 'personal' },
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 10 }] }
  const competitor = { ...project, id: randomUUID(), name: 'Fictional competing plan ' + f.a.code,
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 8 }] }
  expect(await f.write('build-projects', 0, project)).toBe(project.id)
  expect(await f.write('build-projects', 0, competitor)).toBe(competitor.id)
  const holdId = await f.write('receiving/holds', 5, { purchaseId: f.paid.purchaseId, positionId: f.position,
    locationId: f.a.id, confirmedLocationCode: f.a.code, quantity: 3, purpose: project.name,
    reason: 'Protect three exact receipt pieces for the fictional build', project: { id: project.id, revision: 1 } })

  const ids = [f.paid.purchaseId, f.unknown.purchaseId]
  const before = await purchases(page, ids)
  const original = before.find(row => row.id === f.paid.purchaseId)!
  expect(original).toMatchObject({ revision: 6, balances: { physicalOnHand: 8, reserved: 3 } })
  const view = page.getByRole('region', { name: 'Project details', exact: true })
  const projectHolds = view.getByRole('region', { name: /^Project holds for / })
  const openProject = page.getByRole('button', { name: 'Open ' + project.name, exact: true })
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  await openProject.click()
  await expect(view).toContainText('3 held for this project')
  await view.getByRole('checkbox', { name: 'Missing items only' }).check()
  await view.getByRole('button', { name: 'Pick by bin' }).click()
  const checklist = view.getByRole('region', { name: 'Project pick list', exact: true })
  await expect(checklist).toContainText('0 of 10 checked out')
  await expect(checklist).toContainText('3 to pick')
  await expect(checklist).toContainText('7 to reserve')
  await checklist.getByRole('button', { name: 'Review requirement' }).click()
  await expect(view.locator('h3[id^="requirement-"]')).toBeFocused()
  await expect(view.getByRole('checkbox', { name: 'Missing items only' })).not.toBeChecked()

  async function move(action: 'checkout' | 'return', source: typeof f.a, destination: typeof f.a, quantity: number) {
    await projectHolds.getByRole('button', { name: action === 'checkout' ? 'Check out' : 'Return pieces', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: action === 'checkout' ? 'Check out pieces' : 'Return pieces', exact: true })
    await dialog.getByLabel('Destination bin', { exact: true }).selectOption(destination.id)
    await dialog.getByLabel('Confirm source label', { exact: true }).fill(source.code)
    await dialog.getByLabel('Confirm destination label', { exact: true }).fill(destination.code)
    await dialog.getByLabel('Pieces to move', { exact: true }).fill(String(quantity))
    const inspected = dialog.getByRole('checkbox', { name: 'I checked the item, color and condition', exact: true })
    const confirm = dialog.getByRole('button', { name: action === 'checkout' ? 'Confirm checkout' : 'Confirm return', exact: true })
    if (action === 'return') {
      await expect(confirm).toBeDisabled()
      await inspected.check()
    } else await expect(inspected).toHaveCount(0)
    await expect(confirm).toBeEnabled()
    return confirm
  }

  const crowded = await move('checkout', f.a, f.b, 2)
  await f.write('locations/capacities', 1, { locationId: f.b.id, pieceLimit: 2, reason: 'Two places' })
  const rejected = page.waitForResponse(r => r.url().endsWith('/build-projects/custody'))
  await crowded.click()
  expect((await rejected).status()).toBe(409)
  const blocked = page.getByRole('dialog', { name: 'Check out pieces', exact: true })
  await expect(blocked).toContainText('has room for 0 more pieces')
  await blocked.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Pending confirmations' })).toHaveCount(0)

  const checkout = await loseReply(page, await move('checkout', f.a, f.empty, 2))
  expect(checkout.command).toMatchObject({ action: 'checkout', inspected: false, purchaseId: f.paid.purchaseId,
    projectId: project.id, projectRevision: 1, expectedRevision: 6, holdId,
    sourcePlacementId: f.position, sourceLocationId: f.a.id, confirmedSourceLocationCode: f.a.code,
    destinationLocationId: f.empty.id, confirmedDestinationLocationCode: f.empty.code, quantity: 2 })
  expect(checkout.receipt).toMatchObject({ kind: 'project-checkout', revision: 9 })
  await reopenPending(page, checkout.command.commandId)
  const replayed = page.waitForResponse(response => isCustodyWrite(response.request()))
  await retry(page).click()
  const reply = await replayed
  expect(reply.request().postData()).toBe(checkout.body)
  expect(reply.status()).toBe(200)
  expect(await reply.json()).toEqual(checkout.receipt)
  await expect(pending(page)).toHaveCount(0)

  const receiptPath = (commandId: string) => `${projectsPath}/${project.id}/custody/${commandId}`
  const checkoutRead = await page.request.get(receiptPath(checkout.command.commandId), { headers })
  expect(checkoutRead.status()).toBe(200)
  const custody = await checkoutRead.json()
  expect(custody).toMatchObject({ command: checkout.command, receipt: checkout.receipt,
    releaseId: expect.any(String), replacementHoldId: expect.any(String), occurredAt: expect.any(String) })

  async function assertCoverage(available: number, checkedOut: number, purchaseRevision: number) {
    const response = await page.request.get(projectsPath, { headers })
    expect(response.status()).toBe(200)
    const snapshot = await response.json()
    expect(snapshot.complete).toBe(true)
    const current = snapshot.projects.find((row: { id: string }) => row.id === project.id)
    expect(current).toMatchObject({ revision: 1, lines: [
      { availableQuantity: available, missingQuantity: 2, holds: expect.arrayContaining([
        expect.objectContaining({ holdId, positionId: f.position, locationId: f.a.id, remainingQuantity: 1, checkedOut: false, credited: true }),
        expect.objectContaining({ holdId: custody.replacementHoldId, positionId: checkout.receipt.entityId, locationId: f.empty.id,
          remainingQuantity: checkedOut, checkedOut: true, credited: true, purchaseRevision })
      ]) }
    ] })
    expect(current.lines[0].holds).toHaveLength(2)
    expect(snapshot.projects.find((row: { id: string }) => row.id === competitor.id)).toMatchObject({ lines: [
      { availableQuantity: available, missingQuantity: 8 - available, holds: [] }
    ] })
  }
  async function paidStock(reserved: number, revision: number) {
    const rows = await purchases(page, ids)
    expect(rows.find(row => row.id === f.unknown.purchaseId)).toEqual(before.find(row => row.id === f.unknown.purchaseId))
    const paid = rows.find(row => row.id === f.paid.purchaseId)!
    expect(paid).toMatchObject({ revision, balances: { physicalOnHand: 8, unavailable: 0, reserved, backedQuantity: 3 } })
    expect(paid.offers).toEqual(original.offers)
    const [lot] = paid.deliveries
    expect(lot).toMatchObject({ id: f.paid.deliveryId, quantity: 8, itemCostMinor: original.deliveries[0].itemCostMinor, intakeQuantity: 0 })
    expect(lot.placements.find(row => row.id === f.position)).toMatchObject({ quantity: 4, backedQuantity: 3, freeToBackQuantity: 0 })
    return lot.placements
  }
  await assertCoverage(5, 2, 9)
  const checkedOut = await paidStock(3, 9)
  expect(checkedOut).toHaveLength(3)
  expect(checkedOut.find(row => row.id === checkout.receipt.entityId)).toMatchObject({ locationId: f.empty.id,
    quantity: 2, backedQuantity: 0, freeToBackQuantity: 0 })

  await openProject.click()
  const returned = await loseReply(page, await move('return', f.empty, f.a, 1))
  expect(returned.command).toMatchObject({ action: 'return', inspected: true, purchaseId: f.paid.purchaseId,
    projectId: project.id, projectRevision: 1, expectedRevision: 9, holdId: custody.replacementHoldId,
    sourcePlacementId: checkout.receipt.entityId, sourceLocationId: f.empty.id, confirmedSourceLocationCode: f.empty.code,
    destinationLocationId: f.a.id, confirmedDestinationLocationCode: f.a.code, quantity: 1 })
  expect(returned.receipt).toMatchObject({ kind: 'project-return', revision: 11 })
  const returnPath = receiptPath(returned.command.commandId)
  await reopenPending(page, returned.command.commandId)
  const mismatched = await retryWithLimit(page, returned, returnPath, true)
  expect(mismatched.command.quantity).toBe(2)
  await expect(pending(page)).toContainText(returned.command.commandId)
  await expect(page.getByText('Correlation ID ' + returned.receipt.correlationId, { exact: true })).toHaveCount(0)

  await reopenPending(page, returned.command.commandId)
  const recovered = await retryWithLimit(page, returned, returnPath, false)
  expect(recovered).toMatchObject({ command: returned.command, receipt: returned.receipt,
    releaseId: expect.any(String), replacementHoldId: null, occurredAt: expect.any(String) })
  await expect(pending(page)).toHaveCount(0)
  await expect(page.getByText('Correlation ID ' + returned.receipt.correlationId, { exact: true })).toBeVisible()

  await assertCoverage(6, 1, 11)
  const returnedStock = await paidStock(2, 11)
  expect(returnedStock).toHaveLength(4)
  expect(returnedStock.find(row => row.id === checkout.receipt.entityId)).toMatchObject({ locationId: f.empty.id,
    quantity: 1, backedQuantity: 0, freeToBackQuantity: 0 })
  expect(returnedStock.find(row => row.id === returned.receipt.entityId)).toMatchObject({ locationId: f.a.id,
    quantity: 1, backedQuantity: 0, freeToBackQuantity: 1 })
  const movements = await page.request.get(`/api/v1/receiving/bins/${f.empty.id}/movements?quarantine=true&opening=true`, { headers })
  expect(movements.status()).toBe(200)
  const timeline = await movements.json()
  expect(timeline.complete).toBe(true)
  expect(timeline.movements).toHaveLength(2)
  expect(timeline.movements).toEqual(expect.arrayContaining([
    expect.objectContaining({ id: checkout.receipt.entityId, sourcePlacementId: f.position, sourceLocationId: f.a.id,
      destinationLocationId: f.empty.id, quantity: 2, deliveryId: f.paid.deliveryId }),
    expect.objectContaining({ id: returned.receipt.entityId, sourcePlacementId: checkout.receipt.entityId, sourceLocationId: f.empty.id,
      destinationLocationId: f.a.id, quantity: 1, deliveryId: f.paid.deliveryId })
  ]))

  const legacy = { ...f.headers, 'X-BrickVault-Project-Holds': '1', 'X-BrickVault-Project-Workflow': '1' }
  expect((await page.request.get(projectsPath, { headers: legacy })).status()).toBe(426)
  await openProject.click()
  const confirm = await move('return', f.empty, f.a, 1)
  const posted = page.waitForResponse(response => isCustodyWrite(response.request()))
  await confirm.click()
  const last = await posted
  expect(last.status()).toBe(200)
  expect(await last.json()).toMatchObject({ kind: 'project-return', revision: 13 })
  await expect(projectHolds.getByRole('button', { name: 'Return pieces' })).toHaveCount(0)
  await expect(view).toContainText('1 held for this project')
  await paidStock(1, 13)
  expect((await page.request.get(projectsPath, { headers: legacy })).status()).toBe(200)

  const history = page.getByRole('region', { name: 'Project movements', exact: true })
  await history.getByRole('button', { name: 'Project movements', exact: true }).click()
  const entries = history.getByRole('listitem')
  await expect(entries).toHaveCount(3)
  await expect(entries.nth(0)).toContainText('Inspected return · 1')
  await expect(entries.nth(1)).toContainText(returned.receipt.correlationId)
  await expect(entries.nth(2)).toContainText('Checked out · 2')
  for (const row of await entries.all()) {
    await expect(row).toContainText(checkout.receipt.commandId)
    await expect(row.locator('a').first()).toHaveAttribute('href', '#inventory/lot/' + f.paid.deliveryId)
  }
  await history.getByRole('button', { name: 'Refresh movements' }).click()
  await expect(entries).toHaveCount(3)
})
