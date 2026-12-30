import { randomUUID } from 'node:crypto'
import { expect, type Page } from '@playwright/test'
import { audit, fixture, purchases } from './bin-fixture'
import { test } from './trusted'

const inspecting = '/api/v1/finished-inspections'

async function assembled(page: Page) {
  const f = await fixture(page)
  const projectId = randomUUID(), name = 'Heritage hall ' + f.a.code
  const catalogId = await f.write('catalog', 0, {
    itemType: 'set', itemNumber: 'HALL-' + f.a.code, variant: null, name: 'Fictional hall',
    colorState: 'not-applicable', colorId: null, condition: 'used', completeness: 'complete',
    source: 'Fictional inventory', license: 'operator-owned', mapping: 'confirmed'
  })
  const { purchaseId } = f.paid
  await f.write('build-projects', 0, { id: projectId, name, priority: 5, notes: '', archived: false,
    workflow: { status: 'in-progress', permanentUse: 'resale' },
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 2 }] })
  const holdId = await f.write('receiving/holds', 5, { purchaseId, positionId: f.position,
    locationId: f.a.id, confirmedLocationCode: f.a.code, quantity: 2, purpose: name,
    reason: 'Reserve materials', project: { id: projectId, revision: 1 } })
  const checkoutId = randomUUID()
  const material = await f.write('build-projects/custody', 6, { commandId: checkoutId, projectId,
    projectRevision: 1, purchaseId, holdId, sourcePlacementId: f.position,
    sourceLocationId: f.a.id, confirmedSourceLocationCode: f.a.code, destinationLocationId: f.empty.id,
    confirmedDestinationLocationCode: f.empty.code, quantity: 2, action: 'checkout', inspected: false })
  const custody = await page.request.get('/api/v1/build-projects/' + projectId + '/custody/' + checkoutId, { headers: f.headers })
  expect(custody.status(), await custody.text()).toBe(200)
  const { replacementHoldId, receipt } = await custody.json()
  const positionId = randomUUID()
  const legacy = { ...f.headers, 'X-BrickVault-Finished-Stock': '1', 'X-BrickVault-Set-Contents': '1' }
  const headers = { ...legacy, 'X-BrickVault-Finished-Inspections': '1' }
  const result = await page.request.post('/api/v1/build-projects/use', { headers, data: {
    commandId: positionId, projectId, projectRevision: 1, confirmed: true,
    inputs: [{ holdId: replacementHoldId, positionId: material, locationId: f.empty.id,
      confirmedLocationCode: f.empty.code, quantity: 2, purchaseId, expectedRevision: receipt.revision }],
    output: { catalogId, catalogRevision: 1, locationId: f.b.id, confirmedLocationCode: f.b.code,
      setContents: { includesBox: true, includesInstructions: false } }
  } })
  expect(result.status(), await result.text()).toBe(200)
  const link = '/#inventory/finished/' + positionId
  await page.goto(link)
  const inspector = page.getByRole('complementary', { name: 'Finished item inspector' })
  const history = inspector.getByRole('region', { name: 'Finished item inspection history' })
  const inspect = inspector.getByRole('button', { name: 'Count and inspect finished item' })
  const transfer = inspector.getByRole('button', { name: 'Transfer finished item', exact: true })
  const form = page.getByRole('dialog', { name: 'Count and inspect finished item' })
  const save = form.getByRole('button', { name: 'Save inspection', exact: true })
  const close = form.getByRole('checkbox', { name: 'Close review after this recheck' })
  const label = form.getByLabel('Confirm bin label', { exact: true })
  await expect(history).toContainText('No inspections recorded.')
  async function observe(quantity: number, reason: string, box = true) {
    await inspect.click()
    await form.getByLabel('Counted quantity').fill(String(quantity))
    await form.getByLabel('Reason for inspection').fill(reason)
    await label.fill(f.a.code)
    await expect(save).toBeDisabled()
    await label.fill(f.b.code)
    if (quantity === 1) {
      await form.getByRole('combobox', { name: 'Assessment', exact: true }).selectOption('match')
      await form.getByLabel('Original box observed').selectOption(String(box))
      await expect(save).toBeDisabled()
      await form.getByLabel('Printed instructions observed').selectOption('false')
    }
    await expect(save).toBeEnabled()
  }
  async function submit(version: number, review: boolean) {
    const writing = page.waitForResponse(r => new URL(r.url()).pathname === inspecting)
    await save.press('Enter')
    const response = await writing
    expect(response.status(), await response.text()).toBe(200)
    await expect(history).toContainText('Inspection version ' + version)
    await expect(history).toContainText(review ? 'Review required' : 'No open review')
    await expect(history.getByRole('listitem')).toHaveCount(version)
    return (await response.json()).commandId as string
  }
  return { f, name, headers, legacy, positionId, inspector, history, form, close, transfer, save, observe, submit, link }
}

