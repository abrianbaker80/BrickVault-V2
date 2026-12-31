import { randomUUID } from 'node:crypto'
import { expect, type Page } from '@playwright/test'
import { audit, fixture, purchases } from './bin-fixture'
import { test } from './trusted'

const projects = '/api/v1/build-projects'
const writing = (url: URL) => url.pathname === projects + '/use'
const recorded = (page: Page) => page.getByRole('region', { name: 'Recorded personal use', exact: true })

async function checkOut(page: Page) {
  const f = await fixture(page)
  const project = { id: randomUUID(), name: 'Station platform ' + f.a.code, priority: 5, notes: '', archived: false,
    workflow: { status: 'in-progress', permanentUse: 'personal' },
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 3 }] }
  await f.write('build-projects', 0, project)
  const other = await f.write('receiving/putaway', 3, { purchaseId: f.unknown.purchaseId, deliveryId: f.unknown.deliveryId,
    catalogId: f.catalogId, locationId: f.b.id, confirmedLocationCode: f.b.code, quantity: 1 })
  async function move(purchaseId: string, revision: number, positionId: string, location: typeof f.a, quantity: number) {
    const holdId = await f.write('receiving/holds', revision, { purchaseId, positionId, quantity, locationId: location.id,
      confirmedLocationCode: location.code, purpose: project.name, reason: 'Reserve materials for this personal build',
      project: { id: project.id, revision: 1 } })
    await f.write('build-projects/custody', revision + 1, {
      projectId: project.id, projectRevision: 1, purchaseId, holdId, sourcePlacementId: positionId,
      sourceLocationId: location.id, confirmedSourceLocationCode: location.code,
      destinationLocationId: f.empty.id, confirmedDestinationLocationCode: f.empty.code,
      quantity, action: 'checkout', inspected: false })
  }
  await move(f.paid.purchaseId, 5, f.position, f.a, 2)
  await move(f.unknown.purchaseId, 4, other, f.b, 1)
  const ids = [f.paid.purchaseId, f.unknown.purchaseId]
  const before = await purchases(page, ids)
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  await page.getByRole('button', { name: 'Open ' + project.name, exact: true }).click()
  await page.getByRole('button', { name: 'Review personal use', exact: true }).press('Enter')
  const dialog = page.getByRole('dialog', { name: 'Record personal use', exact: true })
  const label = dialog.getByLabel('Confirm bin label for ' + f.empty.code, { exact: true })
  const confirm = dialog.getByRole('checkbox', { name: /I confirm these pieces/ })
  const post = dialog.getByRole('button', { name: 'Confirm personal use', exact: true })
  await expect(dialog).toContainText(/USD\s*3\.08/)
  await expect(dialog).toContainText('EUR · Incomplete cost')
  await expect(dialog).toContainText('Unknown item cost')
  await expect(dialog.getByRole('textbox')).toHaveCount(1)
  await label.fill(f.a.code)
  await expect(confirm).toBeDisabled()
  await expect(dialog.getByText('Check the label on this bin.')).toBeVisible()
  await label.fill(f.empty.code)
  const paid = dialog.getByRole('spinbutton', { name: new RegExp(f.paid.purchase) })
  await paid.fill('1')
  await dialog.getByRole('spinbutton', { name: new RegExp(f.unknown.purchase) }).fill('1')
  await expect(confirm).toBeDisabled()
  await paid.fill('2')
  await confirm.check()
  await expect(post).toBeEnabled()
  await label.fill(f.empty.code.toLowerCase())
  await expect(confirm).not.toBeChecked()
  await confirm.check()
  return { f, project, ids, before, dialog, post }
}

