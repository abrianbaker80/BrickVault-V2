import { randomUUID } from 'node:crypto'
import { expect, type Locator, type Page } from '@playwright/test'
import { audit, fixture, purchases } from './bin-fixture'
import { test } from './trusted'

const endpoint = '/api/v1/finished-dispositions'
const labels = {
  loss: 'Post finished item loss', recover: 'Recover finished item', release: 'Release finished item from quarantine'
}

async function finishedSet(page: Page) {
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
  const register = '/api/v1/inventory/positions?opening=true&quarantine=true'
  const exact = register + '&positionId=' + positionId
  const movement = '/api/v1/finished-transfers/' + positionId
  await page.goto(link)
  const inspector = page.getByRole('complementary', { name: 'Finished item inspector' })
  const moves = inspector.getByRole('region', { name: 'Finished item transfer history' })
  const transfer = inspector.getByRole('button', { name: 'Transfer finished item', exact: true })
  const inspect = inspector.getByRole('button', { name: 'Count and inspect finished item' })
  await expect(inspect).toBeEnabled()
  const missingId = randomUUID()
  const missing = await page.request.post('/api/v1/finished-inspections', { headers, data: {
    commandId: missingId, positionId, locationId: f.b.id, confirmedLocationCode: f.b.code,
    expectedRevision: 1, expectedInspectionVersion: 0, countedQuantity: 0,
    assessment: 'missing', reason: 'Confirmed empty display bin', closeReview: false
  } })
  expect(missing.status(), await missing.text()).toBe(200)
  await page.reload()

  async function open(action: keyof typeof labels) {
    await inspector.getByRole('button', { name: labels[action], exact: true }).click()
    return page.getByRole('dialog', { name: labels[action], exact: true })
  }
  async function submit(form: Locator, title: string) {
    const writing = page.waitForResponse(response => new URL(response.url()).pathname === endpoint)
    await form.getByRole('button', { name: title, exact: true }).click()
    const response = await writing
    expect(response.status(), await response.text()).toBe(200)
    return { ...await response.json(), body: response.request().postDataJSON() }
  }
  async function postLoss(narrow = false) {
    const form = await open('loss')
    const button = form.getByRole('button', { name: 'Confirm loss', exact: true })
    await form.getByLabel('Confirm source bin label').fill(f.b.code)
    await form.getByLabel('Reason', { exact: true }).fill('Verified loss after bin search')
    await expect(button).toBeDisabled()
    await form.getByRole('checkbox', { name: /I confirm the item is missing/ }).check()
    if (narrow) {
      await page.setViewportSize({ width: 320, height: 760 })
      expect(await form.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true)
      await audit(page)
      await page.setViewportSize({ width: 1440, height: 900 })
    }
    const saved = await submit(form, 'Confirm loss')
    expect(saved).toMatchObject({ entityId: positionId, revision: 2, kind: 'finished-disposition', body: {
      referenceId: missingId, expectedRevision: 1, expectedInspectionVersion: 1, assessment: 'missing', confirmed: true
    } })
    await expect(inspector).toContainText('Lost · 0 on hand')
    await expect(transfer).toBeDisabled()
    await expect(inspect).toBeDisabled()
    return saved.commandId as string
  }
  async function recoveryForm(box: 'yes' | 'no') {
    const form = await open('recover')
    await form.getByLabel('Confirm source bin label').fill(f.b.code)
    await form.getByRole('combobox', { name: 'Destination bin', exact: true }).selectOption(f.empty.id)
    await form.getByLabel('Confirm destination bin label').fill(f.empty.code)
    await form.getByRole('combobox', { name: 'Recovery assessment', exact: true }).selectOption('match')
    await form.getByRole('combobox', { name: 'Original box', exact: true }).selectOption(box)
    await form.getByRole('combobox', { name: 'Printed instructions', exact: true }).selectOption('no')
    await form.getByLabel('Reason', { exact: true }).fill('Recovered from the returns shelf')
    await form.getByRole('checkbox', { name: /I inspected the recovered item/ }).check()
    return form
  }
  return { f, headers, positionId, name, link, register, exact, movement, inspector, moves, transfer, open, submit, postLoss, recoveryForm }
}

