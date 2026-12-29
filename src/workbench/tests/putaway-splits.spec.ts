import { expect, type Locator, type Page, type Request } from '@playwright/test'
import { audit, fixture, purchases } from './bin-fixture'
import { test } from './trusted'

const putawayPath = '/api/v1/receiving/putaway'
const isPutaway = (request: Request) => request.method() === 'POST' && new URL(request.url()).pathname === putawayPath
const workflow = (page: Page) => page.getByRole('region', { name: 'Purchase workflow' })
const delivery = (task: Locator) => task.getByLabel('Delivery to put away')
const destination = (task: Locator) => task.getByLabel('Destination bin')
const code = (task: Locator) => task.getByLabel('Confirm bin code')
const count = (task: Locator) => task.getByLabel('Count placed')
const confirm = (task: Locator) => task.getByRole('button', { name: 'Confirm putaway', exact: true })
const firstReference = 'First parcel'
const secondReference = 'Second parcel'

async function splitFixture(page: Page) {
  const f = await fixture(page)
  const reference = 'SPLIT-' + f.a.code
  const purchaseId = await f.write('receiving/purchases', 0, {
    reference, source: 'Fictional split putaway supplier', currency: 'USD', orderedQuantity: 10, pendingChargeMinor: null
  })
  const firstId = await f.write('receiving/deliveries', 1, {
    purchaseId, reference: firstReference, catalogId: f.catalogId, quantity: 2, itemCostMinor: 250
  })
  const secondId = await f.write('receiving/deliveries', 2, {
    purchaseId, reference: secondReference, catalogId: f.catalogId, quantity: 5, itemCostMinor: 1175
  })
  const hash = `#receiving/${purchaseId}/putaway/${secondId}`
  return { ...f, purchaseId, reference, firstId, secondId, hash }
}

async function enterPlacement(task: Locator, bin: { id: string; code: string }, quantity: number) {
  await destination(task).selectOption(bin.id)
  await code(task).fill(bin.code)
  await count(task).fill(String(quantity))
  await expect(confirm(task)).toBeEnabled()
}

async function expectClearedPlacement(task: Locator, selectedDelivery: string, remainder: number) {
  await expect(delivery(task)).toHaveValue(selectedDelivery)
  await expect(destination(task)).toHaveValue('')
  await expect(code(task)).toHaveValue('')
  await expect(count(task)).toHaveValue('')
  await expect(count(task)).toHaveAttribute('max', String(remainder))
  await expect(confirm(task)).toBeDisabled()
}

