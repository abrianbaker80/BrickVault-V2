import { randomUUID } from 'node:crypto'
import { expect } from '@playwright/test'
import { test } from './trusted'
import { createFinishedSet } from './finished-fixture'
import type { components } from '../src/schema'

type Schema = components['schemas']

test('inspect a set to link a stored simulator lot, recover a lost reply, and retire only matching stockroom evidence', async ({ page }) => {
  const { f, link, headers, positionId, projectId, catalogId, contents } = await createFinishedSet(page)
  const offerId = randomUUID(), inventoryId = '8999999999999999994'
  const created = await page.request.post('/api/v1/finished-drafts', { headers: { ...headers, 'X-BrickVault-Finished-Drafts': '1' },
    data: { commandId: offerId, positionId, action: 'create', offerId, expectedRevision: 1, expectedInspectionVersion: 0,
      expectedDraftVersion: 0, locationId: f.b.id, confirmedLocationCode: f.b.code, catalogId, catalogRevision: 1,
      setContents: contents, currency: 'USD', unitPriceMinor: 1200, reason: 'Create a training draft', confirmed: true } })
  expect(created.status(), await created.text()).toBe(200)
  const ownershipPath = '/api/v1/finished-drafts/ownership'
  const historyPath = '/api/v1/finished-drafts/' + positionId + '/ownership'
  const comparePath = '/api/v1/finished-drafts/' + positionId + '/comparison'
  const decisions: Schema['FinishedOwnershipHistory']['rows'] = []
  const posts: Schema['FinishedOwnershipCommand'][] = []
  const description = 'Training display set. Original box, no instructions.'
  const firstRead = randomUUID(), laterRead = randomUUID()
  const stamp = Date.now(), date = (offset: number) => new Date(stamp + offset).toISOString()
  let stockroom = false, altered = false, buyer = true
  await page.route(url => url.pathname === historyPath, async route => {
    expect(route.request().headers()['x-brickvault-finished-ownership']).toBe('1')
    if (!decisions.length) { await route.continue(); return }
    await route.fulfill({ json: { positionId, ownershipVersion: decisions.length, rows: decisions.slice().reverse() } })
  })
  await page.route(url => url.pathname === comparePath, async route => {
    const scope = stockroom ? 'S' : 'Y', at = date(stockroom ? 4000 : 0), bind = decisions[0]
    const issues: Schema['FinishedDraftComparison']['issues'] = ['description_review_required', 'set_contents_unverified']
    if (buyer) issues.push('buyer_review_required')
    if (bind && decisions.length === 1) issues.push('lot_already_bound')
    if (stockroom) issues.push('stockroom_only')
    const comparison: Schema['FinishedDraftComparison'] = { positionId, projectId, inventoryId, catalogId, catalogRevision: 1,
      offerId, draftVersion: 1, stockRevision: 1, inspectionVersion: 0, setContents: contents, currency: 'USD', unitPriceMinor: 1200,
      locationId: f.b.id, asOf: at, source: 'bricklink-simulator', issues, owners: bind ? [
        { offerId, effectiveAt: bind.recordedAt, retiredAt: decisions[1]?.recordedAt ?? null }
      ] : [], attempt: { id: stockroom ? laterRead : firstRead, startedAt: at, finishedAt: at, status: 'complete',
        scopes: (['Y', 'S'] as const).map(s => ({ scope: s, status: 'read', lotCount: scope === s ? 1 : 0, reason: null, observedAt: at })) },
      lot: { inventoryId, scope, isStockRoom: stockroom, stockRoomId: stockroom ? 'A' : null, itemType: 'SET',
        itemNumber: 'RECOVERY-' + f.a.code, completeness: 'C', condition: 'U', quantity: 1, colorId: 0, unitPrice: '12.0000',
        description: altered ? 'Different instructions included' : description } }
    await route.fulfill({ json: comparison })
  })
  await page.route(url => url.pathname === ownershipPath, async route => {
    const req = route.request(), body: Schema['FinishedOwnershipCommand'] = req.postDataJSON()
    expect(req.headers()['x-brickvault-finished-ownership']).toBe('1')
    expect(req.headers()['x-brickvault-finished-drafts']).toBe('1')
    expect(req.headers()['x-workspace-id']).toBe(headers['X-Workspace-Id'])
    posts.push(body)
    let event = decisions.find(row => row.command.commandId === body.commandId)
    if (!event) {
      expect(body).toMatchObject({ positionId, offerId, inventoryId, catalogId, catalogRevision: 1, expectedRevision: 1,
        expectedDraftVersion: 1, expectedInspectionVersion: 0, expectedOwnershipVersion: decisions.length,
        confirmedLocationCode: f.b.code, locationId: f.b.id, setContents: contents, description, confirmed: true,
        sweepId: body.action === 'bind' ? firstRead : laterRead, currency: 'USD', unitPriceMinor: 1200 })
      event = { command: body, version: decisions.length + 1, correlationId: randomUUID(), recordedAt: date(decisions.length ? 5000 : 2000) }
      decisions.push(event)
      if (body.action === 'bind') { await route.abort('connectionreset'); return }
    }
    expect(body).toEqual(event.command)
    await route.fulfill({ json: { commandId: body.commandId, entityId: positionId, correlationId: event.correlationId,
      revision: event.version, kind: 'finished-ownership' } })
  })
  await page.goto(link)
  const draft = page.getByRole('region', { name: 'Finished item draft' })
  const compare = draft.getByRole('region', { name: 'Stored simulator comparison' })
  async function select() {
    await compare.getByRole('button', { name: 'Compare a simulator lot' }).click()
    await compare.getByRole('textbox', { name: 'Simulator inventory ID' }).fill(inventoryId)
    await compare.getByRole('button', { name: 'Compare stored lot' }).click()
  }
  await select()
  await expect(compare).toContainText('outstanding buyer evidence')
  await expect(compare.getByRole('button', { name: 'Review listing link' })).toHaveCount(0)
  buyer = false
  await compare.getByRole('button', { name: 'Compare stored lot' }).click()
  const decision = compare.getByRole('region', { name: 'Listing ownership decision' })
  async function inspect(retire: boolean) {
    await decision.getByRole('button', { name: retire ? 'Review link retirement' : 'Review listing link' }).click()
    const confirm = decision.getByRole('button', { name: retire ? 'Confirm link retirement' : 'Confirm listing link' })
    await decision.getByLabel('Confirm ownership bin label').fill(f.b.code)
    await decision.getByLabel('Original box with this unit').selectOption('yes')
    await decision.getByLabel('Printed instructions with this unit').selectOption('yes')
    await decision.getByLabel('Ownership reason').fill('Inspected this set and compared its recorded terms')
    await decision.getByLabel('I verified the exact listing').check()
    await decision.getByLabel('I inspected this physical unit').check()
    await expect(confirm).toBeDisabled()
    await decision.getByLabel('Printed instructions with this unit').selectOption('no')
    await expect(confirm).toBeDisabled()
    await decision.getByLabel('I inspected this physical unit').check()
    await confirm.click()
  }
  await inspect(false)
  const pending = page.getByRole('region', { name: 'Pending confirmations' })
  await expect(pending).toContainText(inventoryId)
  await page.reload()
  await pending.getByRole('button', { name: 'Retry command' }).click()
  await expect(pending).toHaveCount(0)
  expect(posts).toHaveLength(2)
  expect(posts[1]).toEqual(posts[0])
  await page.goto(link)
  await expect(draft).toContainText('Linked simulator inventory ' + inventoryId)
  await expect(draft.getByRole('button', { name: 'Withdraw draft backing' })).toBeDisabled()
  await draft.getByText('Listing ownership history', { exact: true }).click()
  await expect(draft).toContainText(decisions[0]!.correlationId)
  stockroom = true
  altered = true
  await select()
  await expect(compare).toContainText('description differs from the recorded link')
  await expect(compare.getByRole('button', { name: 'Review link retirement' })).toHaveCount(0)
  altered = false
  await compare.getByRole('button', { name: 'Compare stored lot' }).click()
  await inspect(true)
  await expect(draft).toContainText('Retired simulator inventory ' + inventoryId + ' · Version 2')
  await expect(draft.getByRole('button', { name: 'Withdraw draft backing' })).toBeEnabled()
  expect(posts.map(row => row.action)).toEqual(['bind', 'bind', 'retire'])
})
