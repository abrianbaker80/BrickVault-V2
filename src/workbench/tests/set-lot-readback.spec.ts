import { expect } from '@playwright/test'
import { audit, signIn } from './bin-fixture'
import { test } from './trusted'
import type { InventoryObservationPage } from '../src/api'

test('follows four set lots from a partial read through a sale, a consolidation and the original receipt', async ({ page }, testInfo) => {
  const methods: string[] = []
  page.on('request', request => {
    if (new URL(request.url()).pathname.endsWith('/lot-readback')) methods.push(request.method())
  })
  await page.goto('/#observations')
  await signIn(page)
  const panel = page.getByRole('region', { name: 'Bound lot comparison' })
  const lot = (id: number) => panel.getByRole('article', { name: 'Bound lot ' + id, exact: true })
  await expect(panel.getByText('Needs verification', { exact: true })).toHaveCount(4)
  await expect(lot(41564)).toContainText('No box · Instructions included')
  await expect(lot(41563)).toContainText('Box included · No instructions')
  await lot(41563).locator('summary').click()
  await expect(lot(41563)).toContainText('Observed quantity 8')
  await expect(lot(41563)).toContainText('The buyer-visible description changed.')
  await lot(41564).locator('summary').focus()
  await page.keyboard.press('Enter')
  await expect(lot(41564)).toContainText('Quantity, price and description unknown for this sweep.')
  const indexResponse = await page.request.get('/api/v1/marketplace/observations')
  expect(indexResponse.ok()).toBe(true)
  const index = await indexResponse.json() as InventoryObservationPage
  const [, consolidated, drift, sale, baseline] = index.attempts
  const history = page.getByRole('region', { name: 'Sweep history' })
  const select = (id: string) => history.locator('a[href="#observations/' + id + '"]').click()
  await select(sale.id)
  await expect(panel.getByText('Matches recorded terms', { exact: true })).toHaveCount(4)
  for (const [id, quantity, price] of [[41561, 2, '49.5000'], [41562, 3, '29.5000'], [41563, 3, '39.5000'], [41564, 5, '34.5000']] as const) {
    await lot(id).locator('summary').click()
    await expect(lot(id)).toContainText('Observed quantity ' + quantity + ' · Available')
    await expect(lot(id)).toContainText('Unit price USD ' + price)
  }
  await audit(page)
  await page.screenshot({ path: testInfo.outputPath('sale-desktop.png'), fullPage: true })
  await select(baseline.id)
  await expect(lot(41563)).toContainText('The quantities differ.')
  await lot(41563).locator('summary').click()
  await expect(lot(41563)).toContainText('Observed quantity 4')
  await expect(lot(41563)).toContainText('Expected quantity 3')
  await select(drift.id)
  await expect(lot(41563)).toContainText('The buyer-visible description changed.')
  await expect(panel.getByText('Matches recorded terms', { exact: true })).toHaveCount(3)
  await select(consolidated.id)
  await expect(lot(41563)).toContainText('The quantities differ.')
  await expect(lot(41564)).toContainText('Missing from complete sweep')
  await page.setViewportSize({ width: 320, height: 740 })
  await lot(41564).locator('summary').click()
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  await audit(page)
  await page.screenshot({ path: testInfo.outputPath('missing-mobile.png'), fullPage: true })
  await lot(41564).getByRole('link', { name: /View binding and receipt sources/ }).click()
  const binding = page.getByRole('region', { name: 'Binding history' })
  await expect(binding).toContainText('No box · Instructions included')
  await expect(binding.getByText('Receipt position ID', { exact: true })).toBeVisible()
  await expect(binding.getByText('Purchase ID', { exact: true })).toBeVisible()
  expect(new Set(methods)).toEqual(new Set(['GET']))
})

test('discards an invalid comparison response while keeping the independent sweep evidence available', async ({ page }) => {
  await page.goto('/#observations')
  await signIn(page)
  const panel = page.getByRole('region', { name: 'Bound lot comparison' })
  await expect(panel.getByRole('article')).toHaveCount(4)
  await page.route('**/api/v1/marketplace/lot-readback?**', async route => {
    const response = await route.fetch()
    try {
      const body = await response.json()
      await route.fulfill({ json: { ...body, rows: [...body.rows, body.rows[0]] } })
    } finally { await response.dispose() }
  })
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(panel.getByRole('alert')).toContainText('Could not verify')
  await expect(panel.getByRole('article')).toHaveCount(0)
  await expect(page.getByRole('region', { name: 'Latest complete sweep' }).getByRole('list', { name: 'Observed lots' })).toBeVisible()
})
