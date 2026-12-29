import { randomUUID } from 'node:crypto'
import { expect, type Page, type Request } from '@playwright/test'
import type { PositionTimelinePage, Workspace } from '../src/api'
import { fixture, purchases } from './bin-fixture'
import { test } from './trusted'

const putawayPath = '/api/v1/receiving/putaway'
const isPutaway = (request: Request) => request.method() === 'POST' && new URL(request.url()).pathname === putawayPath
const timelinePath = (id: string) => `/api/v1/inventory/positions/${id}/timeline`
const auditRequest = (url: URL) => url.pathname === '/api/v1/workspace' && url.searchParams.get('audit') === 'all'
const pending = (page: Page) => page.getByRole('region', { name: 'Pending confirmations' })
const inspect = (page: Page) => page.getByRole('link', { name: 'Inspect putaway position', exact: true })

type PutawayReceipt = { commandId: string; entityId: string; correlationId: string; revision: number }

async function stagePutaway(page: Page, commit: boolean) {
  const f = await fixture(page)
  await page.goto(`/#receiving/${f.unknown.purchaseId}/putaway/${f.unknown.deliveryId}`)
  const task = page.getByRole('region', { name: 'Purchase workflow' })
  await task.getByRole('combobox', { name: 'Destination bin' }).selectOption(f.empty.id)
  await task.getByLabel('Confirm bin code').fill(f.empty.code)
  const count = task.getByLabel('Count placed')
  await expect(count).toHaveAttribute('max', '1')
  await count.fill('1')

  let receipt: PutawayReceipt | undefined
  await page.route('**' + putawayPath, async route => {
    if (commit) {
      const result = await route.fetch()
      try {
        expect(result.status()).toBe(200)
        receipt = await result.json()
      } finally { await result.dispose() }
    }
    await route.abort('connectionreset')
  }, { times: 1 })
  const sent = page.waitForRequest(isPutaway)
  await task.getByRole('button', { name: 'Confirm putaway', exact: true }).click()
  const request = await sent
  const original = request.postData()!
  const command = request.postDataJSON()
  expect(command).toMatchObject({ purchaseId: f.unknown.purchaseId, deliveryId: f.unknown.deliveryId,
    expectedRevision: 3, catalogId: f.catalogId, locationId: f.empty.id, confirmedLocationCode: f.empty.code, quantity: 1 })
  await expect(pending(page)).toContainText(command.commandId)
  return { ...f, original, commandId: command.commandId as string, receipt }
}

type PutawayFixture = Awaited<ReturnType<typeof stagePutaway>>

async function reloadPending(page: Page, commandId: string) {
  await page.reload()
  await expect(pending(page)).toContainText(commandId)
  await expect(pending(page).getByRole('button', { name: 'Retry command' })).toBeEnabled()
}

async function retryTooLarge(page: Page, original: string) {
  await page.route('**' + putawayPath, async route => {
    expect(route.request().postData()).toBe(original)
    await route.fulfill({ status: 413, json: {
      code: 'request_too_large', message: 'The application rejected the request size.', correlationId: randomUUID()
    } })
  }, { times: 1 })
  const rejected = page.waitForResponse(response => isPutaway(response.request()))
  await pending(page).getByRole('button', { name: 'Retry command' }).click()
  expect((await rejected).status()).toBe(413)
}

function verifyTimeline(page: PositionTimelinePage, f: PutawayFixture, receipt: PutawayReceipt) {
  expect(page).toMatchObject({ complete: true, positionId: receipt.entityId, originPlacementId: receipt.entityId,
    purchaseId: f.unknown.purchaseId, deliveryId: f.unknown.deliveryId, location: { id: f.empty.id },
    position: { layer: { catalogId: f.catalogId, quantity: 1 } } })
  const events = page.events.filter(event => event.commandId === f.commandId)
  expect(events).toHaveLength(1)
  expect(events[0]).toMatchObject({ kind: 'putaway', id: receipt.entityId, correlationId: receipt.correlationId,
    purchaseRevision: receipt.revision, locationId: f.empty.id, locationCodeAtEvent: f.empty.code, quantity: 1, physicalDelta: 1 })
}

