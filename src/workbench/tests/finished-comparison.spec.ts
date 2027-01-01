import { randomUUID } from 'node:crypto'
import { expect, type Page } from '@playwright/test'
import { createFinishedSet } from './finished-fixture'
import { test } from './trusted'
import type { components } from '../src/schema'

type Comparison = components['schemas']['FinishedDraftComparison']

async function finishedDraft(page: Page) {
  const fixture = await createFinishedSet(page)
  const { f, headers, positionId, catalogId, contents } = fixture
  const offerId = randomUUID(), draftHeaders = { ...headers, 'X-BrickVault-Finished-Drafts': '1' }
  async function draft(action: 'create' | 'withdraw', id: string, version: number) {
    const response = await page.request.post('/api/v1/finished-drafts', { headers: draftHeaders, data: {
      commandId: action === 'create' ? id : randomUUID(), positionId, action, offerId: id, expectedDraftVersion: version,
      expectedRevision: 1, expectedInspectionVersion: 0, locationId: f.b.id, confirmedLocationCode: f.b.code,
      catalogId, catalogRevision: 1, setContents: contents, currency: 'USD', unitPriceMinor: 1250,
      reason: 'Inspect stored simulator observations', confirmed: true
    } })
    expect(response.status(), await response.text()).toBe(200)
  }
  await draft('create', offerId, 0)
  return { ...fixture, draft, offerId }
}

test('compare the stored simulator lot and discard observations when the inventory ID or finished draft changes', async ({ page }) => {
  const { f, positionId, link, name, draft, offerId } = await finishedDraft(page)
  const endpoint = (url: URL) => url.pathname === '/api/v1/finished-drafts/' + positionId + '/comparison'
  const reads: string[] = [], commands: string[] = []
  page.on('request', request => {
    const url = new URL(request.url())
    if (endpoint(url)) reads.push(request.url())
    if (url.pathname.startsWith('/api/v1/') && request.method() === 'POST') commands.push(url.pathname)
  })
  await page.goto(link)
  const panel = page.getByRole('region', { name: 'Stored simulator comparison' })
  await panel.getByRole('button', { name: 'Compare a simulator lot' }).click()
  const input = panel.getByRole('textbox', { name: 'Simulator inventory ID' })
  const compare = panel.getByRole('button', { name: 'Compare stored lot' })
  await expect(input).toBeFocused()
  await input.fill('12345678901234567890')
  await expect(input).toHaveValue('12345678901234567890')
  await expect(compare).toBeDisabled()
  await input.fill('9223372036854775808')
  await expect(compare).toBeDisabled()
  expect(reads).toHaveLength(0)
  const id = '8999999999999999900'
  await input.fill(id)
  const initial = page.waitForResponse(r => endpoint(new URL(r.url())))
  await compare.click()
  const response = await initial
  expect(response.status(), await response.text()).toBe(200)
  const base: Comparison = await response.json()
  expect(base).toMatchObject({ source: 'bricklink-simulator', offerId, positionId, inventoryId: id, lot: null })
  if (!base.attempt) await expect(panel).toContainText('No simulator inventory read has been recorded.')
  await expect(panel.getByRole('link', { name: 'View inventory observations' })).toHaveAttribute('href', '#observations')
  await expect(panel).toContainText(name)
  await expect(panel).toContainText(f.b.code)

  const now = new Date().toISOString(), other = randomUUID()
  const observed: Comparison = { ...base, asOf: now, issues: ['set_contents_unverified', 'description_review_required',
    'quantity_mismatch', 'unit_price_mismatch', 'lot_has_other_owner', 'stockroom_only'],
    owners: [{ offerId: other, effectiveAt: new Date(Date.now() - 60000).toISOString(), retiredAt: now }],
    attempt: { id: randomUUID(), startedAt: now, finishedAt: now, status: 'complete',
      scopes: [{ scope: 'Y', status: 'read', lotCount: 0, reason: null, observedAt: now },
        { scope: 'S', status: 'read', lotCount: 1, reason: null, observedAt: now }] },
    lot: { inventoryId: id, scope: 'S', isStockRoom: true, stockRoomId: 'A', itemType: 'SET', itemNumber: 'RECOVERY-' + f.a.code,
      condition: 'U', completeness: 'C', colorId: 0, quantity: 2, unitPrice: '9.9500', description: 'Box and manual advertised' } }
  await page.route(endpoint, route => route.fulfill({ json: observed }), { times: 1 })
  await compare.click()
  await expect(panel).toContainText('Stockroom A (S)')
  await expect(panel).toContainText('Quantity 2 · Unit price USD 9.9500')
  await expect(panel).toContainText('Box and manual advertised')
  await expect(panel).toContainText('Box included · No instructions')
  await expect(panel).toContainText('does not verify the original box or printed instructions')
  await expect(panel).toContainText(other)
  await expect(panel).toContainText('Retired')
  await expect(panel).toContainText('less than a minute earlier')

  // The server treats a byte order mark as a format character, not whitespace.
  await page.route(endpoint, route => route.fulfill({ json: { ...observed,
    lot: { ...observed.lot!, description: '\uFEFF' } } }), { times: 1 })
  await compare.click()
  await expect(panel).toContainText('Only spaces or invisible characters recorded')
  await expect(panel).toContainText('Review the listing’s buyer-visible description.')
  await expect(panel).toContainText('Quantity 2 · Unit price USD 9.9500')
  for (const inconsistent of [
    { ...observed, issues: [...observed.issues, 'incomplete_sweep'] },
    { ...observed, issues: observed.issues.filter(issue => issue !== 'set_contents_unverified') },
    { ...observed, owners: [] }
  ]) {
    await page.route(endpoint, route => route.fulfill({ json: inconsistent }), { times: 1 })
    const reply = page.waitForResponse(r => endpoint(new URL(r.url())))
    await compare.click()
    await reply
    await expect(panel.getByRole('alert')).toContainText('could not verify the server response')
    await expect(panel).not.toContainText('Box and manual advertised')
  }
  await page.route(endpoint, route => route.fulfill({ json: { ...observed, lot: null, owners: [], issues: ['incomplete_sweep'],
    attempt: { ...observed.attempt!, status: 'incomplete', scopes: [observed.attempt!.scopes[0],
      { scope: 'S', status: 'failed', observedAt: now, lotCount: null, reason: 'unavailable' }] } } }), { times: 1 })
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(panel).toContainText('The latest inventory read did not complete both scopes.')
  await expect(panel).not.toContainText('Box and manual advertised')

  let captured!: () => void, release!: () => void
  const arrived = new Promise<void>(resolve => { captured = resolve })
  const resume = new Promise<void>(resolve => { release = resolve })
  await page.route(endpoint, async route => { captured(); await resume; await route.fulfill({ json: observed }) }, { times: 1 })
  const oldRead = page.waitForResponse(r => endpoint(new URL(r.url())))
  await compare.click()
  await arrived
  try {
    await input.fill('8123')
    await expect(panel).not.toContainText('Box and manual advertised')
  } finally { release() }
  await oldRead
  await expect(panel).not.toContainText(other)
  await page.route(endpoint, route => route.fulfill({ json: { ...base, inventoryId: '8123', attempt: null, issues: ['no_sweep'], owners: [], lot: null } }), { times: 1 })
  await compare.click()
  await expect(panel).toContainText('No simulator inventory read has been recorded.')
  const replacement = randomUUID()
  await draft('withdraw', offerId, 1)
  await draft('create', replacement, 2)
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Finished item draft' })).toContainText(replacement)
  await expect(panel.getByRole('button', { name: 'Compare a simulator lot' })).toBeVisible()
  await expect(input).toHaveCount(0)
  await expect(panel).not.toContainText('8123')
  expect(commands).toEqual([])
})