test('a missing finished set stays recorded and immovable until the operator closes a verified recheck', async ({ page }, info) => {
  const { f, name, headers, legacy, positionId, inspector, history, form, close, transfer, observe, submit, link } = await assembled(page)
  const original = await purchases(page, [f.paid.purchaseId])
  await observe(0, 'Empty shelf at count')
  await expect(close).toHaveCount(0)
  await page.setViewportSize({ width: 320, height: 760 })
  expect(await form.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true)
  await audit(page)
  await page.setViewportSize({ width: 1440, height: 1024 })
  const initial = await submit(1, true)
  await expect(transfer).toBeDisabled()
  await expect(inspector).toContainText('1 recorded · 0 observed')
  await audit(page)
  await history.screenshot({ path: info.outputPath('under-review.png') })
  const register = '/api/v1/inventory/positions?positionId=' + positionId + '&opening=true&quarantine=true'
  const bin = '/api/v1/receiving/bins/' + f.b.id + '/movements?quarantine=true&opening=true'
  for (const path of [register, bin, '/api/v1/finished-transfers/' + positionId]) {
    const previous = await page.request.get(path, { headers: legacy })
    expect(previous.status(), await previous.text()).toBe(426)
    expect((await previous.json()).code).toBe('finished_inspections_upgrade_required')
  }
  expect(await (await page.request.get(bin, { headers })).json()).toMatchObject({
    physicalOnHand: 3, finishedInventory: [{ positionId, inspection: { countedQuantity: 0, reviewRequired: true } }]
  })
  const file = await page.request.get('/api/v1/financial-exports/positions?workspaceId=' + headers['X-Workspace-Id'], { headers })
  expect(file.status()).toBe(200)
  const [head, ...lines] = (await file.text()).replaceAll('"', '').split(/\r?\n/)
  const fields = head.split(','), cells = lines.find(line => line.includes(positionId))!.split(',')
  expect(cells).toHaveLength(fields.length)
  const record = Object.fromEntries(fields.map((key, index) => [key, cells[index]]))
  expect(record).toMatchObject({ origin: 'project-output', observed_units: '0', bin_units: '1', inspection_current: 'true',
    review_required: 'true', inspection_assessment: 'missing', finished_inspection_version: '1' })
  expect(Number(record.known_item_basis_minor)).toBe(308)
  await page.goto('/#financials')
  await page.getByRole('button', { name: 'Inventory', exact: true }).click()
  const financial = page.getByRole('region', { name: 'Finished resale inventory' }).getByRole('row').filter({ hasText: name })
  await expect(financial).toContainText('Review required')
  await expect(financial).toContainText(/USD\s*3\.08/)
  await page.goto(link)
  await observe(1, 'Found without the recorded box', false)
  await expect(form).toContainText('differ from the posted contents')
  await expect(close).toHaveCount(0)
  await submit(2, true)
  await expect(inspector).toContainText('Box or instructions differ')
  expect((await (await page.request.get(register, { headers })).json()).finished.rows[0].inspection)
    .toMatchObject({ assessment: 'contents-differ', reviewRequired: true })
  await observe(1, 'Box found, hold for second check')
  await expect(close).not.toBeChecked()
  await submit(3, true)
  await expect(transfer).toBeDisabled()
  await observe(1, 'Confirmed set, box and contents')
  await close.check()
  await form.getByLabel('Reason for inspection').fill('Second physical check complete')
  await expect(close).not.toBeChecked()
  await close.check()
  await submit(4, false)
  await expect(transfer).toBeEnabled()
  await history.getByText('Inspection receipt', { exact: true }).first().click()
  await expect(history).toContainText('Discrepancy ID ' + initial)
  const mismatch = history.getByRole('listitem').filter({ hasText: 'Found without the recorded box' })
  await expect(mismatch).toContainText('Box or instructions differ · Counted 1')
  await expect(mismatch).not.toContainText('Item matches')
  await expect(history.getByRole('listitem').filter({ hasText: 'Second physical check complete' }))
    .toContainText('Item matches · Counted 1')
  await history.screenshot({ path: info.outputPath('resolved.png') })
  await transfer.click()
  const move = page.getByRole('dialog', { name: 'Transfer finished item' })
  await move.getByRole('combobox', { name: 'Destination bin', exact: true }).selectOption(f.empty.id)
  await move.getByLabel('Confirm source bin label').fill(f.b.code)
  await move.getByLabel('Confirm destination bin label').fill(f.empty.code)
  await move.getByLabel('Reason for transfer').fill('Return to display')
  const posted = page.waitForResponse(r => r.url().endsWith('/finished-transfers'))
  await move.getByRole('button', { name: 'Confirm transfer', exact: true }).click()
  const response = await posted
  expect(response.status(), await response.text()).toBe(200)
  expect(response.request().postDataJSON().expectedInspectionVersion).toBe(4)
  await expect(inspector).toContainText('Moved since last inspection')
  await expect(inspector).toContainText('Latest inspection on record at transfer · Version 4')
  expect(await purchases(page, [f.paid.purchaseId])).toEqual(original)
})

