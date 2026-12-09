import { expect, type Locator, type Page } from '@playwright/test'
import { audit, signIn } from './bin-fixture'
import { test } from './trusted'

const orderId = '71049'
const lotId = '41491'
const demandPath = '/api/v1/marketplace/orders/' + orderId + '/customer-demand'
const releasePath = '/api/v1/marketplace/customer-demand/release-hold'
const field = (region: Locator, name: string) => region.locator('dl > div').filter({
  has: region.page().getByText(name, { exact: true })
}).locator('dd')
const buyer = (page: Page) => page.getByRole('region', { name: 'Buyer demand for lot ' + lotId })
const project = (page: Page, name: string) => buyer(page).getByRole('listitem').filter({ has: page.getByText(name, { exact: true }) })
const confirm = (page: Page) => page.getByRole('button', { name: 'Confirm release for buyer demand' })

test('reserves current buyer demand and releases only the chosen project hold', async ({ page }, testInfo) => {
  test.setTimeout(150_000)
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  const reads: string[] = []
  page.on('request', request => { if (new URL(request.url()).pathname === demandPath) reads.push(request.url()) })
  await page.goto('/#order-discovery/' + orderId + '/customer-demand')
  await expect(page.getByRole('heading', { name: 'Operator sign-in' })).toBeVisible()
  expect(reads).toEqual([])
  await signIn(page)
  await page.getByRole('link', { name: 'Back to order ' + orderId }).click()
  const open = page.getByRole('link', { name: 'Customer demand and reservations' })
  await open.focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('heading', { level: 1, name: 'Customer demand for order ' + orderId })).toBeFocused()

  const line = buyer(page)
  await expect(field(line, 'Required by buyer')).toHaveText('3')
  const intake = field(line, 'Original intake event ID')
  await expect(intake).toHaveText(/^[a-f\d-]{36}$/)
  const intakeId = await intake.textContent()
  await expect(field(line, 'Current demand event ID')).toHaveText(intakeId!)
  await expect(field(line, 'Reserved for this line')).toHaveText('2')
  await expect(field(line, 'Buyer shortfall')).toHaveText('1')
  await expect(field(line, 'Physical on hand')).toHaveText('6')
  await expect(line.getByText('5 observed · 6 currently on hand in the ledger')).toBeVisible()
  await expect(project(page, 'Bridge model')).toContainText('3 held')
  await expect(project(page, 'Tower model')).toContainText('1 held')
  await audit(page)
  await page.screenshot({ path: testInfo.outputPath('customer-demand-desktop.png'), fullPage: true })

  const demandUrl = page.url()
  await field(line, 'Delivery ID').getByRole('link').click()
  await expect(page.getByText('Reserved for buyers', { exact: true }).locator('+ dd')).toHaveText('2')
  await expect(page.getByText('Held for builds', { exact: true }).locator('+ dd')).toHaveText('4')
  await page.goBack()
  await line.getByRole('link', { name: 'View latest witnessed count in DEMAND-49' }).click()
  const witness = page.getByRole('dialog', { name: 'Count receipt' })
  await witness.getByText('Review stock adjustment', { exact: true }).click()
  const adjustment = witness.getByRole('region', { name: 'Stock adjustment review' })
  await expect(adjustment.getByText('Reserved for buyers', { exact: true }).locator('+ dd')).toHaveText('2')
  await expect(adjustment).toContainText('Buyer and build reservations exceed the proposed stock by 1')
  await expect(adjustment.getByRole('link', { name: 'Choose reductions and post stock loss' })).toHaveCount(0)
  await page.goBack()
  await page.getByRole('link', { name: 'View build holds in DEMAND-49' }).click()
  const holds = page.getByRole('dialog', { name: 'Build holds' })
  await expect(holds.getByRole('button', { name: 'Create build hold' })).toBeDisabled()
  await expect(holds.getByRole('button', { name: /Release pieces from Bridge model/ })).toBeDisabled()
  await expect(holds.getByText('Reserved for buyers', { exact: true }).locator('+ dd')).toHaveText('2')
  await expect(holds.getByRole('region', { name: 'Shortage evidence' })).toContainText('1 missing')
  await page.goBack()
  await expect(line).toBeVisible()

  const competing = await page.context().newPage()
  const bodies: Record<string, unknown>[] = []
  let releaseId: string | undefined
  page.on('request', request => { if (new URL(request.url()).pathname === releasePath) bodies.push(request.postDataJSON()) })
  try {
    await competing.goto(demandUrl)
    for (const tab of [competing, page]) {
      await tab.bringToFront()
      await project(tab, 'Bridge model').getByRole('button').click()
      await expect(tab.getByRole('heading', { name: 'Release pieces from Bridge model' })).toBeFocused()
      await tab.getByLabel('Quantity to release').fill('4')
      await tab.getByLabel('Reason for release').fill('Release two bridge pieces against the latest witnessed count.')
      await expect(confirm(tab)).toBeDisabled()
      await tab.getByLabel('Quantity to release').fill('1')
      await expect(confirm(tab)).toBeDisabled()
      await tab.getByLabel('Quantity to release').fill('2')
      await expect(confirm(tab)).toBeEnabled()
    }
    await page.route(url => url.pathname === releasePath, async route => {
      const response = await route.fetch()
      try {
        expect(response.ok()).toBe(true)
        releaseId = (await response.json()).entityId
        await route.abort('connectionreset')
      }
      finally { await response.dispose() }
    }, { times: 1 })
    await confirm(page).click()
    await expect(page.getByRole('alert').filter({ hasText: 'Command confirmation is pending.' })).toBeVisible()
    await page.reload()
    const pending = page.getByRole('region', { name: 'Pending confirmations' })
    await expect(pending).toContainText('for order ' + orderId + ' lot ' + lotId)
    await pending.getByRole('button', { name: 'Retry command' }).click()
    await expect(pending).toHaveCount(0)
    expect(bodies).toHaveLength(2)
    expect(bodies[1]).toEqual(bodies[0])

    await competing.bringToFront()
    const rejected = competing.waitForResponse(response => new URL(response.url()).pathname === releasePath)
    await confirm(competing).click()
    expect((await rejected).status()).toBe(409)
    await expect(competing.getByRole('alert')).toBeVisible()
    await expect(competing.getByRole('region', { name: 'Pending confirmations' })).toHaveCount(0)
  } finally { await competing.close() }

  await page.reload()
  await page.setViewportSize({ width: 320, height: 740 })
  await expect(field(line, 'Reserved for this line')).toHaveText('3')
  await expect(field(line, 'Buyer shortfall')).toHaveText('0')
  await expect(field(line, 'Physical on hand')).toHaveText('6')
  await expect(line.getByText('5 observed · 6 currently on hand in the ledger')).toBeVisible()
  await expect(project(page, 'Bridge model')).toContainText('1 held')
  await expect(project(page, 'Tower model')).toContainText('1 held')
  const release = line.getByRole('region', { name: 'Latest hold release for this buyer' })
  await expect(field(release, 'Released from project')).toHaveText('2')
  await expect(field(release, 'Allocated to buyer')).toHaveText('1')
  await expect(field(release, 'Release command ID')).toHaveText(String(bodies[0].commandId))
  await expect(field(release, 'Hold ID')).toHaveText(String(bodies[0].holdId))
  await expect(field(release, 'Hold release receipt ID')).toHaveText(releaseId!)
  await expect(intake).toHaveText(intakeId!)
  const allocation = field(release, 'Buyer allocation event ID')
  await expect(allocation).toHaveText(/^[a-f\d-]{36}$/)
  expect(await allocation.textContent()).not.toBe(intakeId)
  await expect(field(line, 'Current demand event ID')).toHaveText((await allocation.textContent())!)
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  await audit(page)
  await page.screenshot({ path: testInfo.outputPath('customer-demand-mobile.png'), fullPage: true })
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByRole('heading', { name: 'Operator sign-in' })).toBeVisible()
  await expect(line).toHaveCount(0)
  expect(errors).toEqual([])
})
