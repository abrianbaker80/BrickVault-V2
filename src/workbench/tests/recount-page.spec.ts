import { expect, type Locator } from '@playwright/test'
import type { RecountPreviewPage } from '../src/api'
import { duringBackgroundRead, fixture, purchases } from './bin-fixture'
import { test } from './trusted'

const previewPath = '/api/v1/inventory/recounts/previews'
const registerPath = '/api/v1/inventory/positions'
const visiblePositionIds = (register: Locator) => register.locator('[data-position]').evaluateAll(rows =>
  rows.map(row => row.getAttribute('data-position')!))

test('keyboard page selection keeps other pages intact and previews only the remaining positions', async ({ page }) => {
  const f = await fixture(page)
  const reference = 'PAGE-RECOUNT-' + f.a.code
  const quantity = 27
  const purchaseId = await f.write('receiving/purchases', 0, {
    reference, source: 'Fictional page selection supplier', currency: 'USD', orderedQuantity: quantity, pendingChargeMinor: null
  })
  const deliveryId = await f.write('receiving/deliveries', 1, {
    purchaseId, reference: 'Counted pieces', catalogId: f.catalogId, quantity, itemCostMinor: null
  })
  const seeded: string[] = []
  for (let index = 0; index < quantity; index++) {
    seeded.push(await f.write('receiving/putaway', index + 2, {
      purchaseId, deliveryId, catalogId: f.catalogId, locationId: f.a.id, confirmedLocationCode: f.a.code, quantity: 1
    }))
  }
  const [before] = await purchases(page, [purchaseId])
  const submissions: string[] = []
  page.on('request', request => {
    const path = new URL(request.url()).pathname
    if (request.method() === 'POST' && path.startsWith('/api/v1/')) submissions.push(path)
  })

  await page.getByRole('link', { name: 'Inventory', exact: true }).click()
  const register = page.getByRole('region', { name: 'Stock register' })
  const search = register.getByRole('searchbox', { name: 'Search stock positions' })
  const selectPage = register.locator('.recount-actions').getByRole('checkbox', { name: 'Select this page for recount', exact: true })
  const rowChecks = register.getByRole('checkbox', { name: /^Select position / })
  const checkedRows = register.locator('tbody input[type=checkbox]:checked')
  await search.fill(reference)
  await search.press('Enter')
  await expect(register.getByText('25 shown · Page 1', { exact: true })).toBeVisible()
  await expect(page.getByRole('group', { name: 'Matching inventory totals' }).locator('strong')).toHaveText(['27', '27'])
  const firstIds = await visiblePositionIds(register)
  expect(firstIds).toHaveLength(25)
  await expect(selectPage).toBeEnabled()
  await expect(selectPage).not.toBeChecked()

  async function togglePage() {
    await selectPage.focus()
    await expect(selectPage).toBeFocused()
    await page.keyboard.press('Space')
  }
  const mixed = () => selectPage.evaluate(node => (node instanceof HTMLInputElement && node.indeterminate) ||
    node.getAttribute('aria-checked') === 'mixed')

  await togglePage()
  await expect(selectPage).toBeChecked()
  await expect(checkedRows).toHaveCount(25)
  await expect(register.getByText('25 selected · 0 outside this page', { exact: true })).toBeVisible()
  const removedId = firstIds[0]
  const removed = register.getByRole('checkbox', { name: new RegExp(`^Select position ${removedId} for recount`) })
  await removed.uncheck()
  await expect(checkedRows).toHaveCount(24)
  await expect.poll(mixed).toBe(true)

  await register.getByRole('button', { name: 'Next', exact: true }).click()
  await expect(register.getByText('2 shown · Page 2', { exact: true })).toBeVisible()
  await expect(rowChecks).toHaveCount(2)
  const secondIds = await visiblePositionIds(register)
  expect([...firstIds, ...secondIds].sort()).toEqual([...seeded].sort())
  await expect(selectPage).not.toBeChecked()
  await expect(checkedRows).toHaveCount(0)
  await togglePage()
  await expect(selectPage).toBeChecked()
  await expect(checkedRows).toHaveCount(2)
  await expect(register.getByText('26 selected · 24 outside this page', { exact: true })).toBeVisible()
  await togglePage()
  await expect(selectPage).not.toBeChecked()
  await expect(checkedRows).toHaveCount(0)
  await expect(register.getByText('24 selected · 24 outside this page', { exact: true })).toBeVisible()

  await register.getByRole('button', { name: 'Previous', exact: true }).click()
  await expect(register.getByText('25 shown · Page 1', { exact: true })).toBeVisible()
  await expect(checkedRows).toHaveCount(24)
  await expect(removed).not.toBeChecked()
  await expect.poll(mixed).toBe(true)

  await search.fill(reference + '-draft')
  await expect(register.getByText('Submit the search to update these results.')).toBeVisible()
  await expect(selectPage).toBeDisabled()
  await expect(removed).toBeDisabled()
  await expect(register.getByRole('button', { name: 'Preview recount' })).toBeDisabled()
  expect(await visiblePositionIds(register)).toEqual(firstIds)
  await search.fill(reference)
  await expect(selectPage).toBeEnabled()

  let pageReads = 0
  page.on('request', req => {
    const url = new URL(req.url())
    if (url.pathname === registerPath && url.searchParams.get('q') === reference && !url.searchParams.has('after')) pageReads++
  })
  await duringBackgroundRead(page, url => url.pathname === registerPath && url.searchParams.get('q') === reference &&
    !url.searchParams.has('after'), async () => {
    await expect(register.getByText('Refreshing stock positions…')).toBeVisible()
    await expect(selectPage).toBeDisabled()
    expect(await visiblePositionIds(register)).toEqual(firstIds)
    await expect(checkedRows).toHaveCount(24)
  })
  await expect(selectPage).toBeEnabled()
  await expect.poll(mixed).toBe(true)
  expect(pageReads).toBe(1)
  expect(submissions).toEqual([])

  const previewed = page.waitForResponse(response => response.request().method() === 'POST' &&
    new URL(response.url()).pathname === previewPath)
  await register.getByRole('button', { name: 'Preview recount', exact: true }).click()
  const result = await previewed
  expect(result.status()).toBe(200)
  const expected = firstIds.filter(id => id !== removedId).sort()
  const body = result.request().postDataJSON()
  expect(body.scope).toBe('selected')
  expect([...body.positionIds].sort()).toEqual(expected)
  const preview: RecountPreviewPage = await result.json()
  expect(preview.complete).toBe(true)
  expect(preview.rows.map(row => row.positionId).sort()).toEqual(expected)
  const dialog = page.getByRole('dialog', { name: 'Preview recount' })
  await expect(dialog.getByRole('combobox', { name: 'Action scope' })).toHaveValue('selected')
  await expect(dialog.getByRole('listitem')).toHaveCount(24)
  await dialog.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  expect(submissions).toEqual([previewPath])

  const batch = await page.request.get('/api/v1/inventory/recounts/batches/' + preview.previewId, { headers: f.headers })
  expect(batch.status()).toBe(404)
  expect(await batch.json()).toMatchObject({ code: 'unknown_recount_batch' })
  const [after] = await purchases(page, [purchaseId])
  expect(after).toEqual(before)
})
