import { expect, type Page } from '@playwright/test'
import { audit, signIn } from './bin-fixture'
import { test } from './trusted'

async function show(page: Page, view: string) {
  const button = page.getByRole('navigation', { name: 'Financial views' })
    .getByRole('button', { name: view, exact: true })
  await button.click()
  await expect(button).toHaveAttribute('aria-pressed', 'true')
}

function inventory(page: Page) {
  const section = page.getByRole('region', { name: 'Opening stock valuation' })
  return {
    section,
    totals: section.getByRole('group', { name: 'USD opening totals' }),
    positions: section.getByRole('listitem'),
    search: section.getByRole('searchbox', { name: 'Find a position' }),
    range: section.getByRole('status')
  }
}

async function narrow(page: Page) {
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
}

if (process.env.BV_OPENING_VOLUME === '1') {
  test('finds opening positions across the full rehearsal without rendering every row', async ({ page }, info) => {
    await page.goto('/#financials')
    await signIn(page)
    await show(page, 'Inventory')
    const { section, totals, positions, search, range } = inventory(page)
    await expect(section).toContainText('2,000 reviewed positions')
    await expect(totals).toContainText('Customer reservations 118')
    await expect(totals.locator('dt')).toHaveText(['On hand · 31,918', 'Shipped · 2', 'Original · 31,920'])
    await expect(totals.locator('dd')).toHaveText(['USD 31.918', 'USD 0.002', 'USD 31.92'])
    await expect(range).toHaveText('1–25 of 2,000')
    await expect(positions).toHaveCount(25)
    const pages = section.getByRole('navigation', { name: 'Opening stock pages' })
    const next = pages.getByRole('button', { name: 'Next' })
    const previous = pages.getByRole('button', { name: 'Previous' })
    await expect(previous).toBeDisabled()
    await next.click()
    await expect(range).toHaveText('26–50 of 2,000')
    await previous.click()
    await expect(range).toHaveText('1–25 of 2,000')
    await pages.getByRole('combobox', { name: 'Page' }).selectOption('80')
    await expect(range).toHaveText('1,976–2,000 of 2,000')
    await expect(next).toBeDisabled()
    await expect(positions).toHaveCount(25)
    await expect(positions.filter({ hasText: 'B-0200 · Training-2000' })).toHaveCount(1)
    await narrow(page)
    await audit(page)
    if (process.env.BV_REVIEW_OPENING === '1') {
      await section.evaluate(node => node.scrollIntoView())
      await page.screenshot({ path: info.outputPath('opening-financials-volume.png') })
    }
    await search.fill('b-0200')
    await expect(positions).toHaveCount(10)
    await expect(pages).toHaveCount(0)
    await search.fill('training-41')
    await expect(positions.first().getByText('B-0041 · Training-41', { exact: true })).toBeVisible()
    await search.fill('90041')
    await expect(positions).toHaveCount(1)
    await expect(positions.locator('dd')).toHaveText(['USD 0.014', 'USD 0.002', 'USD 0.016'])
    await expect(totals).toContainText('USD 31.918')
    await search.clear()
    await expect(range).toHaveText('1–25 of 2,000')
    await expect(positions).toHaveCount(25)
  })
} else {
  test('reconciles opening stock and unmatched order activity after the two handoffs', async ({ page }, info) => {
    await page.setViewportSize({ width: 1360, height: 900 })
    await page.goto('/#financials')
    await signIn(page)
    const orders = page.getByRole('table', { name: 'Realized financial totals by order and currency' })
    await expect(orders.getByRole('cell')).toHaveText([
      'USD 12', 'USD 0', 'USD -1.28', 'USD -9.75', 'USD 0', 'USD -0.003', 'Unknown', 'USD 0.967',
      '3/3 handed units with item basis'
    ])
    await expect(page.getByText('0 order rows with missing evidence')).toBeVisible()
    await orders.getByRole('button', { name: 'Order 501' }).click()
    const reviews = page.getByRole('region', { name: 'Order refund reviews' })
    await expect(reviews).toContainText('No refund recorded at')
    await expect(reviews).toContainText('Order 501 · Revision 1')
    await expect(reviews.getByRole('listitem')).toHaveCount(1)
    await expect(reviews).toContainText('Fictional settlement review')
    await expect(page.getByRole('table', { name: 'Evidence for Order 501 · USD' })).not.toContainText('Fictional settlement review')
    const lines = page.getByRole('row').filter({ has: page.getByText('Opening stock', { exact: true }) })
    await expect(lines).toHaveCount(6)
    await expect(lines.getByText('· A-01', { exact: true })).toHaveCount(4)
    await expect(lines.getByText('· A-02', { exact: true })).toHaveCount(2)
    await expect(lines.getByRole('cell', { name: 'USD 4', exact: true })).toHaveCount(3)
    await expect(lines.getByRole('cell', { name: 'USD -0.001', exact: true })).toHaveCount(3)
    for (const view of ['Purchases', 'Batches']) {
      await show(page, view)
      await expect(page.getByText('No attributable activity in this period.')).toBeVisible()
      await expect(page.getByText(/Known amount USD 0\.967 · 12 entries · 0 with unknown amounts/)).toBeVisible()
      await page.getByRole('button', { name: 'Order · USD' }).click()
      await expect(reviews).toHaveCount(0)
      await expect(lines).toHaveCount(6)
      await expect(page.getByText('unallocated', { exact: true })).toHaveCount(6)
      await page.getByRole('button', { name: 'Show all evidence' }).click()
    }
    await show(page, 'Inventory')
    const { section, totals, positions, search } = inventory(page)
    await expect(section).toContainText('2 reviewed positions')
    await expect(totals.locator('dt')).toHaveText(['On hand · 1', 'Shipped · 3', 'Original · 4'])
    await expect(totals.locator('dd')).toHaveText(['USD 0.001', 'USD 0.003', 'USD 0.004'])
    await expect(totals).toContainText('Build holds 1 · Customer reservations 0 · Unclaimed 0')
    await expect(positions).toHaveCount(2)
    await expect(positions.first()).toContainText('Lot 999 · Used · Color 2')
    await expect(positions.first()).toContainText('USD 0.001 per unit')
    await expect(positions.first().locator('dd')).toHaveText(['USD 0.001', 'USD 0.002', 'USD 0.003'])
    await expect(page.getByText(/Asking values cover backed V2 offers only/)).toBeVisible()
    await audit(page)
    if (process.env.BV_REVIEW_OPENING === '1')
      await page.screenshot({ path: info.outputPath('opening-financials-desktop.png'), fullPage: true })
    await narrow(page)
    await audit(page)
    if (process.env.BV_REVIEW_OPENING === '1')
      await page.screenshot({ path: info.outputPath('opening-financials-mobile.png'), fullPage: true })
    await search.fill('a-02')
    await expect(positions).toHaveCount(1)
    await expect(positions).toContainText('A-02 · Fiction-1')
    await expect(positions.locator('dd')).toHaveText(['USD 0', 'USD 0.001', 'USD 0.001'])
    await expect(totals).toContainText('USD 0.004')
    await search.fill('missing-bin')
    await expect(section.getByRole('status')).toHaveText('No matching positions')
    await search.clear()
    await expect(positions).toHaveCount(2)
    await show(page, 'Evidence')
    await expect(lines).toHaveCount(6)
    await audit(page)
    await show(page, 'Orders')
    await expect(orders).toContainText('USD 0.967')
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  })
}
