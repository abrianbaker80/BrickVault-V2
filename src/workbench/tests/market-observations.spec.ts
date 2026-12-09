import { expect } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { test } from './trusted'
import { audit, signIn } from './bin-fixture'
import type { InventoryObservationPage, InventorySweepDetail } from '../src/api'

const apiPath = '/api/v1/marketplace/observations'
const boxed = 'Used set with original box and printed manual.'
const unboxed = 'Used set without box or printed manual.'

test('keeps the latest complete lot evidence separate from a newer partial attempt', async ({ page }, testInfo) => {
  const reads: string[] = []
  page.on('request', request => {
    if (new URL(request.url()).pathname.startsWith(apiPath)) reads.push(request.method())
  })
  await page.goto('/')
  await signIn(page)
  await page.getByRole('link', { name: 'BrickLink inventory', exact: true }).click()
  await expect(page.getByText(/simulated BrickLink store/)).toBeVisible()
  const latest = page.getByRole('complementary', { name: 'Latest attempt status' })
  await expect(latest).toContainText('Latest attempt incomplete')
  await expect(latest).toContainText('Stockroom A · Read failed · quantity unknown')
  const complete = page.getByRole('region', { name: 'Latest complete sweep' })
  const lots = complete.getByRole('list', { name: 'Observed lots' }).getByRole('listitem')
  await expect(lots).toHaveCount(2)
  const first = lots.filter({ hasText: 'Lot 41001' })
  const second = lots.filter({ hasText: 'Lot 41002' })
  for (const lot of [first, second]) await expect(lot).toContainText('LAB-TRAIN')
  await expect(first.getByText(boxed, { exact: true })).toBeVisible()
  await expect(first).toContainText('Quantity 3')
  await expect(first).toContainText('Observed listing price USD 19.5000')
  await expect(first).toContainText('Available')
  await expect(second.getByText(unboxed, { exact: true })).toBeVisible()
  await expect(second).toContainText('Quantity 2')
  await expect(second).toContainText('Stockroom A')
  await expect(complete.locator('time[datetime]')).toHaveCount(3)
  await audit(page)
  await page.screenshot({ path: testInfo.outputPath('complete-desktop.png'), fullPage: true })

  await page.setViewportSize({ width: 320, height: 740 })
  const latestLink = latest.getByRole('link', { name: 'View latest attempt' })
  await latestLink.focus()
  await page.keyboard.press('Enter')
  const selected = page.getByRole('region', { name: 'Selected sweep' })
  await expect(selected.getByRole('heading', { name: 'Selected sweep' })).toBeFocused()
  const partialLots = selected.getByRole('list', { name: 'Observed lots' }).getByRole('listitem')
  await expect(partialLots).toHaveCount(1)
  await expect(partialLots).toContainText('Lot 41001')
  await expect(partialLots).toContainText('Quantity 1')
  await expect(selected).toContainText('Read failed · quantity unknown')
  await expect(selected.getByText(boxed, { exact: true })).toBeVisible()
  await page.reload()
  await expect(partialLots).toHaveCount(1)
  await expect(page.getByRole('region', { name: 'Sweep history' }).locator('a[aria-current]')).toContainText('Incomplete')
  await expect(page.getByText(unboxed, { exact: true })).toHaveCount(0)
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  await audit(page)
  await page.screenshot({ path: testInfo.outputPath('partial-mobile.png'), fullPage: true })
  await selected.getByRole('link', { name: 'View latest complete sweep' }).click()
  await expect(lots).toHaveCount(2)
  expect(reads.length).toBeGreaterThan(1)
  expect(new Set(reads)).toEqual(new Set(['GET']))
})

