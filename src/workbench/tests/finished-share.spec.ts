import { randomUUID } from 'node:crypto'
import { expect } from '@playwright/test'
import { purchases } from './bin-fixture'
import { createFinishedSet } from './finished-fixture'
import { test } from './trusted'

test('estimate an active finished draft from posted materials and discard an older reply after replacement', async ({ page }) => {
  const { f, headers, positionId, projectId, catalogId, contents, link } = await createFinishedSet(page)
  const draftHeaders = { ...headers, 'X-BrickVault-Finished-Drafts': '1' }
  async function decide(action: 'create' | 'withdraw', offerId: string, version: number, currency: string) {
    const response = await page.request.post('/api/v1/finished-drafts', { headers: draftHeaders, data: {
      commandId: action === 'create' ? offerId : randomUUID(), positionId, action, offerId, expectedDraftVersion: version,
      expectedRevision: 1, expectedInspectionVersion: 0, locationId: f.b.id, confirmedLocationCode: f.b.code,
      catalogId, catalogRevision: 1, setContents: contents, currency, unitPriceMinor: 10000,
      reason: 'Review this finished draft estimate', confirmed: true
    } })
    expect(response.status(), await response.text()).toBe(200)
  }
  const usd = randomUUID(), eur = randomUUID()
  await decide('create', usd, 0, 'USD')
  const path = (url: URL) => url.pathname === '/api/v1/finished-drafts/' + positionId + '/estimate'
  const seen: string[] = []
  page.on('request', req => { if (path(new URL(req.url()))) seen.push(req.url()) })
  // The item and bin were created after sign-in. Entering Inventory must
  // refresh references without waiting for the periodic background read.
  const references = page.waitForResponse(r => new URL(r.url()).pathname === '/api/v1/workspace')
  await page.goto(link)
  expect((await references).status()).toBe(200)
  const panel = page.getByRole('region', { name: 'Draft price estimate' })
  const open = panel.getByRole('button', { name: 'Estimate purchase shares' })
  await expect(open).toBeEnabled()
  expect(seen).toHaveLength(0)
  const firstRead = page.waitForResponse(r => path(new URL(r.url())))
  await open.click()
  const first = await firstRead
  expect(first.status(), await first.text()).toBe(200)
  expect(new URL(first.url()).searchParams.get('offerId')).toBe(usd)
  expect(await first.json()).toMatchObject({ projectId, positionId, draftVersion: 1, stockRevision: 1,
    openingMaterials: false, allocation: { reason: 'allocated', purchases: [
      { purchaseId: f.paid.purchaseId, materialMinor: '308', shareMinor: 10000 }
    ] } })
  const row = panel.getByRole('listitem').filter({ hasText: f.paid.purchase })
  await expect(row).toContainText(/Materials · USD\s*3\.08/)
  await expect(row).toContainText(/Estimated share · USD\s*100\.00/)

  const [purchase] = await purchases(page, [f.paid.purchaseId])
  await f.write('receiving/invoice-components', purchase.revision, { purchaseId: f.paid.purchaseId, currency: 'USD',
    componentKind: 'freight', amountMinor: 400, source: 'Training supplier freight' })
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(row).toContainText(/Materials · USD\s*4\.08/)

  let captured!: () => void, resume!: () => void
  const delayed = new Promise<void>(resolve => { captured = resolve })
  const release = new Promise<void>(resolve => { resume = resolve })
  await page.route(path, async route => {
    const response = await route.fetch()
    try { captured(); await release; await route.fulfill({ response }) }
    finally { await response.dispose() }
  }, { times: 1 })
  try {
    await panel.getByRole('button', { name: 'Refresh estimate' }).click()
    await delayed
    await expect(row).toHaveCount(0)
    await decide('withdraw', usd, 1, 'USD')
    await decide('create', eur, 2, 'EUR')
    await page.getByRole('button', { name: 'Refresh', exact: true }).click()
    await expect(open).toBeEnabled()
    await expect(page.getByRole('region', { name: 'Finished item draft' })).toContainText(eur)
  } finally { resume() }
  await open.click()
  await expect(panel).toContainText(/Unallocated draft price · EUR\s*100\.00/)
  await expect(panel).toContainText('The costs and sale must be in the same currency.')
  await expect(panel.getByRole('listitem')).toHaveCount(0)
  await expect(panel).not.toContainText('USD')

  const missing = await page.request.post('/api/v1/finished-inspections', { headers: draftHeaders, data: {
    commandId: randomUUID(), positionId, locationId: f.b.id, confirmedLocationCode: f.b.code, expectedRevision: 1,
    expectedInspectionVersion: 0, countedQuantity: 0, assessment: 'missing', reason: 'Sample item absent', closeReview: false
  } })
  expect(missing.status(), await missing.text()).toBe(200)
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(page.getByText(/Backing suspended for review/).first()).toBeVisible()
  await expect(panel).toHaveCount(0)
})
