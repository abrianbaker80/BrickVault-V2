import { randomUUID } from 'node:crypto'
import { expect, type Page, type Request } from '@playwright/test'
import type { BinTransferSnapshot } from '../src/api'
import { fixture, open, purchases, stock } from './bin-fixture'
import { test } from './trusted'

const transferPath = '/api/v1/receiving/transfers'
const isTransfer = (request: Request) => request.method() === 'POST' && new URL(request.url()).pathname === transferPath
const movementsPath = (binId: string) => `/api/v1/receiving/bins/${binId}/movements`
const pending = (page: Page) => page.getByRole('region', { name: 'Pending confirmations' })
const destinationLink = (page: Page) => page.getByRole('link', { name: 'Inspect transfer destination', exact: true })
const reason = 'Move four counted pieces with chosen backing'

type TransferReceipt = { commandId: string; entityId: string; correlationId: string; revision: number }

async function prepareTransfer(page: Page) {
  const f = await fixture(page)
  const secondOffer = await f.secondOffer()
  await open(page, f.a)
  const source = stock(page).getByRole('list', { name: 'Receipt layers in this bin' })
    .getByRole('listitem').filter({ hasText: f.paid.purchase })
  await source.getByRole('button', { name: /Transfer stock/ }).click()
  const form = page.getByRole('dialog', { name: 'Transfer stock' })
  await form.getByRole('combobox', { name: 'Destination bin' }).selectOption(f.b.id)
  await form.getByLabel('Confirm source bin code').fill(f.a.code)
  await form.getByLabel('Confirm destination bin code').fill(f.b.code)
  await form.getByLabel('Count moved').fill('4')
  await form.getByLabel('Reason', { exact: true }).fill(reason)
  await form.getByLabel('Move backed units for offer ' + f.firstOffer).fill('1')
  await form.getByLabel('Move backed units for offer ' + secondOffer).fill('2')
  return { ...f, secondOffer, confirm: form.getByRole('button', { name: 'Confirm transfer' }) }
}

type TransferFixture = Awaited<ReturnType<typeof prepareTransfer>>

function verifyBacking(f: TransferFixture, backing: { offerId: string; quantity: number }[]) {
  expect(backing.map(row => [row.offerId, row.quantity]).sort()).toEqual([[f.firstOffer, 1], [f.secondOffer, 2]].sort())
}

async function interruptTransfer(page: Page, f: TransferFixture, commit: boolean) {
  let receipt: TransferReceipt | undefined
  await page.route('**' + transferPath, async route => {
    if (commit) {
      const result = await route.fetch()
      try {
        expect(result.status()).toBe(200)
        receipt = await result.json()
      } finally { await result.dispose() }
    }
    await route.abort('connectionreset')
  }, { times: 1 })
  const sent = page.waitForRequest(isTransfer)
  await f.confirm.click()
  const request = await sent
  const original = request.postData()!
  const command = request.postDataJSON()
  expect(command).toMatchObject({ purchaseId: f.paid.purchaseId, expectedRevision: 6,
    sourcePlacementId: f.position, sourceLocationId: f.a.id, confirmedSourceLocationCode: f.a.code,
    destinationLocationId: f.b.id, confirmedDestinationLocationCode: f.b.code, quantity: 4, reason })
  verifyBacking(f, command.backing)
  await expect(pending(page)).toContainText(command.commandId)
  return { original, commandId: command.commandId as string, receipt }
}

async function reloadPending(page: Page, commandId: string) {
  await page.reload()
  await expect(pending(page)).toContainText(commandId)
  await expect(pending(page).getByRole('button', { name: 'Retry command' })).toBeEnabled()
}

async function retryTooLarge(page: Page, f: TransferFixture, original: string) {
  await page.route('**' + transferPath, async route => {
    expect(route.request().postData()).toBe(original)
    await route.fulfill({ status: 413, json: {
      code: 'request_too_large', message: 'The application rejected the request size.', correlationId: randomUUID()
    } })
  }, { times: 1 })
  const retry = page.waitForResponse(response => isTransfer(response.request()))
  const read = page.waitForResponse(response => new URL(response.url()).pathname === movementsPath(f.a.id))
  await pending(page).getByRole('button', { name: 'Retry command' }).click()
  expect((await retry).status()).toBe(413)
  const history = await read
  expect(history.status()).toBe(200)
  return await history.json() as BinTransferSnapshot
}

