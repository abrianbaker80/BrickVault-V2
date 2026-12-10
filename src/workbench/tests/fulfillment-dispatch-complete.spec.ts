import { expect } from '@playwright/test'
import { signIn } from './bin-fixture'
import { test } from './trusted'

test('shows provider-marked Drive Thru evidence after restart and reload', async ({ page }) => {
  await page.goto('/#fulfillment/71060/shipping')
  await signIn(page)
  const dispatch = page.getByRole('region', { name: 'Marketplace dispatch' })
  await expect(dispatch.getByText('BrickLink marked Drive Thru as sent.', { exact: true })).toBeVisible()
  await expect(dispatch.getByRole('button', { name: 'Authorize this step again' })).toHaveCount(0)
  await page.reload()
  await expect(dispatch.getByText('BrickLink marked Drive Thru as sent.', { exact: true })).toBeVisible()
  await expect(dispatch.getByRole('button', { name: 'Authorize this step again' })).toHaveCount(0)
})