test('post checked-out personal materials, retain source costs, inspect an empty lot position and archive', async ({ page }, info) => {
  const { f, ids, before, dialog, post, project } = await checkOut(page)
  await page.setViewportSize({ width: 320, height: 760 })
  expect(await dialog.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true)
  await audit(page)
  const response = page.waitForResponse(r => writing(new URL(r.url())))
  await post.press('Enter')
  const result = await response
  expect(result.status(), await result.text()).toBe(200)
  const receipt = await result.json()
  expect(receipt).toMatchObject({ kind: 'project-use', revision: 2, entityId: project.id })
  const record = recorded(page)
  await expect(record).toContainText('3 pieces used')
  await expect(record).toContainText(/Recorded material cost · USD\s*3\.08/)
  await expect(record).toContainText('EUR · Incomplete cost')
  await expect(record.getByRole('listitem')).toHaveCount(2)
  const path = projects + '/' + project.id + '/use/' + receipt.commandId
  const legacyProof = await page.request.get(path, { headers: f.headers })
  expect(legacyProof.status()).toBe(200)
  expect(await legacyProof.json()).not.toHaveProperty('sources')
  await record.getByText('Cost by original purchase', { exact: true }).press('Enter')
  const euros = record.getByRole('region', { name: 'Original purchase costs in EUR' })
  await expect(euros).toContainText('Some material costs in this currency are unknown.')
  await expect(euros.getByRole('group')).toHaveCount(0)
  const dollars = record.getByRole('region', { name: 'Original purchase costs in USD' })
  await expect(dollars).toContainText(/Adjusted costUSD\s*3\.08/)
  await expect(page.getByRole('button', { name: 'Review personal use' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Edit project' })).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
  await audit(page)
  await page.setViewportSize({ width: 1460, height: 1040 })
  const paid = before.find(p => p.id === f.paid.purchaseId)!
  await f.write('receiving/invoice-components', paid.revision + 1, { purchaseId: f.paid.purchaseId,
    currency: 'USD', componentKind: 'freight', amountMinor: 40, source: 'Fictional late freight' })
  await record.getByRole('button', { name: 'Refresh recorded costs' }).click()
  await expect(record).toContainText(/Recorded material cost · USD\s*3\.18/)
  await expect(record).toContainText(/Known supplier adjustments · USD\s*0\.10/)
  await expect(dollars).toContainText(/Adjusted costUSD\s*3\.18/)
  await record.screenshot({ path: info.outputPath('personal-use.png') })
  const old = await page.request.get(projects, { headers: { ...f.headers, 'X-BrickVault-Project-Use': '',
    'X-BrickVault-Project-Workflow': '1', 'X-BrickVault-Project-Holds': '1', 'X-BrickVault-Project-Custody': '1' } })
  expect(old.status()).toBe(426)
  expect((await old.json()).code).toBe('project_use_upgrade_required')
  const after = await purchases(page, ids)
  for (const source of before) {
    const current = after.find(p => p.id === source.id)!
    expect(current.balances.physicalOnHand).toBe(source.balances.physicalOnHand - (source.id === f.paid.purchaseId ? 2 : 1))
    expect(current.balances.reserved).toBe(0)
    expect(current.offers).toEqual(source.offers)
  }
  await page.getByRole('button', { name: 'Project movements', exact: true }).click()
  const legacy = { ...f.headers, 'X-BrickVault-Project-Use': '' }
  const history = projects + '/' + project.id + '/custody?through='
  expect((await page.request.get(history + '2', { headers: legacy })).status()).toBe(426)
  expect((await page.request.get(history + '1', { headers: legacy })).status()).toBe(200)
  const moves = page.getByRole('region', { name: 'Project movements', exact: true })
  await expect(moves.getByText(/^Personal use · /)).toHaveCount(2)
  await page.getByRole('button', { name: 'Archive project', exact: true }).click()
  await page.getByRole('button', { name: 'Confirm archive', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Confirm archive', exact: true })).toHaveCount(0)
  await page.goto('/#projects/' + project.id)
  await expect(record).toContainText('3 pieces used')
  await expect(page.getByRole('button', { name: 'Archive project', exact: true })).toHaveCount(0)
  await record.getByRole('link', { name: new RegExp(f.paid.purchase) }).click()
  await expect(page.getByText('Used in a build', { exact: true })).toBeVisible()
  await expect(page.getByText('Cost consumed by part-outs, repairs or builds', { exact: true }).locator('+ dd')).toHaveText('USD 3.08')
})

test('a project edit during personal use review blocks posting and preserves typing during the read', async ({ page }) => {
  const { f, ids, before, project, dialog, post } = await checkOut(page)
  const label = dialog.getByLabel('Confirm bin label for ' + f.empty.code, { exact: true })
  await expect(post).toBeEnabled()
  const reading = (url: URL) => url.pathname === projects
  let resume!: () => void
  const paused = new Promise<void>(resolve => { resume = resolve })
  await page.route(reading, async route => {
    await paused
    await route.continue()
  }, { times: 1 })
  const reloading = page.waitForRequest(r => reading(new URL(r.url())))
  let posts = 0
  page.on('request', request => { if (writing(new URL(request.url())) && request.method() === 'POST') posts++ })
  await label.focus()
  try {
    await page.locator('button').filter({ hasText: /^Refresh$/ }).evaluate(button => (button as HTMLButtonElement).click())
    await reloading
    await expect(post).toBeDisabled()
    await expect(label).toBeFocused()
    await page.keyboard.press('End')
    await page.keyboard.type('X')
    await expect(label).toHaveValue(f.empty.code.toLowerCase() + 'X')
    await label.fill(f.empty.code)
    await f.write('build-projects', 1, { ...project, notes: 'Reviewed in another session' })
  } finally { resume() }
  await expect(dialog).toContainText('Close this review and refresh the project')
  await expect(post).toBeDisabled()
  await expect(label).toHaveCount(0)
  expect(posts).toBe(0)
  expect(await purchases(page, ids)).toEqual(before)
  await dialog.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Review personal use' })).toBeFocused()
})

test('lost personal use reply survives reload and size-limited retry until every input matches', async ({ page }) => {
  const { f, ids, post, project } = await checkOut(page)
  const pending = page.getByRole('region', { name: 'Pending confirmations', exact: true })
  const retry = pending.getByRole('button', { name: 'Retry command', exact: true })
  await page.route(writing, async route => {
    const response = await route.fetch()
    expect(response.status(), await response.text()).toBe(200)
    await response.dispose()
    await route.abort('connectionreset')
  }, { times: 1 })
  const issued = page.waitForRequest(r => writing(new URL(r.url())))
  await post.click()
  const command = await issued
  const { commandId } = command.postDataJSON()
  await expect(pending).toContainText(commandId)
  const afterUse = await purchases(page, ids)
  await page.reload()
  await expect(pending).toContainText(commandId)
  const path = projects + '/' + project.id + '/use/' + commandId
  for (const mismatch of [true, false]) {
    if (mismatch) await page.route(url => url.pathname === path, async route => {
      const response = await route.fetch()
      const proof = await response.json()
      proof.command.inputs[1].confirmedLocationCode = f.a.code
      await route.fulfill({ response, json: proof })
      await response.dispose()
    }, { times: 1 })
    await page.route(writing, async route => {
      expect(route.request().postData()).toBe(command.postData())
      await route.fulfill({ status: 413, json: { code: 'request_too_large', message: 'Retry exceeds the limit', correlationId: randomUUID() } })
    }, { times: 1 })
    const checked = page.waitForResponse(r => new URL(r.url()).pathname === path)
    await retry.click()
    expect((await checked).status()).toBe(200)
    if (mismatch) {
      await expect(page.getByText(/Reconnect to verify the original command/)).toBeVisible()
      await expect(retry).toBeDisabled()
      await expect(pending).toContainText(commandId)
      await page.getByRole('button', { name: 'Refresh', exact: true }).click()
      await expect(retry).toBeEnabled()
    }
  }
  await expect(pending).toHaveCount(0)
  await page.getByRole('link', { name: 'Review recorded personal use', exact: true }).click()
  await expect(recorded(page)).toContainText('3 pieces used')
  expect(await purchases(page, ids)).toEqual(afterUse)
})

test('renamed checkout needs physical review and retains its original lot on return', async ({ page }) => {
  const { f, project, dialog } = await checkOut(page)
  await dialog.getByRole('button', { name: 'Cancel' }).click()
  await f.revise()
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  const details = page.getByRole('region', { name: 'Project details', exact: true })
  await expect(details).toContainText('Review required')
  await expect(details.getByRole('button', { name: 'Review personal use' })).toHaveCount(0)
  await details.getByRole('button', { name: 'Return pieces', exact: true }).first().click()
  const returning = page.getByRole('dialog', { name: 'Return pieces', exact: true })
  const review = returning.getByRole('region', { name: 'Catalog name review' })
  await expect(review).toContainText(f.item)
  await expect(review).toContainText('Reidentified plate')
  await returning.getByLabel('Destination bin', { exact: true }).selectOption(f.a.id)
  await returning.getByLabel('Confirm source label', { exact: true }).fill(f.empty.code)
  await returning.getByLabel('Confirm destination label', { exact: true }).fill(f.a.code)
  const submit = returning.getByRole('button', { name: 'Confirm return', exact: true })
  await expect(submit).toBeDisabled()
  await returning.getByRole('checkbox', { name: 'I checked the item, color and condition', exact: true }).check()
  const posted = page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === projects + '/custody')
  await submit.click()
  const response = await posted
  expect(response.status(), await response.text()).toBe(200)
  const body = response.request().postDataJSON()
  expect(body).toMatchObject({ reviewedCatalogRevision: 2, inspected: true, action: 'return' })
  const path = projects + '/' + project.id + '/custody/' + body.commandId
  expect((await page.request.get(path, { headers: { ...f.headers, 'X-BrickVault-Project-Use': '' } })).status()).toBe(426)
  expect((await (await page.request.get(path, { headers: f.headers })).json()).command).toMatchObject(body)
  await expect(returning).toHaveCount(0)
  await expect(details.getByRole('button', { name: 'Return pieces', exact: true })).toHaveCount(1)
})