async function sourceHistory(page: Page, f: TransferFixture): Promise<BinTransferSnapshot> {
  const response = await page.request.get(movementsPath(f.a.id) + '?quarantine=true&opening=true', { headers: f.headers })
  expect(response.status()).toBe(200)
  return await response.json()
}

function verifyMovement(f: TransferFixture, history: BinTransferSnapshot, receipt: TransferReceipt) {
  expect(history.complete).toBe(true)
  expect(history.location.id).toBe(f.a.id)
  expect(history.movements).toHaveLength(1)
  const [movement] = history.movements
  expect(movement).toMatchObject({ id: receipt.entityId, commandId: receipt.commandId, correlationId: receipt.correlationId,
    sourcePlacementId: f.position, purchaseId: f.paid.purchaseId, deliveryId: f.paid.deliveryId,
    sourceLocationId: f.a.id, destinationLocationId: f.b.id, quantity: 4, reason })
  verifyBacking(f, movement.backing)
  return movement
}

test('a 413 retry confirms a committed partial transfer from its exact source history', async ({ page }) => {
  const f = await prepareTransfer(page)
  const command = await interruptTransfer(page, f, true)
  expect(command.receipt).toBeDefined()
  // Keep the recovery reader independent of a bin inspector's background refresh.
  await page.goto('/#receiving')
  await reloadPending(page, command.commandId)

  const history = await retryTooLarge(page, f, command.original)
  const move = verifyMovement(f, history, command.receipt!)
  await expect(pending(page)).toHaveCount(0)
  await expect(page.getByText('Correlation ID ' + move.correlationId, { exact: true })).toBeVisible()
  await expect(destinationLink(page)).toHaveAttribute('href', '#inventory/' + move.destinationPlacementId)
  verifyMovement(f, await sourceHistory(page, f), command.receipt!)
  await destinationLink(page).click()
  const timeline = page.getByRole('region', { name: 'Position timeline' })
  await expect(timeline).toContainText('Transferred in')
  await expect(timeline).toContainText('+4 on hand')
  await expect(timeline).toContainText('+3 backed by offers')
  await expect(timeline.getByRole('link', { name: 'Inspect source position' })).toHaveAttribute('href', '#inventory/' + f.position)
  await timeline.getByText('Event references').click()
  await expect(timeline).toContainText(command.receipt!.correlationId)
})

test('a 413 without a movement leaves the original pending while it can still commit', async ({ page }) => {
  const f = await prepareTransfer(page)
  const command = await interruptTransfer(page, f, false)
  await page.goto('/#receiving')
  await reloadPending(page, command.commandId)

  const absent = await retryTooLarge(page, f, command.original)
  expect(absent.complete).toBe(true)
  expect(absent.movements).toHaveLength(0)
  expect(absent.positions.find(row => row.layer.placementId === f.position)).toMatchObject({ purchaseRevision: 6 })
  await expect(pending(page)).toContainText(command.commandId)
  await expect(destinationLink(page)).toHaveCount(0)
  await reloadPending(page, command.commandId)

  // Release the delayed original using exactly the bytes recorded by Workbench.
  const committed = await page.request.post(transferPath, {
    headers: { ...f.headers, 'Content-Type': 'application/json' }, data: command.original
  })
  expect(committed.status()).toBe(200)
  const receipt: TransferReceipt = await committed.json()
  expect(receipt).toMatchObject({ commandId: command.commandId, revision: 7 })
  const move = verifyMovement(f, await retryTooLarge(page, f, command.original), receipt)
  await expect(pending(page)).toHaveCount(0)
  await expect(destinationLink(page)).toHaveAttribute('href', '#inventory/' + move.destinationPlacementId)

  const [purchase] = await purchases(page, [f.paid.purchaseId])
  expect(purchase.revision).toBe(7)
  const placed = purchase.deliveries.find(row => row.id === f.paid.deliveryId)!.placements
  expect(placed.find(row => row.id === f.position)?.quantity).toBe(2)
  expect(placed.filter(row => row.id === move.destinationPlacementId)).toMatchObject([{ locationId: f.b.id, quantity: 4 }])
  verifyMovement(f, await sourceHistory(page, f), receipt)
})

