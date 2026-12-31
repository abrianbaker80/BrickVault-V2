import { expect, type Page } from '@playwright/test'
import { test } from './trusted'
import { fixture, purchases } from './bin-fixture'
import { partOutLink } from '../src/countLinks'

async function openSetCount(page: Page) {
  const f = await fixture(page)
  const setNumber = 'COUNT-' + f.a.code
  const catalogId = await f.write('catalog', 0, { itemType: 'set', itemNumber: setNumber, variant: null,
    name: 'Training station', colorState: 'not-applicable', colorId: null, condition: 'new', completeness: 'complete',
    source: 'Training catalog', license: 'operator-owned', mapping: 'confirmed' })
  const purchaseId = await f.write('receiving/purchases', 0, { reference: setNumber, source: 'Training receipt',
    currency: 'USD', orderedQuantity: 2, pendingChargeMinor: null })
  const setContents = { includesBox: true, includesInstructions: true }
  const deliveryId = await f.write('receiving/deliveries', 1, { purchaseId, reference: 'Two training sets',
    catalogId, quantity: 2, itemCostMinor: 1000, setContents })
  const position = await f.write('receiving/putaway', 2, { purchaseId, deliveryId, catalogId,
    locationId: f.a.id, confirmedLocationCode: f.a.code, quantity: 2, setContents })
  const before = await purchases(page, [purchaseId])
  const writes: string[] = []
  page.on('request', request => {
    if (request.method() !== 'GET' && request.url().includes('/api/v1/receiving/')) writes.push(request.url())
  })
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await page.goto('/' + partOutLink(position))
  await page.getByLabel('Input units consumed').fill('2')
  await expect(page.getByText('Consumed input cost', { exact: true })).toBeVisible()
  await page.locator('summary').filter({ hasText: /^Set contents/ }).click()
  const panel = page.getByRole('region', { name: 'Set contents review' })
  await panel.getByLabel('List source and version').fill('Training station parts list, edition 1')
  await panel.getByLabel('List date').fill('2025-01-01')
  await panel.getByLabel('Right to use this list').selectOption('operator-owned')
  const number = 'BIN-' + f.a.code.slice(2)
  const row = (color: number) => '<ITEM><ITEMTYPE>P</ITEMTYPE><ITEMID>' + number + '</ITEMID><COLOR>' +
    color + '</COLOR><QTY>3</QTY><CONDITION>N</CONDITION></ITEM>'
  async function load(xml: string) {
    await panel.getByLabel('Contents XML').setInputFiles({ name: 'training.xml', mimeType: 'application/xml', buffer: Buffer.from(xml) })
    const confirm = panel.getByRole('checkbox', { name: /This file describes one/ })
    await expect(confirm).not.toBeChecked()
    await confirm.check()
    await panel.getByRole('button', { name: 'Load contents for 2 sets' }).click()
  }
  async function unchanged() {
    expect(writes).toEqual([])
    expect(await purchases(page, [purchaseId])).toEqual(before)
    await expect(page.getByRole('button', { name: 'Record part-out', exact: true })).toBeDisabled()
  }
  return { f, row, load, panel, unchanged }
}

test('rejects malformed and duplicate lists and leaves a wrong-color part unresolved', async ({ page }) => {
  const { row, load, panel, unchanged } = await openSetCount(page)
  await load('<INVENTORY>' + row(7))
  await expect(panel.getByRole('alert')).toContainText('well-formed')
  await expect(panel.getByRole('group', { name: 'Physical count' })).toHaveCount(0)
  await load('<INVENTORY>' + row(7) + row(7) + '</INVENTORY>')
  await expect(panel.getByRole('alert')).toContainText('Duplicate item')
  await expect(panel.getByRole('group', { name: 'Physical count' })).toHaveCount(0)
  await load('<INVENTORY>' + row(8) + '</INVENTORY>')
  const line = panel.getByRole('group', { name: /^Line 1 ·/ })
  await expect(line).toContainText('color 8')
  await expect(line).toContainText('No eligible match')
  await expect(line.getByLabel('Catalog match').locator('option')).toHaveCount(1)
  await expect(line.getByRole('button', { name: 'Use expected 6' })).toBeDisabled()
  await line.getByLabel('Counted').fill('6')
  await expect(panel.getByRole('button', { name: 'Use counted pieces' })).toBeDisabled()
  await unchanged()
})