test('a lost inspection reply survives a missing receipt and a different observed count on readback', async ({ page }) => {
  const { f, headers, positionId, history, save, transfer, observe } = await assembled(page)
  const pending = page.getByRole('region', { name: 'Pending confirmations', exact: true })
  const retry = pending.getByRole('button', { name: 'Retry command', exact: true })
  await observe(2, 'Separate the second set for investigation')
  await page.route(inspecting, async route => {
    const response = await route.fetch()
    expect(response.status(), await response.text()).toBe(200)
    await response.dispose()
    await route.abort('connectionreset')
  }, { times: 1 })
  const writing = page.waitForRequest(r => new URL(r.url()).pathname === inspecting)
  await save.click()
  const command = (await writing).postDataJSON()
  expect(command).toMatchObject({ positionId, countedQuantity: 2, assessment: 'extra', closeReview: false })
  await expect(pending).toContainText(command.commandId)
  await page.reload()
  await expect(pending).toContainText(command.commandId)
  const path = inspecting + '/' + positionId + '?before=2'
  await page.route(inspecting, route => route.fulfill({ status: 413,
    json: { code: 'request_too_large', message: 'Retry exceeds the limit', correlationId: randomUUID() } }), { times: 3 })
  await page.route(path, route => route.fulfill({ json: {
    positionId, locationId: f.b.id, revision: 1, inspectionVersion: 0, reviewRequired: false, rows: []
  } }), { times: 1 })
  await retry.click()
  await expect(page.getByText(/The original inspection is still pending/)).toBeVisible()
  await expect(pending).toContainText(command.commandId)
  await page.route(path, async route => {
    const response = await route.fetch()
    const proof = await response.json()
    proof.rows[0].countedQuantity = 3
    await route.fulfill({ response, json: proof })
  }, { times: 1 })
  await retry.click()
  await expect(page.getByText(/Reconnect to verify the original command/)).toBeVisible()
  await expect(pending).toContainText(command.commandId)
  await expect(retry).toBeDisabled()
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await retry.click()
  await expect(pending).toHaveCount(0)
  await expect(page.getByRole('link', { name: 'Review finished item count', exact: true }))
    .toHaveAttribute('href', '#inventory/finished/' + positionId)
  await expect(history).toContainText('Extra units · Counted 2')
  await expect(transfer).toBeDisabled()
  const proof = await page.request.get(path, { headers })
  expect(await proof.json()).toMatchObject({ inspectionVersion: 1, reviewRequired: true,
    rows: [{ commandId: command.commandId, countedQuantity: 2 }] })
})