for (const defect of ['swapped backing', 'partial history']) {
  test('a 413 cannot confirm a transfer from ' + defect, async ({ page }) => {
    const f = await prepareTransfer(page)
    const command = await interruptTransfer(page, f, true)
    expect(command.receipt).toBeDefined()
    await page.goto('/#receiving')
    await reloadPending(page, command.commandId)
    const path = movementsPath(f.a.id)
    await page.route(url => url.pathname === path, async route => {
      const source = await route.fetch()
      try {
        const history: BinTransferSnapshot = await source.json()
        const move = verifyMovement(f, history, command.receipt!)
        const json = defect === 'partial history' ? { ...history, complete: false } : {
          ...history, movements: [{ ...move, backing: move.backing.map(row => ({
            ...row, quantity: row.offerId === f.firstOffer ? 2 : 1
          })) }]
        }
        await route.fulfill({ response: source, json })
      } finally { await source.dispose() }
    }, { times: 1 })

    await retryTooLarge(page, f, command.original)
    await expect(pending(page)).toContainText(command.commandId)
    await expect(destinationLink(page)).toHaveCount(0)
    await expect(page.getByText('Correlation ID ' + command.receipt!.correlationId, { exact: true })).toHaveCount(0)
    await reloadPending(page, command.commandId)
    verifyMovement(f, await sourceHistory(page, f), command.receipt!)
  })
}

test('whole-position recovery checks the inbound allocation after the original source emptied', async ({ page }) => {
  const f = await prepareTransfer(page)
  const form = page.getByRole('dialog', { name: 'Transfer stock' })
  await form.getByLabel('Count moved').fill('6')
  await form.getByRole('checkbox', { name: /Move the whole position/ }).check()
  let original = ''
  let receipt!: TransferReceipt
  await page.route('**' + transferPath, async route => {
    original = route.request().postData()!
    expect(JSON.parse(original)).toMatchObject({ quantity: 6, backing: [], moveAllBacking: true })
    const response = await route.fetch()
    try {
      expect(response.status()).toBe(200)
      receipt = await response.json()
    } finally { await response.dispose() }
    await route.abort('connectionreset')
  }, { times: 1 })
  await f.confirm.click()
  await expect(pending(page)).toBeVisible()
  await page.goto('/#receiving')
  await reloadPending(page, receipt.commandId)
  const inboundPath = movementsPath(f.b.id)
  await page.route(url => url.pathname === inboundPath, async route => {
    const result = await route.fetch()
    try {
      const history: BinTransferSnapshot = await result.json()
      const incoming = history.movements.find(row => row.commandId === receipt.commandId)!
      expect(incoming.backing).toHaveLength(2)
      incoming.backing[0].quantity--
      await route.fulfill({ response: result, json: history })
    } finally { await result.dispose() }
  }, { times: 1 })
  await retryTooLarge(page, f, original)
  await expect(page.getByRole('alert')).toContainText('Reconnect to verify the original command')
  await reloadPending(page, receipt.commandId)
  const source = await retryTooLarge(page, f, original)
  await expect(destinationLink(page)).toHaveAttribute('href', '#inventory/' + receipt.entityId)
  await expect(pending(page)).toHaveCount(0)
  expect(source.positions.some(row => row.layer.placementId === f.position)).toBe(false)
  expect(source.movements).toHaveLength(1)
  expect(source.movements[0].backing.reduce((total, row) => total + row.quantity, 0)).toBe(5)
})

test('an incorrect transfer revision cannot dismiss the journal or link a new destination', async ({ page }) => {
  const f = await prepareTransfer(page)
  let saved!: TransferReceipt
  await page.route('**' + transferPath, async route => {
    const result = await route.fetch()
    try {
      expect(result.status()).toBe(200)
      saved = await result.json()
      await route.fulfill({ response: result, json: { ...saved, revision: saved.revision + 1 } })
    } finally { await result.dispose() }
  }, { times: 1 })
  await f.confirm.click()
  await expect(pending(page)).toBeVisible()
  await expect(destinationLink(page)).toHaveCount(0)
  await reloadPending(page, saved.commandId)
  await pending(page).getByRole('button', { name: 'Retry command' }).click()
  await expect(destinationLink(page)).toHaveAttribute('href', '#inventory/' + saved.entityId)
  await expect(pending(page)).toHaveCount(0)
  verifyMovement(f, await sourceHistory(page, f), saved)
})
