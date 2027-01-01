import { randomUUID } from 'node:crypto'
import { expect } from '@playwright/test'
import { createFinishedSet } from './finished-fixture'
import { test } from './trusted'
import type { components } from '../src/schema'

type Comparison = components['schemas']['FinishedDraftComparison']

test('compare the stored simulator lot and discard observations when the inventory ID or finished draft changes', async ({ page }) => {
  const { f, headers, positionId, catalogId, contents, link, name } = await createFinishedSet(page)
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