test('find a held build by review status, recheck it and return to the original recount selection', async ({ page }, info) => {
  const { f, name, headers, legacy, positionId, observe, submit, close, inspector } = await assembled(page)
  const searchUrl = '/api/v1/inventory/positions?finishedReview=true&opening=true&q=' + encodeURIComponent(name)
  const old = await page.request.get(searchUrl, { headers: legacy })
  expect(old.status()).toBe(426)
  expect((await old.json()).code).toBe('finished_inspections_upgrade_required')
  const empty = await page.request.get(searchUrl, { headers })
  expect(empty.status(), await empty.text()).toBe(200)
  expect(await empty.json()).toMatchObject({ finishedReview: true, matchingPositions: 0, matchingUnits: 0, rows: [] })
  await observe(0, 'Missing during routine check')
  await submit(1, true)
  const dismiss = inspector.getByRole('button', { name: 'Close finished item inspector' })
  await dismiss.click()

  const register = page.getByRole('region', { name: 'Stock register' })
  const review = register.getByRole('checkbox', { name: 'Finished items awaiting review' })
  const bin = register.getByRole('combobox', { name: 'Bin', exact: true })
  const type = register.getByRole('combobox', { name: 'Item type', exact: true })
  const query = register.getByRole('searchbox')
  const selected = register.getByRole('checkbox', { name: /Select position .* for recount/ }).first()
  const open = register.getByRole('link', { name: 'Inspect finished item Fictional hall in ' + f.b.code + ', position ' + positionId })
  const total = page.getByRole('group', { name: 'Matching inventory totals' }).locator('strong')
  const none = register.getByText('No finished items awaiting review match this search.')
  await bin.selectOption(f.b.id)
  await expect(open).toBeVisible()
  await selected.check()
  await review.check()
  await expect(total).toHaveText(['1'])
  await expect(register).toContainText('1 recount selection')
  await expect(register.getByRole('button', { name: 'Preview recount' })).toHaveCount(0)
  await expect(selected).toHaveCount(0)
  await expect(open).toBeVisible()
  await bin.selectOption(f.a.id)
  await expect(none).toBeVisible()
  await bin.selectOption('')
  await expect(open).toBeVisible()
  await type.selectOption('part')
  await expect(none).toBeVisible()
  await type.selectOption('set')
  await query.fill(name)
  await query.press('Enter')
  await expect(total).toHaveText(['1'])
  await expect(open).toBeVisible()
  await page.setViewportSize({ width: 320, height: 760 })
  expect(await register.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true)
  await audit(page)
  const row = register.getByRole('row').filter({ has: page.getByRole('link', { name: /Inspect finished item/ }) })
  await expect(row).toContainText('1 recorded · 0 observed')
  expect((await row.textContent() ?? '').match(/1 recorded/g)).toHaveLength(1)
  await register.screenshot({ path: info.outputPath('review-list.png') })
  await page.setViewportSize({ width: 1440, height: 1024 })
  await open.click()
  await observe(1, 'Found with original box')
  await submit(2, true)
  await dismiss.click()
  await expect(review).toBeChecked()
  await expect(open).toBeVisible()
  await open.click()
  await observe(1, 'Confirmed all contents')
  await close.check()
  await submit(3, false)
  await dismiss.click()
  await expect(none).toBeVisible()
  await expect(total).toHaveText(['0'])
  await expect(open).toHaveCount(0)
  await register.getByRole('button', { name: 'Clear filters' }).click()
  await expect(review).not.toBeChecked()
  await bin.selectOption(f.b.id)
  await expect(open).toBeVisible()
  await expect(selected).toBeChecked()
})

test('an unconfirmed review filter or a closed result cannot appear as a verified list', async ({ page }) => {
  const { f, inspector, observe, submit } = await assembled(page)
  await observe(0, 'Rechecking lost set')
  await submit(1, true)
  await inspector.getByRole('button', { name: 'Close finished item inspector' }).click()
  const register = page.getByRole('region', { name: 'Stock register' })
  const filter = register.getByRole('checkbox', { name: 'Finished items awaiting review' })
  await register.getByRole('combobox', { name: 'Bin', exact: true }).selectOption(f.b.id)
  const mismatch = register.getByText(/could not verify the server response/)
  const verified = register.getByRole('link', { name: /Inspect finished item/ })
  await expect(verified).toBeVisible()
  for (const fault of ['missing filter echo', 'closed review']) {
    await page.route(url => url.pathname === '/api/v1/inventory/positions' && url.searchParams.get('finishedReview') === 'true',
      async route => {
        const response = await route.fetch()
        const data = await response.json()
        if (fault === 'missing filter echo') delete data.finishedReview
        else data.finished.rows[0].inspection.reviewRequired = false
        await route.fulfill({ response, json: data })
      }, { times: 1 })
    await filter.check()
    await expect(mismatch).toBeVisible()
    await expect(verified).toHaveCount(0)
    await expect(register).not.toContainText('No finished items awaiting review')
    await filter.uncheck()
    await expect(verified).toBeVisible()
  }
})
