import { expect, type Page } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { test } from './trusted'
import { audit, signIn } from './bin-fixture'

const write = '/api/v1/build-projects/opening-links'
const details = (page: Page) => page.getByRole('region', { name: 'Project details', exact: true })
const panel = (page: Page) => details(page).getByRole('region', { name: 'Opening build holds for Fiction-1' })
const reservation = (page: Page) => panel(page).getByRole('listitem').filter({ hasText: 'Reservation 43' })

async function show(page: Page) {
  await page.getByRole('button', { name: 'Open Training tower', exact: true }).click()
  await details(page).getByRole('button', { name: 'Review opening holds' }).click()
  await expect(panel(page).getByRole('listitem')).toHaveCount(3)
  await expect(reservation(page)).toContainText('Legacy project 52')
}

async function prepare(page: Page, link: boolean) {
  const action = link ? 'Link opening hold' : 'Unlink opening hold'
  await reservation(page).getByRole('button', { name: action, exact: true }).click()
  const dialog = page.getByRole('dialog', { name: action, exact: true })
  const confirm = dialog.getByRole('button', { name: link ? 'Confirm link' : 'Confirm unlink' })
  await dialog.getByLabel('Confirm legacy project number').fill('51')
  await dialog.getByLabel('Confirm bin code').fill('A-01')
  await dialog.getByLabel('Reason').fill(link ? 'Matched the project worksheet' : 'Correcting an association')
  const check = dialog.getByRole('checkbox')
  await check.check()
  await expect(confirm).toBeDisabled()
  await dialog.getByLabel('Confirm legacy project number').fill('52')
  await expect(check).not.toBeChecked()
  await check.check()
  await expect(confirm).toBeEnabled()
  return confirm
}

test('associate a protected opening reservation, recover lost confirmation and correct the link without releasing stock', async ({ page }, info) => {
  await page.goto('/#projects')
  await signIn(page)
  await show(page)
  await expect(details(page)).toContainText('3 missing')
  const link = await prepare(page, true)
  // Simulate the normal workspace poll while a keyboard user finishes a reason.
  let resume!: () => void
  const held = new Promise<void>(resolve => { resume = resolve })
  const polling = (url: URL) => url.pathname.endsWith('/opening-holds')
  await page.route(polling, async route => {
    await held
    await route.continue()
  }, { times: 1 })
  const reason = page.getByRole('dialog').getByLabel('Reason')
  await reason.focus()
  const rechecking = page.waitForRequest(req => polling(new URL(req.url())))
  try {
    await page.locator('button').filter({ hasText: /^Refresh$/ }).evaluate(button => (button as HTMLButtonElement).click())
    await rechecking
    await expect(link).toBeDisabled()
    await expect(reason).toBeFocused()
    await page.keyboard.press('End')
    await page.keyboard.type(' and number')
    await expect(reason).toHaveValue('Matched the project worksheet and number')
  } finally { resume() }
  await expect(reason).toBeFocused()
  await expect(link).toBeDisabled()
  await page.getByRole('dialog').getByRole('checkbox').check()
  await expect(link).toBeEnabled()
  await audit(page)
  await page.getByRole('dialog').screenshot({ path: info.outputPath('confirm-opening-link.png') })
  await page.route(write, async route => {
    const response = await route.fetch()
    expect(response.status(), await response.text()).toBe(200)
    await response.dispose()
    await route.abort('connectionreset')
  }, { times: 1 })
  const sending = page.waitForRequest(req => new URL(req.url()).pathname === write)
  await link.click()
  const command = (await sending).postDataJSON()
  expect(command).toMatchObject({ confirmedProjectNumber: '52', quantity: 2, action: 'link', expectedRevision: 0 })
  const pending = page.getByRole('region', { name: 'Pending confirmations', exact: true })
  const retry = pending.getByRole('button', { name: 'Retry command', exact: true })
  await expect(pending).toContainText(command.commandId)
  await page.reload()
  await expect(pending).toContainText(command.commandId)
  await page.route(write, route => {
    expect(route.request().postDataJSON()).toEqual(command)
    return route.fulfill({ status: 413, json: { code: 'request_too_large', message: 'Retry exceeds limit', correlationId: randomUUID() } })
  }, { times: 2 })
  const proof = '/api/v1/build-projects/' + command.projectId + '/opening-links/' + command.commandId
  await page.route(proof, async route => {
    const response = await route.fetch()
    const json = await response.json()
    json.command.confirmedProjectNumber = '51'
    await route.fulfill({ response, json })
    await response.dispose()
  }, { times: 1 })
  await retry.click()
  await expect(page.getByText(/Reconnect to verify the original command/)).toBeVisible()
  await expect(pending).toContainText(command.commandId)
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await retry.click()
  await expect(pending).toHaveCount(0)
  await show(page)
  await expect(reservation(page)).toContainText('Linked to Training tower')
  await reservation(page).locator('summary').click()
  await expect(reservation(page)).toContainText('Matched the project worksheet and number')
  await expect(details(page)).toContainText('2 linked opening pieces')
  await expect(details(page)).toContainText('3 missing')
  await panel(page).screenshot({ path: info.outputPath('linked-opening-holds.png') })
  await details(page).getByRole('button', { name: 'Pick by bin' }).click()
  await expect(details(page).getByRole('region', { name: 'Linked opening holds' })).toContainText('unavailable for checkout')
  await details(page).getByRole('button', { name: 'Show requirements' }).click()
  await details(page).getByRole('button', { name: 'Review wanted list' }).click()
  const list = page.getByRole('region', { name: 'Wanted list', exact: true })
  await expect(list).toContainText('3 required · 0 available · 3 missing')
  await list.getByRole('button', { name: 'Close list' }).click()
  await page.setViewportSize({ width: 320, height: 780 })
  await details(page).getByRole('button', { name: 'Review opening holds' }).click()
  await audit(page)
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  const unlink = await prepare(page, false)
  await unlink.click()
  await expect(reservation(page).getByRole('button', { name: 'Link opening hold', exact: true })).toBeEnabled()
  await expect(panel(page)).toContainText('Opening hold unlinked')
  await expect(reservation(page)).toContainText('2 protected')
  await expect(details(page)).not.toContainText('2 linked opening pieces')
  await expect(details(page)).toContainText('3 missing')
})