test('a putaway with no audit receipt stays pending until the delayed original has an exact timeline', async ({ page }) => {
  // Lose the network response before the original command can reach the API.
  const f = await stagePutaway(page, false)
  await reloadPending(page, f.commandId)
  const missing = page.waitForResponse(response => auditRequest(new URL(response.url())))
  await retryTooLarge(page, f.original)
  const absentResponse = await missing
  expect(absentResponse.status()).toBe(200)
  const absent: Workspace = await absentResponse.json()
  expect(absent.complete).toBe(true)
  expect(absent.audit.some(row => row.commandId === f.commandId)).toBe(false)
  await expect(pending(page)).toContainText(f.commandId)
  await expect(inspect(page)).toHaveCount(0)
  const [before] = await purchases(page, [f.unknown.purchaseId])
  expect(before).toMatchObject({ revision: 3, deliveries: [{ intakeQuantity: 1 }] })
  await reloadPending(page, f.commandId)

  const delayed = await page.request.post(putawayPath, {
    headers: { ...f.headers, 'Content-Type': 'application/json' }, data: f.original
  })
  expect(delayed.status()).toBe(200)
  const receipt: PutawayReceipt = await delayed.json()
  expect(receipt).toMatchObject({ commandId: f.commandId, revision: 4 })

  const timeline = page.waitForResponse(response => new URL(response.url()).pathname === timelinePath(receipt.entityId))
  await retryTooLarge(page, f.original)
  const evidence = await timeline
  expect(evidence.status()).toBe(200)
  verifyTimeline(await evidence.json(), f, receipt)
  await expect(pending(page)).toHaveCount(0)
  await expect(inspect(page)).toHaveAttribute('href', '#inventory/' + receipt.entityId)
  await expect(page.getByText('Correlation ID ' + receipt.correlationId, { exact: true })).toBeVisible()

  const [after] = await purchases(page, [f.unknown.purchaseId])
  expect(after).toMatchObject({ revision: 4, deliveries: [{ intakeQuantity: 0 }] })
  const placements = after.deliveries[0].placements
  expect(placements).toHaveLength(2)
  expect(placements.filter(row => row.locationId === f.empty.id)).toMatchObject([{ id: receipt.entityId, quantity: 1 }])
})

for (const defect of ['origin', 'placed quantity']) {
  test('a matching audit entry with a different ' + defect + ' cannot confirm putaway', async ({ page }) => {
    const f = await stagePutaway(page, true)
    expect(f.receipt).toBeDefined()
    const receipt = f.receipt!
    await reloadPending(page, f.commandId)

    const path = timelinePath(receipt.entityId)
    await page.route(url => url.pathname === path, async route => {
      const source = await route.fetch()
      try {
        const history: PositionTimelinePage = await source.json()
        verifyTimeline(history, f, receipt)
        await route.fulfill({ response: source, json: defect === 'origin' ?
          { ...history, originPlacementId: f.position, position: { ...history.position, originPlacementId: f.position } } :
          { ...history, events: history.events.map(event =>
          event.commandId === f.commandId ? { ...event, quantity: 2 } : event) } })
      } finally { await source.dispose() }
    }, { times: 1 })
    const timeline = page.waitForResponse(response => new URL(response.url()).pathname === path)
    await retryTooLarge(page, f.original)
    const returned = await timeline
    expect(returned.status()).toBe(200)
    const changed: PositionTimelinePage = await returned.json()
    if (defect === 'origin') expect(changed.originPlacementId).toBe(f.position)
    else expect(changed.events.find(event => event.commandId === f.commandId)?.quantity).toBe(2)
    await expect(pending(page)).toContainText(f.commandId)
    await expect(inspect(page)).toHaveCount(0)
    await expect(page.getByText('Correlation ID ' + receipt.correlationId, { exact: true })).toHaveCount(0)
    await reloadPending(page, f.commandId)
  })
}
