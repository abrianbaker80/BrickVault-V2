import { expect } from '@playwright/test'
import { audit, signIn } from './bin-fixture'
import { test } from './trusted'

const apiPath = '/api/v1/marketplace/order-discovery'
const discovery = (url: URL) => url.pathname === apiPath

test('shows both sweeps and preserves the earlier filing evidence through a newer outage', async ({ page }, testInfo) => {
  const methods: string[] = []
  page.on('request', request => {
    if (discovery(new URL(request.url()))) methods.push(request.method())
  })
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Operator sign-in' })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Order discovery', exact: true })).toHaveCount(0)
  await signIn(page)
  const link = page.getByRole('link', { name: 'Order discovery', exact: true })
  await link.focus()
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/#order-discovery$/)
  await expect(page.getByRole('heading', { name: 'Order discovery', exact: true })).toBeFocused()
  await expect(link).toHaveAttribute('aria-current', 'page')

  const complete = page.getByRole('region', { name: 'Latest complete sweep' })
  const attempt = page.getByRole('region', { name: 'Latest attempt' })
  await expect(complete.getByText('Complete', { exact: true })).toBeVisible()
  await expect(complete.getByText('1 order read', { exact: true })).toHaveCount(2)
  await expect(complete.locator('time[datetime]')).toHaveCount(4)
  await expect(attempt.getByText('Incomplete', { exact: true })).toBeVisible()
  await expect(attempt.getByText('1 order read', { exact: true })).toBeVisible()
  await expect(attempt.getByText('Read failed · Order count unknown', { exact: true })).toBeVisible()
  expect(Date.parse((await attempt.locator('time').first().getAttribute('datetime'))!))
    .toBeGreaterThanOrEqual(Date.parse((await complete.locator('time').nth(1).getAttribute('datetime'))!))

  const table = page.getByRole('table', { name: 'Discovered order IDs' })
  const admission = page.getByRole('region', {name: 'Order intake and request budget'})
  await admission.getByText('Request allowance', {exact:true}).click()
  await expect(admission).toContainText('Reserved for orders')
  await expect(admission).toContainText('Oldest awaiting since')
  await expect(table.getByRole('columnheader', { name: 'Filing at last sighting' })).toBeVisible()
  await expect(table.getByRole('rowheader')).toHaveText(['71003', '71002', '71001'])
  const row = (id: string) => table.getByRole('row').filter({ has: page.getByRole('rowheader', { name: id, exact: true }) })
  await expect(row('71003').getByRole('cell', { name: 'Unfiled', exact: true })).toBeVisible()
  await expect(row('71002').getByRole('cell', { name: 'Filed', exact: true })).toBeVisible()
  await expect(row('71001').getByRole('cell', { name: 'Unfiled', exact: true })).toBeVisible()
  await expect(row('71001').locator('time')).toHaveAttribute('datetime', (await complete.locator('time').nth(2).getAttribute('datetime'))!)
  expect(Date.parse((await row('71003').locator('time').getAttribute('datetime'))!))
    .toBeGreaterThan(Date.parse((await row('71001').locator('time').getAttribute('datetime'))!))
  await audit(page)
  await page.screenshot({ path: testInfo.outputPath('discovery-desktop.png'), fullPage: true })

  await page.setViewportSize({ width: 320, height: 740 })
  await page.reload()
  await expect(row('71001')).toBeVisible()
  await expect(attempt.getByText('Read failed · Order count unknown')).toBeVisible()
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  await audit(page)
  await page.screenshot({ path: testInfo.outputPath('discovery-mobile.png'), fullPage: true })

  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByRole('heading', { name: 'Operator sign-in' })).toBeVisible()
  await expect(table).toHaveCount(0)
  expect(methods.length).toBeGreaterThanOrEqual(2)
  expect(new Set(methods)).toEqual(new Set(['GET']))
})

test('uses real decimal keyset cursors and moves focus after paging', async ({ page }) => {
  // Use real gateway pages with a smaller page size so the three seed orders exercise all boundaries.
  await page.route(discovery, async route => {
    const url = new URL(route.request().url())
    url.searchParams.set('limit', '1')
    const response = await route.fetch({ url: url.href })
    try { await route.fulfill({ response }) }
    finally { await response.dispose() }
  })
  await page.goto('/#order-discovery')
  await signIn(page)
  await page.setViewportSize({ width: 320, height: 740 })
  const next = page.getByRole('button', { name: 'Next page' })
  const previous = page.getByRole('button', { name: 'Previous page' })
  const heading = page.getByRole('heading', { name: 'Discovered order IDs' })
  const row = page.getByRole('rowheader')
  await expect(row).toHaveText('71003')
  await expect(previous).toHaveCount(0)
  await next.focus()
  const second = page.waitForRequest(request => {
    const url = new URL(request.url())
    return discovery(url) && url.searchParams.get('before') === '71003'
  })
  await page.keyboard.press('Enter')
  await second
  await expect(row).toHaveText('71002')
  await expect(heading).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(page.getByRole('combobox', { name: 'Order contents' })).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(row.getByRole('link', { name: '71002' })).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(previous).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(next).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(row).toHaveText('71001')
  await expect(next).toHaveCount(0)
  await previous.click()
  await expect(row).toHaveText('71002')
  await previous.click()
  await expect(row).toHaveText('71003')
  await expect(previous).toHaveCount(0)
})

test('separates loading, a failed read, and a verified empty history', async ({ page }) => {
  let release!: () => void
  const pending = new Promise<void>(resolve => { release = resolve })
  let failed = true
  await page.route(discovery, async route => {
    if (failed) {
      await pending
      await route.fulfill({ status: 503, body: '' })
    } else {
      await route.fulfill({ json: { source: 'bricklink-simulator', latestComplete: null, latestAttempt: null, orders: [], nextBefore: null } })
    }
  })
  await page.goto('/#order-discovery')
  await signIn(page)
  try {
    await expect(page.getByText('Loading order discovery…')).toBeVisible()
    await expect(page.getByText('No order IDs have been recorded.')).toHaveCount(0)
  } finally { release() }
  await expect(page.getByRole('alert').filter({ hasText: 'Could not read order discovery.' })).toBeVisible()
  await expect(page.getByText('No order IDs have been recorded.')).toHaveCount(0)
  failed = false
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(page.getByText('No complete sweep recorded.')).toBeVisible()
  await expect(page.getByText('No attempts recorded.')).toBeVisible()
  await expect(page.getByText('No order IDs have been recorded.')).toBeVisible()
})
