import { expect } from '@playwright/test'
import { audit, signIn } from './bin-fixture'
import { test } from './trusted'
import type { InventoryReconciliationCommand, InventoryReconciliationPage } from '../src/api'

const path = '/api/v1/marketplace/inventory-reconciliation'
const hash = '/#observations/reconciliation'
const index = (url: URL) => url.pathname === path
const detail = (url: URL) => url.pathname.startsWith(path + '/')

test('shows six verified scopes and preserves the same request across a lost reply', async ({ page }) => {
  const usedLotCursors: string[] = []
  const usedHistoryCursors: string[] = []
  const sent: InventoryReconciliationCommand[] = []
  await page.route(detail, async route => {
    const url = new URL(route.request().url())
    if (url.searchParams.has('after')) usedLotCursors.push(url.searchParams.get('after')!)
    url.searchParams.set('limit', '3')
    const response = await route.fetch({ url: url.href })
    try { await route.fulfill({ response }) } finally { await response.dispose() }
  })
  await page.route(index, async route => {
    const url = new URL(route.request().url())
    if (route.request().method() === 'POST') {
      sent.push(route.request().postDataJSON() as InventoryReconciliationCommand)
      if (sent.length === 1) {
        const accepted = await route.fetch()
        try { expect(accepted.ok()).toBeTruthy() } finally { await accepted.dispose() }
        await route.abort()
        return
      }
      await route.continue()
      return
    }
    if (url.searchParams.has('before')) usedHistoryCursors.push(url.searchParams.get('before')!)
    url.searchParams.set('limit', '4')
    const response = await route.fetch({ url: url.href })
    try { await route.fulfill({ response }) } finally { await response.dispose() }
  })

  await page.goto('/#observations')
  await signIn(page)
  await page.getByRole('link', { name: 'Reconcile all scopes or check a lot' }).click()
  await expect(page.getByRole('heading', { name: 'Simulator inventory reconciliation' })).toBeFocused()
  const scopeTotals = page.getByRole('definition').filter({ hasText: 'units' })
  await expect(scopeTotals).toHaveText(['4 units · 2 lots', '3 units · 1 lot', '4 units · 1 lot',
    '5 units · 1 lot', '6 units · 1 lot', '7 units · 1 lot'])
  for (const scope of ['Available', 'Stockroom A', 'Stockroom B', 'Stockroom C', 'Unavailable', 'Reserved'])
    await expect(page.getByRole('term').filter({ hasText: new RegExp('^' + scope + '$') })).toBeVisible()
  const observed = page.getByRole('list', { name: 'Observed lots' })
  await expect(observed).toContainText('Fictional scope set')
  await expect(observed).toContainText('USD 8.25')
  await expect(observed).toContainText('Box included · Instructions absent')
  await expect(observed).not.toContainText('Private simulator annotation')

  await page.getByRole('button', { name: 'Next lots' }).click()
  await expect(page.getByRole('heading', { name: 'Inventory read' })).toBeFocused()
  await expect(observed).toContainText('Lot 41704')
  expect(usedLotCursors).toContain('41703')
  await page.getByRole('button', { name: 'Previous lots' }).click()
  await expect(observed).toContainText('Lot 41701')
  const history = page.getByRole('region', { name: 'Request history' })
  await history.getByRole('button', { name: 'Older requests' }).click()
  await expect(history.getByRole('heading')).toBeFocused()
  await expect(history.getByRole('link', { name: 'Lot 41705 · Partial' })).toBeVisible()
  expect(usedHistoryCursors).toHaveLength(1)
  await history.getByRole('link', { name: 'Lot 41705 · Partial' }).click()
  await expect(page.getByText('Lot presence unknown.')).toBeVisible()
  await expect(page.getByText('Quantity unknown', { exact: true })).toHaveCount(6)
  await page.getByRole('link', { name: 'Latest complete all-scope read' }).click()
  await expect(observed).toContainText('Lot 41701')
  await audit(page)

  await page.setViewportSize({ width: 320, height: 740 })
  const id = page.getByLabel('Simulator inventory ID')
  await id.fill('0')
  await page.getByRole('button', { name: 'Check lot' }).click()
  await expect(id).toHaveAttribute('aria-invalid', 'true')
  expect(sent).toHaveLength(0)
  await id.fill('41705')
  await id.press('Enter')
  await expect(page.getByRole('alert')).toContainText('The request could not be confirmed')
  const retry = page.getByRole('button', { name: 'Retry Lot 41705' })
  await retry.click()
  await expect(page.getByText('Lot observed.')).toBeVisible({ timeout: 12_000 })
  expect(sent).toHaveLength(2)
  expect(sent[0]).toEqual(sent[1])
  const receipt = page.url()
  expect(receipt).toContain(sent[0].commandId)
  await expect(observed).toContainText('Stockroom C')
  await expect(page.getByText('Quantity unknown', { exact: true })).toHaveCount(6)
  await page.reload()
  await expect(observed).toContainText('Lot 41705')

  await id.fill('41799')
  await page.getByRole('button', { name: 'Check lot' }).click()
  await expect(page.getByText('Lot missing from the simulator.')).toBeVisible({ timeout: 12_000 })
  expect(sent).toHaveLength(3)
  expect(sent[2].commandId).not.toBe(sent[0].commandId)
  await expect(page.getByText('Quantity unknown', { exact: true })).toHaveCount(6)
  await expect(observed).toHaveCount(0)
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  await audit(page)

  await page.getByRole('button', { name: 'Request all scopes' }).click()
  await expect(scopeTotals).toHaveCount(6, { timeout: 12_000 })
  expect(sent[3].inventoryId).toBeNull()
})

test('keeps disabled, invalid and disconnected collectors distinct while signed in', async ({ page }) => {
  let mode: 'disabled' | 'invalid' | 'disconnected' = 'disabled'
  await page.route(index, async route => {
    if (mode === 'disconnected') { await route.abort(); return }
    const actual = await route.fetch()
    try {
      const json = await actual.json() as InventoryReconciliationPage
      await route.fulfill({ response: actual, json: { ...json, collectorStatus: mode } })
    } finally { await actual.dispose() }
  })
  await page.goto(hash)
  await signIn(page)
  const button = page.getByRole('button', { name: 'Request all scopes' })
  await expect(page.getByText('The simulator inventory collector is disabled.')).toBeVisible()
  await expect(button).toBeDisabled()
  mode = 'invalid'
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(page.getByText('The simulator inventory collector has invalid settings.')).toBeVisible()
  await expect(button).toBeDisabled()
  mode = 'disconnected'
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Request history could not be verified.')
  await expect(page.getByText('Request submission is unavailable. Reconnect and refresh.')).toBeVisible()
  await expect(button).toBeDisabled()
  await expect(page.getByRole('list', { name: 'Observed lots' })).toBeVisible()
})