test('review and page the saved order revisions containing one simulator inventory ID', async ({ page }) => {
  const { link, positionId } = await finishedDraft(page)
  const inventoryId = '8999999999999999901'
  const endpoint = (url: URL) => url.pathname === '/api/v1/marketplace/lot-ownership/orders'
  const reads: string[] = [], writes: string[] = []
  page.on('request', req => {
    const url = new URL(req.url())
    if (endpoint(url)) reads.push(req.url())
    if (url.pathname.startsWith('/api/v1/') && req.method() === 'POST') writes.push(url.pathname)
  })
  await page.goto(link)
  const comparison = page.getByRole('region', { name: 'Stored simulator comparison' })
  await comparison.getByRole('button', { name: 'Compare a simulator lot' }).click()
  const input = comparison.getByRole('textbox', { name: 'Simulator inventory ID' })
  await input.fill(inventoryId)
  await comparison.getByRole('button', { name: 'Compare stored lot' }).click()
  const panel = comparison.getByRole('region', { name: 'Saved orders for this inventory ID' })
  const open = panel.getByRole('button', { name: 'Review saved orders' })
  await expect(open).toBeEnabled()
  expect(reads).toHaveLength(0)
  const empty = page.waitForResponse(r => endpoint(new URL(r.url())))
  await open.click()
  const response = await empty
  expect(response.status(), await response.text()).toBe(200)
  expect(new URL(response.url()).searchParams.get('inventoryId')).toBe(inventoryId)
  expect(await response.json()).toMatchObject({ inventoryId, rows: [], nextBefore: null })
  for (const headers of [undefined, { 'X-Workspace-Id': randomUUID() }]) {
    const rejected = await page.request.get(response.url(), { headers })
    expect(rejected.status()).toBe(409)
    expect((await rejected.json()).code).toBe('workspace_mismatch')
  }
  await expect(panel).toContainText('No saved order revision contains this inventory ID.')
  await expect(panel).toContainText('history alone cannot establish a buyer’s claim')
  await panel.getByRole('button', { name: 'Hide saved orders' }).click()

  type Orders = components['schemas']['InventoryOrderPage']
  const row = (orderId: string): Orders['rows'][number] => ({ orderId, latestRevision: 3, latestStatus: 'PAID',
    lotRevision: 3, lotQuantity: 1, lotObservedAt: '2026-11-20T15:30:00Z', reviewRequired: false, latestRead: 'accepted' })
  const firstId = 9223372036854775807n
  const rows = Array.from({ length: 20 }, (_, i) => row(String(firstId - BigInt(i))))
  rows[0] = { ...rows[0], lotRevision: 2, lotQuantity: 3, latestStatus: 'UPDATED', latestRead: 'pending' }
  rows[1] = { ...rows[1], latestRead: 'stale', reviewRequired: true }
  const cursor = rows.at(-1)!.orderId
  const firstPage: Orders = { source: 'bricklink-simulator', inventoryId, asOf: '2026-11-22T15:30:00Z', rows, nextBefore: cursor }
  const lastPage: Orders = { ...firstPage, rows: [row('99')], nextBefore: null }
  await page.route(endpoint, route => route.fulfill({ json: new URL(route.request().url()).searchParams.has('before') ? lastPage : firstPage }))
  await open.click()
  const entries = panel.getByRole('listitem')
  await expect(entries).toHaveCount(20)
  await expect(entries.first().getByRole('link', { name: 'Order #' + firstId })).toHaveAttribute('href',
    '#order-discovery/' + firstId + '/revisions/2/lots/' + inventoryId)
  await expect(entries.first()).toContainText('Latest saved revision 3 · UPDATED')
  await expect(entries.first()).toContainText('Last included in revision 2 · Quantity 3')
  await expect(entries.first()).toContainText('Removed from the latest saved revision')
  await expect(entries.first()).toContainText('Latest order read · pending')
  await expect(entries.first()).not.toContainText('Review still open')
  await expect(entries.nth(1)).toContainText('Review still open · Latest order read · stale')
  await expect(entries.first().getByRole('link', { name: 'Buyer reservations for order ' + firstId })).toHaveAttribute('href',
    '#order-discovery/' + firstId + '/customer-demand')
  // Visibility changes and the periodic background poll call the same refresh.
  async function poll() {
    const reloaded = page.waitForResponse(r => endpoint(new URL(r.url())))
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
    await reloaded
  }
  const reservation = entries.first().getByRole('link', { name: 'Buyer reservations for order ' + firstId })
  await reservation.focus()
  await poll()
  await expect(reservation).toBeFocused()
  await entries.first().getByRole('link', { name: 'Order #' + firstId }).focus()
  await page.route(endpoint, route => route.fulfill({ json: { ...firstPage,
    rows: [{ ...rows[0], lotRevision: 3 }, ...rows.slice(1)] } }), { times: 1 })
  await poll()
  await expect(panel.getByRole('heading')).toBeFocused()
  const lower = panel.getByRole('button', { name: 'Lower order numbers' })
  let startPage!: () => void, finishPage!: () => void
  const requested = new Promise<void>(resolve => { startPage = resolve })
  const finish = new Promise<void>(resolve => { finishPage = resolve })
  await page.route(endpoint, async route => {
    startPage()
    await finish
    await route.fulfill({ json: lastPage })
  }, { times: 1 })
  await lower.click()
  await requested
  try {
    await expect(panel.getByRole('heading')).toBeFocused()
    await input.focus()
  } finally { finishPage() }
  await expect(entries).toHaveCount(1)
  await expect(input).toBeFocused()
  await expect(entries.first()).toContainText('Order #99')
  expect(new URL(reads.at(-1)!).searchParams.get('before')).toBe(cursor)
  await panel.getByRole('button', { name: 'Higher order numbers' }).click()
  await expect(entries).toHaveCount(20)
  await page.route(endpoint, route => route.fulfill({ json: { ...lastPage, rows: [row(cursor)] } }), { times: 1 })
  await lower.click()
  await expect(panel.getByRole('alert')).toContainText('could not verify the server response')
  await expect(entries).toHaveCount(0)

  let arrived!: () => void, release!: () => void
  const pending = new Promise<void>(resolve => { arrived = resolve })
  const resume = new Promise<void>(resolve => { release = resolve })
  await page.route(endpoint, async route => { arrived(); await resume; await route.fulfill({ json: lastPage }) }, { times: 1 })
  const delayed = page.waitForResponse(r => endpoint(new URL(r.url())))
  await panel.getByRole('button', { name: 'Retry saved orders' }).click()
  await pending
  try { await input.fill('1001'); await expect(panel).toHaveCount(0) } finally { release() }
  await delayed
  await expect(comparison).not.toContainText('Order #99')
  const historyPath = (url: URL) => url.pathname === '/api/v1/finished-drafts/' + positionId
  await page.route(historyPath, async route => {
    const result = await route.fetch()
    const headers = result.headers()
    delete headers['x-brickvault-inventory-orders']
    try { await route.fulfill({ response: result, headers }) } finally { await result.dispose() }
  })
  await page.reload()
  await comparison.getByRole('button', { name: 'Compare a simulator lot' }).click()
  await input.fill(inventoryId)
  await comparison.getByRole('button', { name: 'Compare stored lot' }).click()
  await expect(comparison).toContainText('Comparison as of')
  await expect(panel).toHaveCount(0)
  expect(writes).toEqual([])
})