test('requires an explicit variant and renews the catalog choice after resuming a two-set count', async ({ page }) => {
  const { f, row, load, panel, unchanged } = await openSetCount(page)
  await load('<INVENTORY>' + row(7) + '</INVENTORY>')
  const line = panel.getByRole('group', { name: /^Line 1 ·/ })
  const match = line.getByLabel('Catalog match')
  const expected = line.getByRole('button', { name: 'Use expected 6' })
  const apply = panel.getByRole('button', { name: 'Use counted pieces' })
  await expect(line).toContainText('3 per set')
  await expect(panel).toContainText('0 counted of 6 expected')
  await expect(match).toHaveValue('')
  await expect(match.locator('option')).toHaveCount(2)
  await line.getByLabel('Counted').fill('0')
  await panel.getByLabel('Find an extra part or figure').fill(f.item)
  await panel.getByLabel('Extra catalog item').selectOption(f.catalogId)
  await expect(panel.getByRole('button', { name: 'Add extra item' })).toBeDisabled()
  await expect(panel).toContainText('Choose the exact variant on line 1')
  await expect(apply).toBeDisabled()
  await expect(expected).toBeDisabled()
  await match.selectOption(f.catalogId)
  await expected.click()
  await expect(line.getByLabel('Counted')).toHaveValue('6')
  await expect(panel).toContainText('6 counted of 6 expected')
  await expect(apply).toBeEnabled()
  await panel.getByRole('button', { name: 'Save progress' }).click()
  await expect(panel).toContainText('Count saved on this browser')

  await f.revise()
  await page.reload()
  const units = page.getByLabel('Input units consumed')
  await expect(units).toHaveValue('')
  await panel.getByRole('button', { name: /Resume count · 2 sets/ }).click()
  await expect(units).toHaveValue('2')
  await expect(line).toContainText('Catalog record changed')
  await expect(match).toHaveValue('')
  await expect(match.locator('option').filter({ hasText: 'Reidentified plate' })).toContainText('rev 2')
  await expect(expected).toBeDisabled()
  await expect(apply).toBeDisabled()
  await match.selectOption(f.catalogId)
  await expect(line.getByLabel('Counted')).toHaveValue('')
  await expect(apply).toBeDisabled()
  await expected.click()
  await expect(apply).toBeEnabled()
  await unchanged()
})

test('resumed counts keep costs, refresh occupied bins and require a new physical scan', async ({ page }) => {
  const { f, row, load, panel } = await openSetCount(page)
  await f.write('locations/capacities', 1, { locationId: f.b.id, pieceLimit: 4, reason: 'Two slots available' })
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await load('<INVENTORY>' + row(7) + '</INVENTORY>')
  const line = panel.getByRole('group', { name: /^Line 1 ·/ })
  await line.getByLabel('Catalog match').selectOption(f.catalogId)
  await line.getByLabel('Counted').fill('2')
  const apply = panel.getByRole('button', { name: 'Use counted pieces' })
  await apply.click()
  const output = page.getByRole('group', { name: 'Output 1', exact: true })
  const find = output.getByRole('button', { name: 'Find a bin' })
  const bins = output.getByRole('region', { name: 'Suggested output bins' })
  const b = bins.getByRole('button', { name: new RegExp(f.b.code) })
  const scan = output.getByLabel('Confirm output bin code')
  await find.click()
  await b.click()
  await scan.fill(f.b.code)
  await output.getByLabel('Output cost basis').selectOption('known')
  await output.getByLabel('Assigned cost').fill('10')
  await panel.getByRole('button', { name: 'Save progress' }).click()
  await expect(panel).toContainText('Count saved on this browser')
  await f.write('receiving/putaway', 3, { purchaseId: f.unknown.purchaseId, deliveryId: f.unknown.deliveryId,
    catalogId: f.catalogId, locationId: f.b.id, confirmedLocationCode: f.b.code, quantity: 1 })
  await page.reload()
  await panel.getByRole('button', { name: /Resume count · 2 sets/ }).click()
  await expect(line.getByLabel('Counted')).toHaveValue('2')
  await apply.click()
  await expect(output.getByLabel('Assigned cost')).toHaveValue('10')
  await expect(scan).toHaveValue('')
  await expect(page.getByRole('region', { name: 'Combined output capacity' })).toContainText('1 space')
  await find.click()
  const a = bins.getByRole('button', { name: new RegExp(f.a.code) })
  await expect(a).toBeVisible()
  await expect(b).toHaveCount(0)
  await a.click()
  await expect(output.getByRole('combobox', { name: 'Output bin', exact: true })).toHaveValue(f.a.id)
  await expect(scan).toHaveValue('')
  await expect(page.getByRole('button', { name: 'Record part-out', exact: true })).toBeDisabled()
})