test('a verified loss leaves stock, a different-bin recovery stays quarantined, and exact inspection releases it', async ({ page }, info) => {
  const { f, headers, positionId, name, link, register, exact, movement, inspector, moves, transfer, open, submit, postLoss, recoveryForm } = await finishedSet(page)
  const purchased = await purchases(page, [f.paid.purchaseId])
  const lossId = await postLoss(true)
  const positionsCsv = async () => {
    const response = await page.request.get('/api/v1/financial-exports/positions?workspaceId=' + headers['X-Workspace-Id'], { headers })
    expect(response.status()).toBe(200)
    const [head, ...lines] = (await response.text()).replaceAll('"', '').split(/\r?\n/)
    const fields = head.split(',')
    return lines.filter(line => line.includes(positionId)).map(line => {
      const values = line.split(',')
      expect(values).toHaveLength(fields.length)
      return Object.fromEntries(fields.map((key, index) => [key, values[index]]))
    })
  }
  expect(await positionsCsv()).toEqual([])
  const lost = await page.request.get(exact, { headers })
  expect(lost.status(), await lost.text()).toBe(200)
  expect(await lost.json()).toMatchObject({ matchingPositions: 1, matchingUnits: 0,
    finished: { matchingLost: 1, rows: [{ positionId, disposition: { state: 'lost', lossId } }] } })
  const { 'X-BrickVault-Finished-Dispositions': _omitted, ...legacy } = headers
  const old = await page.request.get(exact, { headers: legacy })
  expect(old.status(), await old.text()).toBe(426)
  expect((await old.json()).code).toBe('finished_dispositions_upgrade_required')
  const ordinary = await page.request.get(register + '&q=' + encodeURIComponent(name), { headers })
  expect(await ordinary.json()).toMatchObject({ matchingPositions: 0, matchingUnits: 0 })
  await page.goto('/#inventory')
  await page.getByRole('checkbox', { name: 'Lost or quarantined finished items', exact: true }).check()
  await expect(page.getByRole('link', { name: new RegExp('Inspect finished item ' + name) })).toBeVisible()
  await page.goto(link)

  await page.setViewportSize({ width: 1440, height: 1320 })
  const recovery = await recoveryForm('no')
  await expect(recovery).toContainText('Box or instructions differ.')
  await expect(recovery).toContainText('The recovered item will be held in quarantine.')
  await recovery.screenshot({ path: info.outputPath('recovery.png') })
  const recovered = await submit(recovery, 'Confirm recovery')
  expect(recovered).toMatchObject({ entityId: positionId, revision: 3, body: {
    referenceId: lossId, action: 'recover', destinationLocationId: f.empty.id,
    observedContents: { includesBox: false, includesInstructions: false }
  } })
  await expect(inspector).toContainText('Quarantined · 1 unlisted unit in ' + f.empty.code)
  expect(await positionsCsv()).toMatchObject([{ finished_state: 'quarantined', bin_units: '1', quarantined_units: '1',
    finished_disposition_id: recovered.commandId, finished_loss_id: lossId }])
  await expect(moves).toContainText('Recovered into quarantine')
  await expect(transfer).toBeDisabled()
  const quarantined = await page.request.get(register + '&finishedExceptions=true&q=' + encodeURIComponent(name), { headers })
  expect(quarantined.status(), await quarantined.text()).toBe(200)
  expect(await quarantined.json()).toMatchObject({ finishedExceptions: true, matchingPositions: 1, matchingUnits: 1,
    finished: { rows: [{ positionId, locationId: f.empty.id, disposition: { state: 'quarantined', lossId } }] } })
  const release = await open('release')
  await release.getByLabel('Confirm source bin label').fill(f.empty.code)
  await release.getByRole('combobox', { name: 'Original box', exact: true }).selectOption('no')
  await release.getByRole('combobox', { name: 'Printed instructions', exact: true }).selectOption('no')
  await release.getByLabel('Reason', { exact: true }).fill('Verified complete after matching the box')
  const confirmed = release.getByRole('checkbox', { name: /I inspected the exact item/ })
  await confirmed.check()
  await expect(release.getByRole('button', { name: 'Confirm release', exact: true })).toBeDisabled()
  await release.getByRole('combobox', { name: 'Original box', exact: true }).selectOption('yes')
  await expect(confirmed).not.toBeChecked()
  await confirmed.check()
  expect(await submit(release, 'Confirm release')).toMatchObject({ revision: 4, body: { action: 'release', referenceId: recovered.commandId } })
  await expect(transfer).toBeEnabled()
  await expect(moves).toContainText('Released from quarantine')
  await expect(moves).toContainText('Box or instructions differ')
  await moves.screenshot({ path: info.outputPath('history.png') })
  expect(await positionsCsv()).toMatchObject([{ finished_state: 'available', bin_units: '1', quarantined_units: '0',
    finished_loss_id: lossId }])
  const cleared = await page.request.get(register + '&finishedExceptions=true&q=' + encodeURIComponent(name), { headers })
  expect(await cleared.json()).toMatchObject({ finishedExceptions: true, matchingPositions: 0, matchingUnits: 0 })
  const proof = await page.request.get(movement, { headers })
  expect(await proof.json()).toMatchObject({ revision: 4, locationId: f.empty.id, disposition: { state: 'available', lossId }, rows: [
    { revision: 4, disposition: { action: 'release' } }, { revision: 3, disposition: { action: 'recover' } },
    { revision: 2, disposition: { action: 'loss' } }
  ] })
  expect(await purchases(page, [f.paid.purchaseId])).toEqual(purchased)
  await page.goto('/#financials')
  await page.getByRole('button', { name: 'Evidence', exact: true }).click()
  const entries = page.getByRole('row').filter({ hasText: lossId })
  await expect(entries).toHaveCount(2)
  const detail = entries.first().getByRole('link', { name: 'View finished item' })
  await expect(detail).toHaveAttribute('href', '#inventory/finished/' + positionId)
  await detail.click()
  await expect(moves).toContainText('Released from quarantine')
})

