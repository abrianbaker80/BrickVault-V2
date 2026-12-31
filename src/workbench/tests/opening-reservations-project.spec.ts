import { readFile } from 'node:fs/promises'
import { expect, type Locator } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { audit, signIn } from './bin-fixture'
import { test } from './trusted'

const endpoint = '/api/v1/build-projects/opening-reservations'

test('reserve verified opening stock, check out to a project bin and inspect the return', async ({ page }, info) => {
  await page.goto('/#projects')
  await signIn(page)
  const session = await (await page.request.get('/api/v1/session')).json()
  const projectBin = await page.request.post('/api/v1/locations', { headers: { Origin: new URL(page.url()).origin,
    'X-CSRF-Token': session.csrfToken, 'X-Workspace-Id': session.workspaceId }, data: {
    commandId: randomUUID(), expectedRevision: 0, code: 'P-01', name: 'Training project tray'
  } })
  expect(projectBin.status(), await projectBin.text()).toBe(200)
  const destination = await projectBin.json()
  await page.reload()
  const select = page.getByRole('button', { name: 'Open Training tower', exact: true })
  const details = page.getByRole('region', { name: 'Project details', exact: true })
  const opening = details.getByRole('region', { name: /^Opening stock for Fiction-1/ })
  const reservations = details.getByRole('region', { name: 'Opening reservations for Fiction-1', exact: true })
  const row = (bin: string) => opening.getByRole('listitem').filter({ has: page.getByRole('link', { name: bin, exact: true }) })
  const write = (url: URL) => url.pathname === endpoint
  async function typeWhileRefreshing(dialog: Locator, save: Locator) {
    const reason = dialog.getByRole('textbox', { name: 'Reason', exact: true })
    const value = await reason.inputValue()
    const poll = (url: URL) => url.pathname.endsWith(dialog === form ? '/opening-stock' : '/build-projects')
    let resume!: () => void
    const wait = new Promise<void>(resolve => { resume = resolve })
    await page.route(poll, async route => { await wait; await route.continue() }, { times: 1 })
    await reason.focus()
    const pending = page.waitForRequest(request => poll(new URL(request.url())))
    try {
      await page.locator('button').filter({ hasText: /^Refresh$/ }).evaluate(button => (button as HTMLButtonElement).click())
      await pending
      await expect(save).toBeDisabled()
      await expect(reason).toBeFocused()
      await page.keyboard.press('End')
      await page.keyboard.type(' now')
      await expect(reason).toHaveValue(value + ' now')
      await reason.fill(value)
    } finally { resume() }
    await expect(save).toBeEnabled()
    await expect(reason).toBeFocused()
  }
  await select.click()
  await expect(details).toContainText('0 of 3 pieces covered')
  await details.getByRole('button', { name: 'Check opening stock', exact: true }).click()
  await expect(row('A-01')).toContainText('1 held for builds')
  await expect(row('A-01')).toContainText('3 reserved for customers')
  await expect(row('A-01').getByRole('button', { name: 'Reserve opening pieces' })).toHaveCount(0)
  await expect(row('A-02')).toContainText('2 unclaimed')
  await expect(row('A-02')).toContainText('Verified off-sale stock')
  const reserve = row('A-02').getByRole('button', { name: 'Reserve opening pieces', exact: true })
  await reserve.press('Enter')
  const form = page.getByRole('dialog', { name: 'Reserve opening pieces', exact: true })
  const quantity = form.getByRole('spinbutton', { name: 'Quantity to reserve' })
  const label = form.getByRole('textbox', { name: 'Confirm bin code' })
  const confirm = form.getByRole('button', { name: 'Confirm reservation', exact: true })
  await expect(form).toContainText('Training tower · A-02 · Listing 999')
  await form.getByRole('textbox', { name: 'Reason', exact: true }).fill('Reserve verified parts for this build')
  await label.fill('A-01')
  await quantity.fill('2')
  await expect(confirm).toBeDisabled()
  await label.fill('A-02')
  await quantity.fill('3')
  await expect(confirm).toBeDisabled()
  await quantity.fill('2')
  await typeWhileRefreshing(form, confirm)
  // Even if every quantity is unchanged, a different proof requires a new decision.
  const lookup = (url: URL) => url.pathname.endsWith('/opening-stock')
  await page.route(lookup, async route => {
    const response = await route.fetch()
    const content = await response.json()
    const row = content.rows.find((candidate: { reservationProof?: unknown }) => candidate.reservationProof)
    row.reservationProof.reviewToken = 'a'.repeat(64)
    await route.fulfill({ response, json: content })
    await response.dispose()
  }, { times: 1 })
  await page.locator('button').filter({ hasText: /^Refresh$/ }).evaluate(button => (button as HTMLButtonElement).click())
  await expect(form).toContainText('The project or opening stock changed.')
  await expect(confirm).toBeDisabled()
  await form.getByRole('button', { name: 'Cancel' }).click()
  const refreshed = page.waitForResponse(response => lookup(new URL(response.url())))
  await opening.getByRole('button', { name: 'Refresh opening stock', exact: true }).click()
  await refreshed
  await reserve.click()
  await quantity.fill('2')
  await label.fill('A-02')
  await form.getByLabel('Reason').fill('Reserve verified parts for this build')
  await expect(confirm).toBeEnabled()
  await form.screenshot({ path: info.outputPath('reserve-opening.png') })
  await page.setViewportSize({ width: 320, height: 780 })
  expect(await form.evaluate(dialog => dialog.scrollWidth <= dialog.clientWidth + 1)).toBe(true)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  await audit(page)

  await page.route(write, async route => {
    const response = await route.fetch()
    expect(response.status(), await response.text()).toBe(200)
    await response.dispose()
    await route.abort('connectionreset')
  }, { times: 1 })
  const writing = page.waitForRequest(request => write(new URL(request.url())))
  await confirm.press('Enter')
  const posted = (await writing).postDataJSON()
  expect(posted).toMatchObject({ action: 'hold', holdId: posted.commandId, expectedRevision: 0, quantity: 2,
    confirmedBinCode: 'A-02', inventoryId: '999', reason: 'Reserve verified parts for this build' })
  expect(posted.reviewToken).toEqual(expect.any(String))
  const pending = page.getByRole('region', { name: 'Pending confirmations', exact: true })
  await expect(pending).toContainText(posted.commandId)
  await page.reload()
  await expect(pending).toContainText(posted.commandId)
  await page.route(write, route => {
    expect(route.request().postDataJSON()).toEqual(posted)
    return route.continue()
  }, { times: 1 })
  const retrying = page.waitForResponse(response => write(new URL(response.url())))
  await pending.getByRole('button', { name: 'Retry command', exact: true }).click()
  const retry = await retrying
  expect(retry.status(), await retry.text()).toBe(200)
  expect((await retry.json()).commandId).toBe(posted.commandId)
  await expect(pending).toHaveCount(0)
  await select.click()
  await expect(details).toContainText('2 of 3 pieces covered')
  await expect(reservations.getByRole('listitem')).toHaveCount(1)
  await expect(reservations).toContainText('A-02 · 2 reserved')

  await details.getByRole('button', { name: 'Review material costs', exact: true }).click()
  const costs = details.getByRole('region', { name: 'Material costs', exact: true })
  await expect(costs.getByRole('region', { name: 'Opening stock basis' })).toContainText('Owner-declared basis · USD 0.002')
  await expect(costs).not.toContainText('No pieces reserved')
  await costs.getByRole('button', { name: 'Close costs' }).click()
  await reservations.screenshot({ path: info.outputPath('reserved-opening.png') })
  const list = page.getByRole('region', { name: 'Wanted list', exact: true })
  const confirmMatch = list.getByRole('checkbox', { name: /^Confirm BrickLink match/ })
  const download = list.getByRole('button', { name: 'Download wanted list', exact: true })
  const closeList = list.getByRole('button', { name: 'Close list', exact: true })
  const individual = 'Review wanted list'
  const combined = 'All active projects · Wanted list'
  async function reviewList(name: string, missing: number) {
    await page.getByRole('button', { name, exact: true }).click()
    await expect(list).toContainText(`3 required · ${3 - missing} available · ${missing} missing`)
    await expect(confirmMatch).not.toBeChecked()
    await expect(download).toBeDisabled()
  }
  async function exportList(name: string, missing: number) {
    await reviewList(name, missing)
    await confirmMatch.check()
    const started = page.waitForEvent('download')
    await download.click()
    const file = await started
    expect(file.suggestedFilename()).toBe(name === individual ? 'brickvault-project.xml' : 'brickvault-active-projects.xml')
    const xml = await readFile(await file.path(), 'utf8')
    expect(xml.match(/<ITEM>/g)).toHaveLength(1)
    expect(xml).toContain(`<ITEM><ITEMTYPE>P</ITEMTYPE><ITEMID>Fiction-1</ITEMID><COLOR>2</COLOR><MINQTY>${missing}</MINQTY><CONDITION>U</CONDITION></ITEM>`)
    await closeList.click()
  }

  // Change the count after the match was confirmed. Keep the original hold
  // protected and require an explicit recount and closure before either export.
  async function count(quantity: number | null) {
    const path = '/api/v1/inventory/opening-positions/' + posted.positionId + '/counts'
    const headers = { Origin: new URL(page.url()).origin, 'X-CSRF-Token': session.csrfToken, 'X-Workspace-Id': session.workspaceId }
    const current = await page.request.get(path, { headers })
    expect(current.status(), await current.text()).toBe(200)
    const snapshot = await current.json()
    const p = snapshot.position
    expect(p).toMatchObject({ positionId: posted.positionId, binCode: 'A-02', binQuantity: 2 })
    const closing = quantity === null
    const result = await page.request.post('/api/v1/inventory/opening-counts', { headers, data: {
      commandId: randomUUID(), runId: p.runId, positionId: p.positionId, locationId: p.locationId,
      expectedRevision: snapshot.revision, expectedMovementVersion: snapshot.movementVersion,
      expectedLocationRevision: snapshot.locationRevision, expectedQuantity: p.binQuantity,
      action: closing ? 'close' : 'observe', confirmedLocationCode: p.binCode, countedQuantity: quantity,
      reason: 'Check the training bin before ordering', shortageId: closing ? snapshot.openShortageId : null,
      witnessId: closing ? snapshot.events[0].id : null
    } })
    expect(result.status(), await result.text()).toBe(200)
  }
  await reviewList(individual, 1)
  await confirmMatch.check()
  await expect(download).toBeEnabled()
  const files: string[] = []
  page.on('download', file => files.push(file.suggestedFilename()))
  await count(1)
  await download.click()
  await expect(list).toContainText('Review the protected hold for Fiction-1')
  await expect(confirmMatch).not.toBeChecked()
  await expect(confirmMatch).toBeDisabled()
  await expect(download).toBeDisabled()
  await closeList.click()
  await reviewList(combined, 3)
  await expect(list).toContainText('Review the protected hold for Fiction-1')
  await expect(confirmMatch).toBeDisabled()
  await closeList.click()
  expect(files).toEqual([])
  await count(2)
  await count(null)
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(details).toContainText('2 of 3 pieces covered')
  await exportList(individual, 1)
  await exportList(combined, 1)
  await details.getByRole('button', { name: 'Pick by bin', exact: true }).click()
  const pick = details.getByRole('region', { name: 'Project pick list', exact: true })
  await expect(pick).toContainText('0 of 3 checked out')
  await expect(pick).toContainText('2 reserved from opening stock')
  await expect(pick.getByRole('region', { name: 'Opening reservations in A-02' })).toContainText('2 × Fiction-1')
  await expect(pick.getByRole('button', { name: 'Check out', exact: true })).toHaveCount(0)
  await details.getByRole('button', { name: 'Show requirements', exact: true }).click()

  const checkout = reservations.getByRole('button', { name: 'Check out opening pieces', exact: true })
  await checkout.click()
  const move = page.getByRole('dialog', { name: 'Check out opening pieces', exact: true })
  await move.getByRole('combobox', { name: 'Project bin', exact: true }).selectOption(destination.entityId)
  await move.getByLabel('Quantity to check out').fill('1')
  await move.getByLabel('Confirm original bin label').fill('A-02')
  await move.getByLabel('Confirm project bin label').fill('A-01')
  await move.getByLabel('Reason').fill('Use the training project tray')
  await expect(move.getByRole('button', { name: 'Confirm checkout' })).toBeDisabled()
  await move.getByLabel('Confirm project bin label').fill('P-01')
  const checking = page.waitForResponse(response => write(new URL(response.url())))
  await move.getByRole('button', { name: 'Confirm checkout' }).click()
  const checked = await checking
  expect(checked.status(), await checked.text()).toBe(200)
  const checkoutBody = checked.request().postDataJSON()
  expect(checkoutBody).toMatchObject({ action: 'checkout', expectedRevision: 1, holdId: posted.holdId,
    locationId: posted.locationId, locationRevision: expect.any(Number), confirmedBinCode: 'A-02', projectLocationId: destination.entityId,
    projectLocationRevision: destination.revision, confirmedProjectBinCode: 'P-01', quantity: 1, inspected: false, reviewToken: null })
  await expect(reservations).toContainText('P-01 · 1 checked out')
  await expect(reservations).toContainText('A-02 · 1 reserved')
  await details.getByRole('button', { name: 'Pick by bin', exact: true }).click()
  await expect(pick).toContainText('1 of 3 checked out')
  await expect(pick.getByRole('region', { name: 'Opening reservations in P-01' })).toContainText('1 × Fiction-1')
  await details.getByRole('button', { name: 'Show requirements', exact: true }).click()

  async function release(expectedRevision: number) {
    await reservations.getByRole('button', { name: 'Release opening pieces', exact: true }).click()
    const releaseForm = page.getByRole('dialog', { name: 'Release opening pieces', exact: true })
    await releaseForm.getByRole('spinbutton', { name: 'Quantity to release' }).fill('1')
    await releaseForm.getByRole('textbox', { name: 'Confirm bin code' }).fill('A-02')
    await releaseForm.getByRole('textbox', { name: 'Reason', exact: true }).fill('Reduce the opening stock allocation')
    await releaseForm.getByRole('spinbutton', { name: 'Quantity to release' }).fill('2')
    await expect(releaseForm.getByRole('button', { name: 'Confirm release' })).toBeDisabled()
    await releaseForm.getByRole('spinbutton', { name: 'Quantity to release' }).fill('1')
    await typeWhileRefreshing(releaseForm, releaseForm.getByRole('button', { name: 'Confirm release' }))
    const receiving = page.waitForResponse(response => write(new URL(response.url())))
    await releaseForm.getByRole('button', { name: 'Confirm release', exact: true }).press('Enter')
    const response = await receiving
    expect(response.status(), await response.text()).toBe(200)
    expect(response.request().postDataJSON()).toMatchObject({ action: 'release', holdId: posted.holdId,
      expectedRevision, quantity: 1, confirmedBinCode: 'A-02', reviewToken: null })
  }
  await release(2)
  await expect(reservations).toContainText('A-02 · 0 reserved')
  await expect(reservations.getByRole('button', { name: 'Release opening pieces' })).toHaveCount(0)
  await exportList(combined, 2)
  // An occupied tray may be retired before the pieces are due back.
  const retired = await page.request.post('/api/v1/locations/archives', { headers: { Origin: new URL(page.url()).origin,
    'X-CSRF-Token': session.csrfToken, 'X-Workspace-Id': session.workspaceId }, data: {
    commandId: randomUUID(), expectedRevision: destination.revision, locationId: destination.entityId,
    confirmedLabel: 'P-01', reason: 'Retire the occupied training tray', expectedPhysicalQuantity: 1, expectedPositionCount: 1
  } })
  expect(retired.status(), await retired.text()).toBe(200)
  await page.reload()
  await select.click()
  await reservations.getByRole('button', { name: 'Return opening pieces' }).click()
  const returning = page.getByRole('dialog', { name: 'Return opening pieces' })
  await returning.getByLabel('Confirm original bin label').fill('A-02')
  await returning.getByLabel('Confirm project bin label').fill('P-01')
  await returning.getByLabel('Reason').fill('Inspected the piece and returned it to its opening bin')
  const returnButton = returning.getByRole('button', { name: 'Confirm return' })
  await expect(returnButton).toBeDisabled()
  await returning.getByRole('checkbox').check()
  await page.route(write, async route => {
    const response = await route.fetch()
    expect(response.status(), await response.text()).toBe(200)
    await response.dispose()
    await route.abort('connectionreset')
  }, { times: 1 })
  const sent = page.waitForRequest(request => write(new URL(request.url())))
  await returnButton.click()
  const returned = (await sent).postDataJSON()
  expect(returned).toMatchObject({ action: 'return', expectedRevision: 3, holdId: posted.holdId,
    locationId: posted.locationId, confirmedBinCode: 'A-02', projectLocationId: destination.entityId,
    projectLocationRevision: (await retired.json()).revision, confirmedProjectBinCode: 'P-01', inspected: true, quantity: 1, reviewToken: null })
  await expect(pending).toContainText(returned.commandId)
  await page.reload()
  const readback = page.waitForResponse(response => new URL(response.url()).pathname.endsWith('/opening-reservations/' + returned.commandId))
  const retried = page.waitForResponse(response => write(new URL(response.url())))
  await pending.getByRole('button', { name: 'Retry command', exact: true }).click()
  expect((await retried).request().postDataJSON()).toEqual(returned)
  expect((await (await readback).json()).command).toMatchObject(returned)
  await expect(pending).toHaveCount(0)
  await select.click()
  await expect(reservations.getByRole('listitem')).toHaveCount(0)
  await expect(details).toContainText('0 of 3 pieces covered')
  await details.getByRole('button', { name: 'Check opening stock', exact: true }).click()
  await expect(row('A-02')).toContainText('2 unclaimed')
  await expect(row('A-01')).toContainText('1 held for builds · 3 reserved for customers')
  await exportList(individual, 3)
  expect(files).toHaveLength(4)
  const history = details.getByRole('region', { name: 'Opening reservation history' })
  await history.getByRole('button', { name: 'Opening reservation history' }).click()
  const entries = history.getByRole('listitem').filter({ hasText: posted.holdId })
  await expect(entries).toHaveCount(4)
  await expect(entries.nth(0)).toContainText('Inspected return')
  await expect(entries.nth(0)).toContainText('P-01 → A-02')
  await expect(entries.nth(2)).toContainText('A-02 → P-01')
  await expect(entries.nth(2)).toContainText(checkoutBody.commandId)
})