test('split putaway stays with its selected receipt across partial save, reload and exact replay', async ({ page }) => {
  const f = await splitFixture(page)
  const [original] = await purchases(page, [f.purchaseId])
  const originalFirst = original.deliveries.find(row => row.id === f.firstId)
  const originalSecond = original.deliveries.find(row => row.id === f.secondId)
  expect(original.orderedQuantity).toBe(10)
  expect(originalFirst).toMatchObject({ catalogId: f.catalogId, quantity: 2, intakeQuantity: 2, placements: [] })
  expect(originalSecond).toMatchObject({ catalogId: f.catalogId, quantity: 5, intakeQuantity: 5, placements: [] })

  await page.goto('/#receiving/' + f.purchaseId)
  const task = workflow(page)
  await expect(task.getByRole('heading', { name: f.reference })).toBeVisible()
  await task.getByRole('button', { name: 'Receive', exact: true }).click()
  await expect(task.getByText('3 of 10 ordered units still to receive.')).toBeVisible()
  await task.getByRole('button', { name: 'Put away', exact: true }).click()
  await expect(delivery(task).locator(`option[value="${f.firstId}"]`)).toHaveText(firstReference + ' · 2 in intake')
  await expect(delivery(task).locator(`option[value="${f.secondId}"]`)).toHaveText(secondReference + ' · 5 in intake')
  await delivery(task).selectOption(f.secondId)

  await enterPlacement(task, f.a, 2)
  const firstPlacement = page.waitForResponse(response => isPutaway(response.request()))
  await confirm(task).click()
  const firstReply = await firstPlacement
  expect(firstReply.status()).toBe(200)
  expect(firstReply.request().postDataJSON()).toMatchObject({ deliveryId: f.secondId, locationId: f.a.id, quantity: 2 })
  await expectClearedPlacement(task, f.secondId, 3)
  const resume = page.getByRole('link', { name: /^Resume putaway.*Second parcel$/ })
  await expect(resume).toHaveAttribute('href', f.hash)
  await resume.click()
  await expect(page).toHaveURL(new RegExp(f.hash + '$'))

  await page.setViewportSize({ width: 390, height: 844 })
  await page.reload()
  await expectClearedPlacement(task, f.secondId, 3)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
  await audit(page)

  await enterPlacement(task, f.b, 3)
  let savedBody = ''
  let savedReceipt: { entityId: string; correlationId: string; revision: number } | undefined
  await page.route('**' + putawayPath, async route => {
    savedBody = route.request().postData()!
    const result = await route.fetch()
    try {
      expect(result.status()).toBe(200)
      savedReceipt = await result.json()
    } finally { await result.dispose() }
    await route.abort('connectionreset')
  }, { times: 1 })
  await confirm(task).click()
  const pending = page.getByRole('region', { name: 'Pending confirmations' })
  const retry = pending.getByRole('button', { name: 'Retry command' })
  await expect(retry).toBeVisible()
  const savedCommand = JSON.parse(savedBody)
  expect(savedCommand).toMatchObject({ deliveryId: f.secondId, locationId: f.b.id, quantity: 3 })

  await page.reload()
  await expect(page).toHaveURL(new RegExp(f.hash + '$'))
  await expect(pending).toContainText(savedCommand.commandId)
  const replay = page.waitForResponse(response => isPutaway(response.request()))
  await retry.click()
  const replayReply = await replay
  expect(replayReply.request().postData()).toBe(savedBody)
  expect(replayReply.status()).toBe(200)
  expect(savedReceipt).toBeDefined()
  expect(await replayReply.json()).toEqual(savedReceipt)
  await expect(pending).toHaveCount(0)
  await expect(task.getByText('No units remain for this delivery.', { exact: true })).toBeVisible()
  await expect(confirm(task)).toHaveCount(0)
  await expect(page).toHaveURL(new RegExp(f.hash + '$'))

  const [saved] = await purchases(page, [f.purchaseId])
  expect(saved.deliveries).toHaveLength(2)
  expect(saved.deliveries.find(row => row.id === f.firstId)).toEqual(originalFirst)
  const placed = saved.deliveries.find(row => row.id === f.secondId)!
  expect(placed).toMatchObject({ quantity: 5, intakeQuantity: 0, itemCostMinor: originalSecond!.itemCostMinor })
  expect(Number(placed.itemCostMinor)).toBe(1175)
  expect(placed.placements.map(row => ({ locationId: row.locationId, quantity: row.quantity })))
    .toEqual(expect.arrayContaining([{ locationId: f.a.id, quantity: 2 }, { locationId: f.b.id, quantity: 3 }]))
  expect(placed.placements).toHaveLength(2)

  await page.getByRole('link', { name: /^Inspect receipt.*Second parcel$/ }).click()
  const inspector = page.getByRole('dialog', { name: 'Receipt lot inspector' })
  await expect(inspector.getByRole('heading', { name: secondReference })).toBeVisible()
  await expect(inspector.getByText('USD 11.75', { exact: true })).toBeVisible()
  await expect(inspector.getByRole('region', { name: 'Receipt lot positions' }).getByRole('listitem')).toHaveCount(2)
})

test('reviewing a competing placement refreshes the remainder without selecting the other receipt', async ({ page }) => {
  const f = await splitFixture(page)
  await page.goto('/' + f.hash)
  const task = workflow(page)
  await expectClearedPlacement(task, f.secondId, 5)
  await enterPlacement(task, f.b, 5)

  await page.route('**' + putawayPath, async route => {
    expect(route.request().postDataJSON()).toMatchObject({ deliveryId: f.secondId, expectedRevision: 3, quantity: 5 })
    // A different operator confirms two pieces before the server receives this request.
    await f.write('receiving/putaway', 3, {
      purchaseId: f.purchaseId, deliveryId: f.secondId, catalogId: f.catalogId,
      locationId: f.a.id, confirmedLocationCode: f.a.code, quantity: 2
    })
    const result = await route.fetch()
    try { await route.fulfill({ response: result }) }
    finally { await result.dispose() }
  }, { times: 1 })
  const rejected = page.waitForResponse(response => isPutaway(response.request()))
  await confirm(task).click()
  const rejectedReply = await rejected
  expect(rejectedReply.status()).toBe(409)
  expect(await rejectedReply.json()).toMatchObject({ code: 'revision_conflict' })
  const review = task.getByRole('button', { name: 'Review current balance' })
  await expect(review).toBeVisible()
  await expect(confirm(task)).toBeDisabled()
  await review.click()
  await expectClearedPlacement(task, f.secondId, 3)
  await expect(page).toHaveURL(new RegExp(f.hash + '$'))

  const [current] = await purchases(page, [f.purchaseId])
  expect(current.revision).toBe(4)
  expect(current.deliveries.find(row => row.id === f.secondId)).toMatchObject({
    intakeQuantity: 3, placements: [{ locationId: f.a.id, quantity: 2 }]
  })
  expect(current.deliveries.find(row => row.id === f.firstId)).toMatchObject({ intakeQuantity: 2, placements: [] })

  await enterPlacement(task, f.b, 3)
  const corrected = page.waitForResponse(response => isPutaway(response.request()))
  await confirm(task).click()
  const correctedReply = await corrected
  expect(correctedReply.status()).toBe(200)
  expect(correctedReply.request().postDataJSON()).toMatchObject({ deliveryId: f.secondId, expectedRevision: 4, quantity: 3 })
  await expect(task.getByText('No units remain for this delivery.', { exact: true })).toBeVisible()
  await expect(confirm(task)).toHaveCount(0)
})