test('lost recovery response requires exact evidence after a 413 retry', async ({ page }) => {
  const { f, headers, movement, positionId, moves, transfer, postLoss, recoveryForm } = await finishedSet(page)
  await postLoss()
  const baseline = await (await page.request.get(movement, { headers })).json()
  const form = await recoveryForm('yes')
  await page.route(endpoint, async route => {
    const response = await route.fetch()
    expect(response.status(), await response.text()).toBe(200)
    await response.dispose()
    await route.abort('connectionreset')
  }, { times: 1 })
  const writing = page.waitForRequest(request => new URL(request.url()).pathname === endpoint)
  await form.getByRole('button', { name: 'Confirm recovery', exact: true }).click()
  const command = (await writing).postDataJSON()
  const pending = page.getByRole('region', { name: 'Pending confirmations', exact: true })
  const retry = pending.getByRole('button', { name: 'Retry command', exact: true })
  await expect(pending).toContainText(command.commandId)
  await page.reload()
  await expect(pending).toContainText(command.commandId)

  const proof = (url: URL) => url.pathname === movement && url.searchParams.get('before') === '4'
  await page.route(endpoint, route => {
    expect(route.request().postDataJSON()).toEqual(command)
    return route.fulfill({ status: 413, json: { code: 'request_too_large', message: 'Retry exceeds limit', correlationId: randomUUID() } })
  }, { times: 3 })
  await page.route(proof, route => route.fulfill({ json: baseline }), { times: 1 })
  await retry.click()
  await expect(page.getByText(/original finished item action is still pending/)).toBeVisible()
  await expect(pending).toContainText(command.commandId)
  await page.route(proof, async route => {
    const response = await route.fetch()
    const data = await response.json()
    data.rows[0].reason = 'Different original observation'
    await route.fulfill({ response, json: data })
    await response.dispose()
  }, { times: 1 })
  await retry.click()
  await expect(page.getByText(/Reconnect to verify the original command/)).toBeVisible()
  await expect(pending).toContainText(command.commandId)
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await retry.click()
  await expect(pending).toHaveCount(0)
  await expect(page.getByRole('link', { name: 'Review finished item history', exact: true })).toHaveAttribute('href', '#inventory/finished/' + positionId)
  await expect(moves.getByRole('listitem').filter({ hasText: 'Recovered to available stock' })).toHaveCount(1)
  await expect(moves).toContainText(f.b.code + ' → ' + f.empty.code)
  await expect(transfer).toBeEnabled()
})
