import { expect } from '@playwright/test'
import { signIn } from './bin-fixture'
import { test } from './trusted'

test('reviews dated price evidence and recovers the same exact pricing approval after a lost reply', async ({ page }, info) => {
  await page.goto('/#pricing')
  await signIn(page)
  const register = page.getByRole('region', { name: 'Lots for pricing' })
  await expect(register.getByRole('link', { name: /LAB-PRICE-A$/ })).toBeVisible()
  await register.getByRole('link', { name: /LAB-PRICE-A$/ }).click()
  const evidence = page.getByRole('region', { name: 'Lot price evidence' })
  await expect(evidence).toContainText('Last known guide')
  await expect(evidence).toContainText('Latest refresh')
  await expect(evidence).toContainText('Failed')
  await expect(evidence).toContainText('Rounded half away from zero to 2 decimal places')
  await expect(evidence).toContainText('Confirmed listing price')
  await expect(evidence.locator('time').first()).toHaveAttribute('datetime', /T/)
  await page.screenshot({ path: info.outputPath('pricing-lot-desktop.png'), fullPage: true })

  await page.getByRole('link', { name: 'Back to pricing' }).click()
  await register.getByRole('link', { name: /LAB-PRICE-OMITTED$/ }).click()
  const controls = page.getByRole('region', { name: 'Lot price controls' })
  await controls.getByLabel('Manual price (USD)').fill('5.01')
  await controls.getByLabel('Reason for controls').fill('Review the fictional lot at a new manual price')
  await controls.getByRole('button', { name: 'Save lot controls' }).click()
  await expect(evidence).toContainText('USD 5.01')
  await expect(evidence).toContainText('Manual override · revision 2')
  await page.getByRole('link', { name: 'Back to pricing' }).click()

  await register.getByRole('checkbox', { name: /LAB-PRICE-LOCKED$/ }).check()
  await register.getByRole('checkbox', { name: /LAB-PRICE-OMITTED$/ }).check()
  await register.getByRole('button', { name: 'Preview selected prices (2)' }).click()
  const exact = page.getByRole('region', { name: 'Exact pricing selection' })
  await expect(exact.getByRole('heading', { name: 'Pricing batch preview' })).toBeVisible()
  const selected = exact.locator('article')
  await expect(selected).toHaveCount(2)
  await expect(exact.getByRole('heading', { name: /LAB-PRICE-JPY$/ })).toHaveCount(0)
  await expect(selected.filter({ hasText: 'LAB-PRICE-LOCKED' })).toContainText('Price locked by the operator.')
  await expect(selected.filter({ hasText: 'LAB-PRICE-OMITTED' })).toContainText('USD 5.01')

  const approvals: string[] = []
  await page.route(url => /\/api\/v1\/pricing\/batches\/[^/]+\/send$/.test(url.pathname), async route => {
    approvals.push(route.request().postDataJSON().commandId)
    if (approvals.length !== 1) {
      await route.continue()
      return
    }
    const accepted = await route.fetch()
    try { expect(accepted.status()).toBe(200) }
    finally { await accepted.dispose() }
    await route.abort()
  })
  await exact.getByLabel('Reason for simulator send').fill('Authorize this exact fictional selection')
  await exact.getByRole('button', { name: 'Authorize selected prices', exact: true }).click()
  const saved = page.getByRole('region', { name: 'Saved pricing requests' })
  await expect(saved).toBeVisible()
  await page.reload()
  const retry = saved.getByRole('button', { name: 'Retry Authorize selected prices' })
  await retry.click()
  await expect(saved).toHaveCount(0)
  await expect(exact.getByRole('heading', { name: 'Pricing batch progress' })).toBeVisible()
  await expect(selected.filter({ hasText: 'LAB-PRICE-OMITTED' })).toContainText('Confirmed price USD 5.01', { timeout: 30000 })
  await expect(selected.filter({ hasText: 'LAB-PRICE-LOCKED' })).toContainText('Blocked')
  await expect(selected.filter({ hasText: 'LAB-PRICE-OMITTED' })).toContainText('Last confirmed before preview')
  expect(approvals).toEqual([approvals[0], approvals[0]])
  await expect(page.getByRole('link', { name: /Review publication request for lot/ })).toHaveCount(1)

  await page.setViewportSize({ width: 390, height: 844 })
  await expect(exact).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
  await page.screenshot({ path: info.outputPath('pricing-batch-mobile.png'), fullPage: true })
})
