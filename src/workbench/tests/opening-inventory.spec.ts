import { expect, type Page } from '@playwright/test'
import { test } from './trusted'
import { audit, signIn, stock } from './bin-fixture'
import type { StockPage } from '../src/api'

const register = (page: Page) => page.getByRole('region', { name: 'Stock register' })
const preview = (page: Page) => register(page).getByRole('button', { name: 'Preview recount' })
const positions = (page: Page) => page.getByRole('table', { name: 'Stock positions' })
const results = (page: Page) => positions(page).locator('tbody tr')
const endpoint = (url: URL) => url.pathname.endsWith('/inventory/positions')

async function find(page: Page, term: string) {
  const box = page.getByRole('searchbox', { name: 'Search stock positions' })
  await box.fill(term)
  await box.press('Enter')
}

async function totals(page: Page, count: number, units: number) {
  const group = page.getByRole('group', { name: 'Matching inventory totals' })
  await expect(group.locator('strong')).toHaveText([String(count), String(units)])
  await expect(results(page)).toHaveCount(count)
}

test('search receipts and opening positions together and inspect custody on a narrow screen', async ({ page }, info) => {
  await page.goto('/#inventory')
  const read = page.waitForResponse(r => endpoint(new URL(r.url())) && r.ok())
  await signIn(page)
  const response = await read
  expect(new URL(response.url()).searchParams.get('opening')).toBe('true')
  expect(response.request().headers()['x-workspace-id']).toBeTruthy()
  await totals(page, 4, 7)
  const order = await results(page).evaluateAll(rows => rows.map(row =>
    row.getAttribute('data-opening-position') ?? row.querySelector('[data-position]')?.getAttribute('data-position')))
  expect(new Set(order).size).toBe(4)
  expect(order).toEqual([...order].sort())
  await expect(positions(page).getByRole('checkbox')).toHaveCount(4)
  const reviews = register(page).getByRole('checkbox', { name: 'Finished items awaiting review' })
  await reviews.check()
  await expect(register(page)).toContainText('No finished items awaiting review match this search.')
  await expect(positions(page)).toHaveCount(0)
  await expect(preview(page)).toHaveCount(0)
  await reviews.uncheck()
  await totals(page, 4, 7)
  await expect(preview(page)).toBeEnabled()
  const admitted = results(page).filter({ hasText: 'Opening stock' })
  await expect(admitted).toHaveCount(3)
  await expect(admitted.getByRole('checkbox')).toHaveCount(3)
  await expect(admitted.getByRole('button', { name: 'Count opening stock' })).toHaveCount(3)
  const held = admitted.filter({ hasText: '1 on build hold' })
  await expect(held).toContainText('Listing 999')
  await expect(held).toContainText('2 in bin')
  await expect(held).toContainText('1 reserved in bin')
  await expect(held).toContainText('0 unclaimed')
  await held.locator('summary').click()
  await expect(held).toContainText(/Declared unit cost\s*USD\s*0\.001/)
  await expect(held).toContainText('0 in totes or parcels')
  await expect(held).toContainText('0 shipped')
  await page.screenshot({ path: info.outputPath('inventory-mixed-wide.png'), fullPage: true })
  await audit(page)
  await page.setViewportSize({ width: 320, height: 800 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({ path: info.outputPath('inventory-mixed-narrow.png'), fullPage: true })
  await audit(page)
  await find(page, '999')
  await totals(page, 2, 3)
  await expect(positions(page).getByRole('checkbox')).toHaveCount(2)
  await find(page, 'shelf.back')
  await totals(page, 1, 1)
  await expect(positions(page)).toContainText('A-02')
  await find(page, 'Training plate')
  await totals(page, 4, 7)
  await register(page).getByRole('combobox', { name: 'Bin', exact: true }).selectOption({ label: 'A-01 · Fictional Add Part bin A-01' })
  await totals(page, 3, 6)
  const link = held.getByRole('link', { name: 'Inspect bin A-01' })
  if (!await link.isVisible()) await held.locator('summary').click()
  await link.click()
  await expect(stock(page).getByRole('region', { name: 'Opening stock' })).toContainText('Listing 999')
  await expect(stock(page)).toContainText('Independent test receipt')
})

test('a receipt-only text match allows either scope and a failed mixed preview cannot queue', async ({ page }) => {
  await page.goto('/#inventory')
  await signIn(page)
  await find(page, 'Independent test receipt')
  await totals(page, 1, 2)
  await expect(preview(page)).toBeEnabled()
  const row = positions(page)
  await row.getByRole('checkbox').check()
  const placement = await row.locator('[data-position]').getAttribute('data-position')
  // Exercise the dialog without saving a preview in the read-only browser sample.
  const previews = '**/api/v1/inventory/recounts/previews'
  await page.route(previews, route => route.abort('connectionreset'))
  const request = page.waitForRequest(previews)
  await preview(page).click()
  expect((await request).postDataJSON()).toMatchObject({ scope: 'selected', positionIds: [placement], includeOpening: true })
  const dialog = page.getByRole('dialog', { name: 'Preview recount' })
  const scope = dialog.getByLabel('Action scope')
  await expect(scope).toHaveValue('selected')
  await expect(scope.locator('option[value=matching]')).toBeEnabled()
  await expect(dialog.getByRole('button', { name: 'Queue recount' })).toBeDisabled()
  await dialog.getByRole('button', { name: 'Cancel' }).click()
  await register(page).getByRole('button', { name: 'Clear selection' }).click()
  await expect(preview(page)).toBeEnabled()
})

test('exact pasted position IDs keep an emptied opening row inspectable', async ({ page }) => {
  await page.goto('/#inventory')
  await signIn(page)
  await totals(page, 4, 7)
  const id = (await results(page).filter({ hasText: 'A-02' }).getAttribute('data-opening-position'))!
  // The pick exercise checks the server after real custody changes. Exercise
  // the client with the same zero balance without writing to this sample.
  await page.route(endpoint, async route => {
    const response = await route.fetch()
    const body: StockPage = await response.json()
    const block = body.opening!
    const [row] = block.rows
    if (row) {
      row.customerQuantity = row.openQuantity
      row.unclaimedQuantity = row.binQuantity = block.matchingUnits = body.matchingUnits = 0
    }
    await route.fulfill({ json: body })
    await response.dispose()
  })
  for (const term of [id, id.replaceAll('-', '').toUpperCase(), '{' + id + '}', '(' + id + ')']) {
    const fresh = page.waitForResponse(r => endpoint(new URL(r.url())) && new URL(r.url()).searchParams.get('q') === term)
    await find(page, term)
    await fresh
    await totals(page, 1, 0)
    await expect(results(page)).toHaveAttribute('data-opening-position', id)
    await expect(preview(page)).toBeDisabled()
  }
})

test('incomplete opening pages and wrong thousandths cannot produce usable totals', async ({ page }) => {
  await page.goto('/#inventory')
  await signIn(page)
  await totals(page, 4, 7)
  for (const fault of ['missing', 'amount']) {
    await page.route(endpoint, async route => {
      const response = await route.fetch()
      const body: StockPage = await response.json()
      const opening = body.opening!
      if (fault === 'missing') opening.rows.pop()
      else opening.rows[0].remainingItemCost = '0.000'
      await route.fulfill({ json: body })
      await response.dispose()
    }, { times: 1 })
    await find(page, 'Fiction-1')
    await expect(register(page)).toContainText('Stock totals are unavailable.')
    await expect(positions(page)).toHaveCount(0)
    await expect(preview(page)).toBeDisabled()
    await find(page, '')
    await totals(page, 4, 7)
  }
})

test('an opening lookup explains project shortages without crediting claimed or listed pieces', async ({ page }, info) => {
  await page.goto('/#projects')
  await signIn(page)
  await page.getByRole('button', { name: 'Open Training tower', exact: true }).click()
  const sheet = page.getByRole('region', { name: 'Project details' })
  const opening = sheet.getByRole('region', { name: /^Opening stock for Fiction-1/ })
  const matches = (url: URL) => url.pathname.endsWith('/opening-stock')
  const check = sheet.getByRole('button', { name: 'Check opening stock' })
  const assertWanted = async () => {
    await sheet.getByRole('button', { name: 'Review wanted list', exact: true }).click()
    const list = page.getByRole('region', { name: 'Wanted list', exact: true })
    await expect(list).toContainText('9 required · 2 available · 7 missing')
    await list.getByRole('button', { name: 'Close list' }).click()
  }
  await expect(sheet).toContainText('7 missing')
  await assertWanted()
  await expect(opening).toHaveCount(0)
  const response = page.waitForResponse(r => matches(new URL(r.url())) && r.ok())
  await check.click()
  const result = await response
  expect(result.request().headers()['x-workspace-id']).toBeTruthy()
  expect(result.request().method()).toBe('GET')
  await expect(opening).toContainText('Positions 1–3 of 3')
  await expect(opening.getByRole('link', { name: 'A-01' })).toHaveCount(2)
  await expect(opening.getByRole('link', { name: 'A-02' })).toHaveCount(1)
  await expect(opening).toContainText('1 held for builds')
  await expect(opening).toContainText('1 reserved for customers')
  await expect(opening).toContainText('may still be listed for sale')
  await opening.screenshot({ path: info.outputPath('project-opening.png') })
  // Background project reads must retire old quantities without losing a keyboard user.
  let resume!: () => void
  const held = new Promise<void>(resolve => { resume = resolve })
  await page.route(matches, async route => {
    await held
    await route.continue()
  }, { times: 1 })
  const refreshed = page.waitForRequest(r => matches(new URL(r.url())))
  await opening.getByRole('link', { name: 'A-02' }).focus()
  try {
    await page.getByRole('button', { name: 'Refresh', exact: true }).evaluate(button => (button as HTMLButtonElement).click())
    await refreshed
    await expect(opening.getByRole('listitem')).toHaveCount(0)
    await expect(opening).toBeFocused()
  } finally { resume() }
  await expect(opening.getByRole('listitem')).toHaveCount(3)
  await expect(opening.getByRole('link', { name: 'A-02' })).toBeFocused()
  await page.setViewportSize({ width: 320, height: 780 })
  await audit(page)
  await expect(opening).toBeVisible()
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  await opening.screenshot({ path: info.outputPath('project-opening-narrow.png') })

  // A valid response for the wrong color must not replace an exact match or masquerade as an empty bin.
  await page.route(matches, async route => {
    const original = await route.fetch()
    const json = await original.json()
    json.rows[0].position.colorId = 22
    await route.fulfill({ response: original, json })
  }, { times: 1 })
  await opening.getByRole('button', { name: 'Refresh opening stock' }).click()
  await expect(opening).toBeFocused()
  await expect(opening.getByRole('alert')).toContainText('could not be verified')
  await expect(opening.getByRole('listitem')).toHaveCount(0)
  await opening.getByRole('button', { name: 'Retry opening stock' }).click()
  await expect(opening.getByRole('listitem')).toHaveCount(3)
  await sheet.getByRole('button', { name: 'Hide opening stock' }).click()
  await assertWanted()
})