test('separates failed, empty and loading history reads', async ({ page }) => {
  let release!: () => void
  const pending = new Promise<void>(resolve => { release = resolve })
  let mode = 'loading'
  await page.route('**' + apiPath, async route => {
    if (mode === 'loading') await pending
    if (mode === 'failed') await route.fulfill({ status: 503, body: '' })
    else await route.fulfill({ json: { source: 'bricklink-simulator', latestComplete: null, attempts: [], nextBefore: null } })
  })
  await page.goto('/#observations')
  await signIn(page)
  try {
    await expect(page.getByText('Loading sweep history…')).toBeVisible()
    await expect(page.getByText('No sweeps recorded.')).toHaveCount(0)
  } finally {
    mode = 'failed'
    release()
  }
  await expect(page.getByRole('alert')).toContainText('Could not verify the sweep history')
  await expect(page.getByText('No sweeps recorded.')).toHaveCount(0)
  mode = 'empty'
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(page.getByText('No sweeps recorded.')).toBeVisible()
})

test('rejects a detail with a missing observed lot and clears stale rows on selection', async ({ page }) => {
  await page.goto('/#observations')
  await signIn(page)
  const response = await page.request.get(apiPath)
  expect(response.ok()).toBeTruthy()
  const index = await response.json() as InventoryObservationPage
  const complete = index.latestComplete!
  const selected = index.attempts[0]
  expect(selected.status).toBe('incomplete')
  const detailResponse = await page.request.get(apiPath + '/' + selected.id)
  expect(detailResponse.ok()).toBeTruthy()
  const detail = await detailResponse.json() as InventorySweepDetail
  expect(detail.lots).toHaveLength(1)
  const lots = page.getByRole('list', { name: 'Observed lots' })
  await expect(lots).toContainText(unboxed)
  await page.route('**' + apiPath + '/' + selected.id, route => route.fulfill({ json: { ...detail, lots: [] } }))
  await page.getByRole('region', { name: 'Sweep history' }).locator('a[href="#observations/' + selected.id + '"]').click()
  await expect(page.getByRole('alert')).toContainText('Could not verify the observed lots')
  await expect(lots).toHaveCount(0)
  await expect(page.getByText(/No lots were recorded|contained no lots/)).toHaveCount(0)
  await page.getByRole('region', { name: 'Sweep history' }).locator('a[href="#observations/' + complete.id + '"]').click()
  await expect(lots).toContainText(unboxed)
})

test('shows an unknown price for observations recorded before listing prices were stored', async ({ page }) => {
  await page.route('**' + apiPath + '/*', async route => {
    const response = await route.fetch()
    try {
      const detail = await response.json() as InventorySweepDetail
      for (const lot of detail.lots) delete lot.unitPrice
      await route.fulfill({ json: detail })
    } finally { await response.dispose() }
  })
  await page.goto('/#observations')
  await signIn(page)
  const lots = page.getByRole('list', { name: 'Observed lots' }).getByRole('listitem')
  await expect(lots).toHaveCount(2)
  await expect(lots.first()).toContainText('Observed listing price unknown')
  await expect(lots.last()).toContainText('Observed listing price unknown')
})

test('opens older history while preserving the latest complete sweep', async ({ page }) => {
  await page.goto('/#observations')
  await signIn(page)
  const response = await page.request.get(apiPath)
  expect(response.ok()).toBeTruthy()
  const data = await response.json() as InventoryObservationPage
  const [latest] = data.attempts
  const previous = { ...data.latestComplete!, id: randomUUID() }
  const older = { ...previous, id: randomUUID() }
  await page.route('**' + apiPath, route => route.fulfill({ json: { ...data, attempts: [latest, previous], nextBefore: previous.id } }))
  await page.route('**' + apiPath + '?before=' + previous.id, route => route.fulfill({ json: { ...data, attempts: [older], nextBefore: null } }))
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  const history = page.getByRole('region', { name: 'Sweep history' })
  await history.getByRole('button', { name: 'Older attempts' }).click()
  await expect(history.getByRole('heading', { name: 'Sweep history' })).toBeFocused()
  await expect(history.getByRole('link')).toHaveCount(1)
  await expect(history.getByRole('link')).toHaveAttribute('href', '#observations/' + older.id)
  await expect(page.getByRole('region', { name: 'Latest complete sweep' })).toContainText(unboxed)
  await history.getByRole('button', { name: 'Newer attempts' }).click()
  await expect(history.getByRole('link')).toHaveCount(2)
})
