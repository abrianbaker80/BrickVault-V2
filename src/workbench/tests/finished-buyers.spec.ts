import { randomUUID } from 'node:crypto'
import { expect, type Locator } from '@playwright/test'
import { test } from './trusted'
import { createFinishedSet } from './finished-fixture'
import type { components } from '../src/schema'

type Schema = components['schemas']
const winner = '9223372036854775807', waiting = '9223372036854775806', inventoryId = '9007199254740993'
function quantity(line: Locator, label: string) {
  return line.locator('dl > div').filter({ has: line.page().getByText(label, { exact: true }) }).locator('dd')
}

test('follows one finished reservation across stock and demand, and keeps a competing order short', async ({ page }) => {
  const { f, headers, positionId, catalogId, contents, link } = await createFinishedSet(page)
  const offerId = randomUUID(), bindingId = randomUUID()
  const draft = await page.request.post('/api/v1/finished-drafts', {
    headers: { ...headers, 'X-BrickVault-Finished-Drafts': '1' },
    data: { commandId: offerId, offerId, positionId, expectedRevision: 1, expectedInspectionVersion: 0,
      expectedDraftVersion: 0, action: 'create', catalogId, catalogRevision: 1, locationId: f.b.id,
      confirmedLocationCode: f.b.code, setContents: contents, currency: 'USD', unitPriceMinor: 1200,
      reason: 'Training buyer reservation', confirmed: true }
  })
  expect(draft.status(), await draft.text()).toBe(200)

  let review = false, allocated = false, shipped = false
  await page.route(url => url.pathname === '/api/v1/inventory/positions', async route => {
    expect(route.request().headers()['x-brickvault-finished-buyers']).toBe('3')
    const response = await route.fetch()
    const pageData: Schema['StockRegisterPage'] = await response.json()
    const row = pageData.finished?.rows.find(position => position.positionId === positionId)
    if (row && allocated) row.buyer = { orderId: winner, inventoryId, revision: review ? 2 : 1, bindingId, review,
      ...(review ? { toteCode: 'Finished-tote-06' } : {}) }
    await route.fulfill({ response, json: pageData })
  })
  await page.route(url => [winner, waiting].some(orderId =>
    url.pathname === '/api/v1/marketplace/orders/' + orderId + '/customer-demand'), async route => {
    expect(route.request().headers()['x-brickvault-finished-buyers']).toBe('3')
    const orderId = route.request().url().includes(winner) ? winner : waiting
    const reserved = orderId === winner, retained = reserved && review
    const data: Schema['CustomerDemandPage'] = { source: 'bricklink-simulator', orderId,
      revision: retained ? 2 : 1, providerStatus: retained ? 'UPDATED' : 'PAID', lines: [{
        inventoryId, sourceLineRevision: 1, quantity: retained ? 0 : 2, protectedQuantity: retained ? 1 : 2,
        status: retained ? 'review' : 'active', reason: retained ? 'finished_terms_changed' : null,
        bindingId, offerId, backedQuantity: Number(reserved),
        shortfallQuantity: retained ? 0 : 2 - Number(reserved), positions: [], selectionToken: null,
        eventId: null, intakeEventId: null, lastHoldRelease: null,
        finished: { positionId, locationId: f.b.id, binCode: f.b.code, reserved, ...(retained ? { toteCode: 'Finished-tote-06' } : {}) }
      }] }
    if (shipped) {
      const row = data.lines[0]
      delete row.finished
      Object.assign(row, { quantity: 1, protectedQuantity: 1, backedQuantity: 0,
        shortfallQuantity: reserved ? 0 : 1, status: reserved ? 'active' : 'review',
        reason: reserved ? null : 'finished_source_shipped', shippedQuantity: reserved ? 1 : undefined })
    }
    await route.fulfill({ json: data })
  })
  const writes: string[] = []
  const transferPath = '/api/v1/finished-transfers'
  await page.route(url => url.pathname === transferPath, async route => {
    expect(route.request().postDataJSON()).toMatchObject({ positionId, destinationLocationId: f.empty.id })
    allocated = true
    await route.fulfill({ status: 409, json: { code: 'finished_buyer_reserved', message: 'Buyer allocation changed.', correlationId: randomUUID() } })
  })
  page.on('request', req => { if (req.method() !== 'GET' && req.url().includes('/api/v1/')) writes.push(new URL(req.url()).pathname) })
  await page.goto(link)
  const inspector = page.getByRole('complementary', { name: 'Finished item inspector' })
  await inspector.getByRole('button', { name: 'Transfer finished item', exact: true }).click()
  const move = page.getByRole('dialog', { name: 'Transfer finished item' })
  await move.getByRole('combobox', { name: 'Destination bin', exact: true }).selectOption(f.empty.id)
  await move.getByLabel('Confirm source bin label').fill(f.b.code)
  await move.getByLabel('Confirm destination bin label').fill(f.empty.code)
  await move.getByLabel('Reason for transfer').fill('Move the display set')
  await move.getByRole('button', { name: 'Confirm transfer' }).click()
  await expect(move.getByRole('alert')).toContainText('reserved for a buyer')
  await move.getByRole('button', { name: 'Close transfer' }).click()
  const buyer = inspector.getByRole('link', { name: 'order ' + winner })
  await expect(buyer).toHaveAttribute('href', '#order-discovery/' + winner + '/customer-demand')
  await expect(inspector.getByRole('button', { name: 'Transfer finished item', exact: true })).toBeDisabled()
  await expect(inspector.getByRole('button', { name: 'Count and inspect finished item' })).toBeEnabled()
  await expect(inspector.getByRole('button', { name: 'Withdraw draft backing' })).toBeDisabled()
  await expect(inspector.getByRole('button', { name: 'Post finished item loss' })).toHaveCount(0)
  await buyer.click()
  const line = page.getByRole('region', { name: 'Buyer demand for lot ' + inventoryId })
  await expect(quantity(line, 'Buyer shortfall')).toHaveText('1')
  await expect(quantity(line, 'Reserved for this line')).toHaveText('1')
  await expect(line.getByRole('link', { name: 'Bin ' + f.b.code })).toHaveAttribute('href', '#locations/' + f.b.id)
  const inspect = line.getByRole('link', { name: 'Inspect finished item' })
  await expect(inspect).toHaveAttribute('href', link.slice(1))
  await expect(line.getByRole('region', { name: /Receipt position/ })).toHaveCount(0)
  review = true
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(line).toContainText('The protected quantity is 1 pending review.')
  await expect(line).toContainText('The order terms differ from the recorded finished offer.')
  await expect(quantity(line, 'Reserved for this line')).toHaveText('1')
  await expect(line).toContainText('One finished unit is reserved in tote Finished-tote-06.')
  await inspect.click()
  await expect(inspector).toContainText('Buyer reservation under review')
  await expect(inspector).toContainText('Tote Finished-tote-06')
  await expect(inspector.getByRole('button', { name: 'Count and inspect finished item' })).toBeDisabled()
  await page.goto('/#order-discovery/' + waiting + '/customer-demand')
  await expect(line).toContainText('Waiting for this finished unit.')
  await expect(quantity(line, 'Reserved for this line')).toHaveText('0')
  await expect(quantity(line, 'Buyer shortfall')).toHaveText('2')
  shipped = true
  review = false
  await page.goto('/#order-discovery/' + winner + '/customer-demand')
  await expect(quantity(line, 'Handed to carrier')).toHaveText('1')
  await expect(quantity(line, 'Buyer shortfall')).toHaveText('0')
  await expect(line.getByRole('link', { name: 'Review shipment and returns' })).toHaveAttribute('href', '#fulfillment/' + winner + '/custody')
  await expect(inspect).toHaveCount(0)
  await page.goto('/#order-discovery/' + waiting + '/customer-demand')
  await expect(line).toContainText('This finished unit shipped on another order.')
  await expect(quantity(line, 'Buyer shortfall')).toHaveText('1')
  await expect(inspect).toHaveCount(0)
  expect(writes).toEqual([transferPath])
})
