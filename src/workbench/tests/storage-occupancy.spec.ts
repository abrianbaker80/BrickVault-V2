import { expect as configured } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { audit, fixture } from './bin-fixture'
import { test } from './trusted'
import type { Occupancy } from '../src/storageOccupancy'

const expect = configured.configure({ timeout: 12000 })
const path = '/api/v1/storage-rules/occupancy'

test('Locations browses weighted cabinet occupancy and reads bin-specific lock choices on demand', async ({ page, context }) => {
  test.setTimeout(90000)
  const f = await fixture(page)
  const cabinet = 'Training cabinet ' + f.a.code
  await f.write('catalog', 0, {
    itemNumber: 'BIN-' + f.a.code.slice(2), itemType: 'part', name: 'Alternate name ' + f.a.code,
    variant: 'a', colorState: 'known', colorId: 7, condition: 'used', completeness: 'complete',
    source: 'Operator bin qualification', license: 'operator-owned', mapping: 'confirmed'
  })
  const second = await f.write('catalog', 0, {
    itemNumber: f.b.code + '-TRAINING', itemType: 'part', name: 'Smaller holding ' + f.b.code,
    variant: null, colorState: 'known', colorId: 12, condition: 'used', completeness: 'complete',
    source: 'Operator bin qualification', license: 'operator-owned', mapping: 'confirmed'
  })
  const purchaseId = await f.write('receiving/purchases', 0, {
    reference: 'Occupancy ' + f.a.code, source: 'Fictional supplier', currency: 'USD', orderedQuantity: 1, pendingChargeMinor: null
  })
  const deliveryId = await f.write('receiving/deliveries', 1, {
    purchaseId, reference: 'Lock choice quantity', quantity: 1, catalogId: second, itemCostMinor: null
  })
  await f.write('receiving/putaway', 2, { purchaseId, deliveryId, catalogId: second, locationId: f.a.id,
    confirmedLocationCode: f.a.code, quantity: 1 })
  async function saveSettings(kind: 'bins' | 'items', fields: object) {
    const response = await page.request.post('/api/v1/storage-rules/' + kind, { headers: f.headers, data: {
      commandId: randomUUID(), expectedVersion: 0, ...fields
    } })
    expect(response.status(), await response.text()).toBe(200)
  }
  for (const catalogId of [f.catalogId, second]) {
    await saveSettings('items', { catalogId, catalogRevision: 1, lengthMm: 10, widthMm: 10, heightMm: 10,
      loosePercent: 65, stackedPercent: 65, keepUpright: false })
  }
  for (const [bin, drawer, slot, size] of [[f.a, 1, 1, 25], [f.b, 1, 2, 40], [f.empty, 2, 1, null]] as const) {
    await saveSettings('bins', { locationId: bin.id, locationRevision: 1, cabinet: bin === f.b ? cabinet.toUpperCase() : cabinet, drawer, slot, sortOrder: 0,
      storageType: 'part', condition: 'any', mixParts: null, mixColors: null, mixConditions: null,
      separateSpace: false, skuLimit: null, lengthMm: size, widthMm: size, heightMm: size })
  }
  const requested: string[] = []
  page.on('request', request => {
    const url = new URL(request.url())
    if (url.pathname === path) requested.push(url.searchParams.get('locationId') ?? 'all')
  })
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  const browser = page.getByRole('region', { name: 'Storage capacity browser' })
  await expect(browser).toHaveCount(0)
  expect(requested).toEqual([])
  const first = page.waitForResponse(response => new URL(response.url()).pathname === path)
  await page.getByText('Browse storage capacity', { exact: true }).click()
  const snapshot: Occupancy = await (await first).json()
  const group = browser.getByRole('listitem').filter({ has: page.getByRole('button', { name: cabinet, exact: true }) })
  await expect(group).toContainText('Fill unknown')
  await expect(group).toContainText('1 bin with unknown fill')
  await group.getByRole('button', { name: cabinet, exact: true }).click()
  const drawer = browser.getByRole('listitem').filter({ has: page.getByRole('button', { name: 'Drawer 1', exact: true }) })
  const measured = snapshot.bins.filter(bin => bin.cabinet?.toUpperCase() === cabinet.toUpperCase() && bin.drawer === 1)
  expect(measured).toHaveLength(2)
  const weighted = measured.reduce((n, bin) => n + bin.knownMl, 0) /
    measured.reduce((n, bin) => n + (bin.capacityMl ?? 0), 0) * 100
  await expect(drawer.getByRole('meter', { name: 'Physical fill' })).toHaveAttribute('aria-valuenow', String(weighted))
  await expect(drawer).toContainText('12 pieces')
  await expect(drawer).toContainText('Bin lots 2 new / 1 used / 0 unknown')
  await drawer.getByRole('button', { name: 'Drawer 1', exact: true }).click()
  await browser.getByLabel('Search capacity').fill('Slot 1')
  await browser.getByLabel('Storage type').selectOption('minifigure')
  await expect(browser).toContainText('No locations match')
  await browser.getByLabel('Storage type').selectOption('part')
  const bin = browser.getByRole('button', { name: new RegExp('^' + f.a.code) })
  await expect(bin).toBeVisible()
  await expect(browser.getByRole('button', { name: new RegExp('^' + f.b.code) })).toHaveCount(0)

  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await audit(page)
  await bin.click()
  const inspector = page.getByRole('dialog', { name: f.a.name })
  const locationPath = (url: URL) => url.pathname === path && url.searchParams.get('locationId') === f.a.id
  await page.route(locationPath, async route => {
    const response = await route.fetch()
    const result: Occupancy = await response.json()
    result.bins[0].location.revision++
    await route.fulfill({ response, json: result })
    await response.dispose()
  }, { times: 1 })
  await inspector.getByText('Measured capacity', { exact: true }).click()
  const detail = inspector.getByRole('region', { name: 'Measured bin capacity' })
  await expect(detail).toContainText('The bin changed.')
  await expect(detail.getByRole('meter')).toHaveCount(0)
  await detail.getByRole('button', { name: 'Retry measured capacity' }).click()
  await expect(detail.getByRole('meter')).toBeVisible()
  await expect(detail).toContainText('10 pieces')
  await inspector.getByText('Storage settings', { exact: true }).click()
  const settings = inspector.getByRole('form', { name: 'Bin storage settings' })
  await settings.getByLabel('Usable length (mm)').fill('50')
  await settings.getByRole('button', { name: 'Save bin settings' }).click()
  await expect(settings).toContainText('Storage settings saved.')
  await expect(detail).toContainText('31.3 mL capacity')
  await expect(detail.getByRole('meter')).toHaveAttribute('aria-valuenow', '49.23')

  const locks = inspector.getByRole('region', { name: 'Bin lock', exact: true })
  await locks.getByRole('button', { name: 'Set bin lock' }).click()
  const ranked = locks.getByRole('button', { name: /pieces? in this bin/ })
  await expect(ranked).toHaveCount(2)
  await expect(ranked.first()).toContainText('9 pieces in this bin')
  const find = locks.getByRole('searchbox', { name: 'Find a part' })
  for (const name of ['Alternate name ' + f.a.code, f.item]) {
    await find.fill(name)
    await expect(ranked).toHaveCount(1)
    await expect(ranked.first()).toContainText('9 pieces in this bin')
  }
  await find.fill('Color ID 12')
  await expect(ranked).toHaveCount(1)
  await expect(ranked.first()).toContainText('Smaller holding')
  await locks.getByRole('button', { name: 'Cancel' }).click()
  expect(requested).toContain(f.a.id)

  await context.setOffline(true)
  try {
    await expect(detail).toContainText('Connect to read measured capacity.')
    await expect(detail.getByRole('meter')).toHaveCount(0)
  } finally {
    await context.setOffline(false)
  }
})
