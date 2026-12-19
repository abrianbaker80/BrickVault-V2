import { expect } from '@playwright/test'
import { signIn, audit } from './bin-fixture'
import { test } from './trusted'

test('records separate tracking for two opening parcels and recovers a lost reply', async ({ page }, info) => {
  await page.goto('/#fulfillment/501/shipping')
  await signIn(page)
  const docs = page.getByRole('region', { name: 'Issued documents' })
  await expect(page.getByRole('region', { name: 'Marketplace dispatch' })).toContainText('Tracking stays in Workbench.')
  const postage = page.getByRole('region', { name: 'Postage and tracking' })
  const choose = page.getByLabel('Packed parcel')
  await expect(page.getByText(/Opening stock rehearsal/)).toBeVisible()
  await expect(choose.locator('option')).toHaveText(['BOX-A · 1 packed', 'BOX-B · 1 packed'])
  await page.getByRole('button', { name: 'Issue pick list' }).click()
  await expect(docs.getByRole('listitem')).toHaveCount(1)
  await expect(docs).toContainText('Saved snapshot. Check current quantities')
  await expect(docs.getByRole('link', { name: 'Pick and pack' })).toHaveAttribute('href', '#fulfillment/501/custody')
  await page.getByRole('button', { name: 'Issue packing slip' }).click()
  await expect(docs).toContainText('Packing slip · Letter')
  await expect(docs.getByRole('listitem').first()).toContainText('BOX-A')
  let writes = 0
  page.on('request', r => {
    if (r.method() === 'POST' && r.url().endsWith('/fulfillment/postage')) writes++
  })
  const confirm = postage.getByRole('checkbox')
  const save = postage.getByRole('button', { name: 'Record purchased postage' })
  for (const label of ['A', 'B']) {
    await choose.selectOption({ label: 'BOX-' + label + ' · 1 packed' })
    const carrier = postage.getByLabel('Carrier', { exact: true })
    await expect(carrier).toHaveValue('')
    await expect(confirm).not.toBeChecked()
    await carrier.fill('Training Carrier')
    await postage.getByLabel('Service').fill('Training service')
    await postage.getByLabel('Purchase reference').fill('TRAINING-PURCHASE-' + label)
    await postage.getByLabel('Actual postage').fill('4.875')
    await expect(save).toBeDisabled()
    await confirm.check()
    const tracking = postage.getByLabel('Tracking number')
    await save.click()
    await expect(tracking).toBeFocused()
    await tracking.fill('TRAIN-' + label)
    expect(writes).toBe(label === 'A' ? 0 : 1)
    if (label === 'B') {
      await page.setViewportSize({ width: 390, height: 844 })
      await page.route('**/fulfillment/postage', async route => {
        const response = await route.fetch()
        expect(response.status()).toBe(200)
        await response.dispose()
        await route.abort('connectionreset')
      }, { times: 1 })
    }
    await audit(page)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    if (process.env.BV_REVIEW_OPENING === '1')
      await page.screenshot({ path: info.outputPath('shipping-' + label + '.png'), fullPage: true })
    const lost = label === 'B'
      ? page.waitForEvent('requestfailed', r => r.method() === 'POST' && r.url().endsWith('/fulfillment/postage'))
      : undefined
    await save.click()
    if (lost) {
      await lost
      const pending = page.getByRole('region', { name: 'Pending fulfillment command' })
      await expect(pending).toBeVisible()
      await page.reload()
      await expect(docs).toContainText('TRAIN-B')
      await pending.getByRole('button', { name: 'Check saved command' }).click()
      await expect(page.getByText(/Verified saved request/)).toBeVisible()
      await expect(pending).toHaveCount(0)
    }
    await expect(docs.getByRole('listitem').filter({ hasText: 'TRAIN-' + label })).toContainText('BOX-' + label)
  }
  await expect(docs.getByRole('listitem')).toHaveCount(4)
  expect(writes).toBe(2)
  await page.getByRole('link', { name: 'Order details' }).click()
  await page.getByRole('button', { name: 'Record address correction' }).click()
  await page.getByLabel('Complete address').fill('17 Training Avenue')
  await page.getByLabel('Decision reason').fill('Verified fictional address change')
  await page.getByRole('button', { name: 'Confirm address decision' }).click()
  await expect(page.getByText('Approved destination')).toBeVisible()
  await page.getByRole('link', { name: 'Documents and shipping' }).click()
  await expect(postage).toContainText('17 Training Avenue')
  await expect(postage).toContainText('Verify the original label and service')
  await expect(confirm).not.toBeChecked()
  await expect(docs.getByText(/Historical copy only/)).toHaveCount(3)
  await expect(postage.getByRole('button', { name: 'Confirm existing postage' })).toBeDisabled()
  await audit(page)
  expect(writes).toBe(2)
})
