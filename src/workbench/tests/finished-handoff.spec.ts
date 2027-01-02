import { expect } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import type { components } from '../src/schema'
import { signIn, audit } from './bin-fixture'
import { test } from './trusted'

type Schema = components['schemas']

test('confirms and recovers a finished parcel handoff using the current postage and buyer claim', async ({ page }) => {
  const orderId = '71061', path = '/api/v1/fulfillment/orders/' + orderId
  const parcelId = randomUUID(), handoffId = randomUUID()
  const label = { documentId: randomUUID(), carrier: 'Training carrier', service: 'Tracked parcel',
    trackingNumber: 'TRAIN-0410', purchaseReference: 'TRAINING-LABEL' }
  const carton = 'TRAIN-CARTON', tote = 'TRAIN-TOTE'
  const item: Schema['FinishedFulfillmentSource'] = {
    inventoryId: '9007199254741011', positionId: randomUUID(), eventId: randomUUID(), bindingId: randomUUID(),
    locationId: randomUUID(), binCode: 'FIN-03', reserved: true, review: false, inspectionRequired: false,
    pickId: randomUUID(), toteCode: tote, packId: randomUUID(), parcelId, parcelLabel: carton,
    catalog: { id: randomUUID(), revision: 1, itemType: 'set', itemNumber: 'TRAIN-1', variant: null, name: 'Training hall',
      colorId: null, colorState: 'not-applicable', condition: 'used', completeness: 'complete', source: 'Fictional intake',
      license: 'operator-owned', mapping: 'confirmed', integrationEligible: true },
    setContents: { includesBox: true, includesInstructions: false },
  }
  let supported = false, postage = true, quantity = 1, handed = false, foreignPosition = false
  const attempts: Schema['FulfillmentCommand'][] = []
  let receipt: Schema['FulfillmentReceipt'] | undefined
  const checkHeaders = (headers: Record<string, string>) => {
    expect(headers['x-brickvault-finished-handoff']).toBe('1')
    expect(headers['x-brickvault-handoff-labels']).toBe('1')
    expect(headers['x-brickvault-finished-fulfillment']).toBe('3')
  }
  await page.route(url => url.pathname === path, async route => {
    const response = await route.fetch(), detail: Schema['FulfillmentOrderDetail'] = await response.json()
    Object.assign(detail.order, { revision: 1, pickup: false, providerStatus: 'PAID',
      nextAction: handed ? 'dispatch' : 'review-line' })
    detail.lines = [{ ...detail.lines[0], inventoryId: item.inventoryId, itemNumber: item.catalog!.itemNumber,
      quantity: 1, shortfall: 0, reserved: handed ? 0 : 1, sources: [], finished: handed ? undefined : item }]
    await route.fulfill({ response, json: detail })
  })
  await page.route(url => url.pathname === path + '/custody', async route => {
    checkHeaders(route.request().headers())
    expect(route.request().headers()['x-brickvault-finished-manifest']).toBe('1')
    const response = await route.fetch(), custody: Schema['FulfillmentCustodyPage'] = await response.json()
    const handedAt = '2026-04-18T07:45:00Z'
    const shipped: Schema['ShippedBuild'] = { handoffId, handedAt, orderRevision: 1, packId: item.packId!,
      positionId: foreignPosition ? randomUUID() : item.positionId, inventoryId: item.inventoryId, itemName: item.catalog!.name,
      itemNumber: item.catalog!.itemNumber, condition: 'U', trackingNumber: label.trackingNumber,
      variantDetails: 'Complete · Box included · No instructions' }
    const event = { parcelId, commandId: null, toteCode: tote, orderRevision: 1, observedCondition: null,
      reason: null, evidence: null, recordedAt: handedAt }
    const history: Schema['FulfillmentHistory'][] = [
      { ...event, action: 'handoff', id: handoffId, version: 3, inventoryId: null, positionId: null },
      { ...event, action: 'finished-pack', id: item.packId!, version: 2, inventoryId: item.inventoryId, positionId: item.positionId },
    ]
    Object.assign(custody, { orderRevision: 1, events: handed ? history : history.slice(1), costs: [], providerStatus: 'PAID', version: handed ? 3 : 2, current: true,
      finished: handed ? undefined : [item], finishedHandoff: supported ? true : undefined, balances: [], sources: [],
      parcels: [{ id: parcelId, label: carton, toteCode: tote, packVersion: 2, packedQuantity: quantity,
        shippedBuilds: handed ? [shipped] : undefined,
        handoffEventId: handed ? handoffId : null, handoffLabels: postage && !handed ? [label] : [] }] })
    await route.fulfill({ response, json: custody })
  })
  await page.route(url => url.pathname === path + '/custody/commands', async route => {
    checkHeaders(route.request().headers())
    const body: Schema['FulfillmentCommand'] = route.request().postDataJSON()
    expect(body).toEqual({ commandId: expect.any(String), action: 'handoff', parcelId, parcelLabel: carton,
      toteCode: tote, expectedOrderRevision: 1, expectedVersion: 2, expectedPackVersion: 2,
      postageDocumentId: label.documentId, reason: 'Fictional carrier collection', evidence: 'Matched the attached label' })
    attempts.push(body)
    if (attempts.length === 1) {
      postage = false
      await route.fulfill({ status: 409, json: { code: 'fulfillment_blocked',
        message: 'The current postage label changed.', correlationId: randomUUID() } })
      return
    }
    receipt = { kind: 'fulfillment-custody', commandId: body.commandId, entityId: handoffId, revision: 3, correlationId: randomUUID() }
    handed = true
    await route.abort('connectionreset')
  })
  await page.route('**/api/v1/fulfillment/commands/*', async route => {
    expect(route.request().url().endsWith('/' + receipt?.commandId)).toBe(true)
    await route.fulfill({ json: receipt })
  })

  await page.goto('/#fulfillment/' + orderId + '/custody')
  await signIn(page)
  const parcel = page.getByRole('region', { name: 'Parcels', exact: true }).getByRole('article')
  const open = parcel.getByRole('button', { name: 'Record carrier handoff' })
  const refresh = page.getByRole('button', { name: 'Refresh', exact: true })
  const form = page.getByRole('region', { name: 'Custody confirmation' })
  const submit = form.getByRole('button', { name: 'Record carrier handoff' })
  const fill = async () => {
    await form.getByLabel('Postage label on this parcel').selectOption(label.documentId)
    await form.getByLabel('Confirm order number').fill(orderId)
    await form.getByLabel('Tote code').fill(tote)
    await form.getByLabel('Confirm parcel label').fill(carton)
    await form.getByLabel('Reason').fill('Fictional carrier collection')
    await form.getByLabel('Observed evidence').fill('Matched the attached label')
  }
  await expect(parcel).toContainText('Carrier handoff is on hold while this parcel contains a finished item.')
  await expect(open).toHaveCount(0)
  supported = true
  postage = false
  await refresh.click()
  await expect(parcel).toContainText('Verify postage for this parcel')
  await expect(open).toHaveCount(0)
  postage = true
  quantity = 2
  await refresh.click()
  await expect(parcel).toContainText('The packed contents could not be verified.')
  await expect(open).toHaveCount(0)
  quantity = 1
  await refresh.click()
  await open.click()
  await expect(form.getByRole('list', { name: 'Finished items in this handoff' })).toContainText('Training hall')
  await expect(form.getByLabel('Postage label on this parcel')).toHaveValue('')
  await expect(submit).toBeDisabled()
  await fill()
  item.eventId = randomUUID()
  await refresh.click()
  await expect(form).toHaveCount(0)
  await expect(page.getByRole('status').filter({ hasText: 'Parcel details changed' })).toBeVisible()
  expect(attempts).toHaveLength(0)

  await open.click()
  await expect(form.getByLabel('Confirm parcel label')).toHaveValue('')
  await fill()
  await submit.click()
  await expect(form).toHaveCount(0)
  await expect(parcel).toContainText('Verify postage for this parcel')
  expect(attempts).toHaveLength(1)
  postage = true
  await refresh.click()
  await open.click()
  await page.setViewportSize({ width: 320, height: 760 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await audit(page)
  await fill()
  await submit.click()
  const pending = page.getByRole('region', { name: 'Pending fulfillment command' })
  await expect(pending).toBeVisible()
  await page.reload()
  await expect(pending).toBeVisible()
  await expect(parcel).toContainText('1 on the handoff manifest')
  await expect(open).toHaveCount(0)
  await pending.getByRole('button', { name: 'Check saved command' }).click()
  await expect(pending).toHaveCount(0)
  await expect(page.getByText('Saved receipt confirmed. ' + receipt!.commandId)).toBeVisible()
  await expect(page.getByText('Reading custody…')).toHaveCount(0)
  await expect(page.getByRole('alert')).toHaveCount(0)
  await expect(parcel.getByRole('heading')).toContainText('Handed to carrier')
  await expect(page.getByRole('region', { name: 'Finished item reservations' })).toHaveCount(0)
  const manifest = parcel.getByRole('list', { name: 'Finished items shipped' })
  await expect(manifest).toContainText('TRAIN-1 · Training hall')
  await expect(manifest).toContainText('Used · Complete · Box included · No instructions')
  await expect(manifest).toContainText('Lot ' + item.inventoryId + ' · Tracking ' + label.trackingNumber)
  await manifest.getByText('Shipment details', { exact: true }).click()
  await expect(manifest).toContainText('Pack ' + item.packId)
  const costs = page.getByRole('region', { name: 'Item cost movements' })
  await expect(costs.getByRole('link', { name: 'Profitability' })).toHaveAttribute('href', '#financials')
  await expect(costs).not.toContainText('No receipt costs')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await audit(page)
  foreignPosition = true
  // A rejected custody read can surface before its parallel order request completes.
  const refreshedOrder = page.waitForResponse(response => new URL(response.url()).pathname === path && response.ok())
  await Promise.all([refreshedOrder, refresh.click()])
  await expect(page.getByRole('alert').filter({ hasText: 'could not verify the server response' }).first()).toBeVisible()
  await expect(manifest).toHaveCount(0)
  await expect(open).toHaveCount(0)
  expect(attempts).toHaveLength(2)
})
