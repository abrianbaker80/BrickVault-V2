import { expect, type Page } from '@playwright/test'
import { test } from './trusted'
import { quote } from './guide-quote'
import { audit, fixture, purchases, duringBackgroundRead } from './bin-fixture'
import { partOutLink } from '../src/countLinks'

async function receiveSet(page: Page, verified = true, additional = 0) {
  const f = await fixture(page)
  const common = { variant: null, condition: 'new', completeness: 'complete', source: 'Training catalog',
    license: 'operator-owned', mapping: 'confirmed' }
  const catalogId = await f.write('catalog', 0, { ...common, itemType: 'set', itemNumber: 'STATION-' + f.a.code,
    name: 'Station', colorState: 'not-applicable', colorId: null })
  const wheel = await f.write('catalog', 0, { ...common, itemType: 'part', itemNumber: 'WHEEL-' + f.a.code,
    name: 'Wheel', colorState: 'known', colorId: 1 })
  const axle = (i: number) => ({ ...common, itemType: 'part', itemNumber: 'AXLE-' + i + '-' + f.a.code,
    name: 'Axle ' + i, colorState: 'known', colorId: 1 })
  const others: string[] = []
  for (let i = 0; i < additional; i++) others.push(await f.write('catalog', 0, axle(i)))
  const purchaseId = await f.write('receiving/purchases', 0, { reference: 'STATION-' + f.a.code,
    source: 'Training receipt', currency: 'USD', orderedQuantity: 2, pendingChargeMinor: null })
  const contents = verified ? { setContents: { includesBox: true, includesInstructions: true } } : {}
  const deliveryId = await f.write('receiving/deliveries', 1, { purchaseId, reference: 'One carton',
    catalogId, quantity: 2, itemCostMinor: verified ? 1000.1 : null, ...(verified ? { amountScaleVersion: 2 } : {}), ...contents })
  const position = await f.write('receiving/putaway', 2, { purchaseId, deliveryId, catalogId,
    locationId: f.a.id, confirmedLocationCode: f.a.code, quantity: 2, ...contents })
  const before = await purchases(page, [purchaseId])
  const writes: string[] = []
  page.on('request', req => {
    if (req.method() === 'POST' && req.url().includes('/api/v1/receiving/')) writes.push(req.url())
  })
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await page.goto('/' + partOutLink(position))
  const start = page.getByText('Compare intact and part-out resale', { exact: true })
  await start.focus()
  await page.keyboard.press('Enter')
  const panel = page.getByRole('region', { name: 'Set resale comparison' })
  await expect(panel).toContainText('Enter the number of sets under Input units consumed')
  await page.getByLabel('Input units consumed').fill('2')
  const compare = panel.getByRole('button', { name: 'Compare reviewed quantities' })
  await expect(compare).toBeVisible()
  async function add(index: number, item: string, units: string, accepted = true) {
    if (index > 1) await page.getByRole('button', { name: 'Add another output' }).click()
    const line = page.getByRole('group', { name: 'Output ' + index, exact: true })
    await line.getByLabel('Output item').selectOption(item)
    await line.getByLabel('Output quantity').fill(units)
    await line.getByLabel('Output disposition').selectOption(accepted ? 'stock' : 'retained')
    return line
  }
  async function unchanged() {
    expect(writes).toEqual([])
    expect(await purchases(page, [purchaseId])).toEqual(before)
    await expect(page.getByRole('button', { name: 'Record part-out', exact: true })).toBeDisabled()
  }
  return { f, panel, compare, add, wheel, others, axle, unchanged, start }
}

test('compare sealed sets with grouped outputs and exact costs before any physical work', async ({ page }, info) => {
  const { f, panel, compare, add, wheel, unchanged, start } = await receiveSet(page)
  await expect(panel).toContainText('USD 10.001')
  const quoted = panel.getByLabel('Intact price per set')
  await quoted.fill('10')
  await panel.getByRole('checkbox', { name: /verified the factory seal/ }).check()
  await expect(quoted).toHaveValue('')
  await quoted.fill('10.001')
  await panel.getByLabel('Quote source').fill('Training comparison sheet')
  await panel.getByLabel('Observed on').fill('2099-01-01')
  await expect(panel).toContainText('Enter a source and a date')
  await expect(compare).toBeDisabled()
  await panel.getByLabel('Observed on').fill('2025-01-01')
  await expect(panel).toContainText('USD 20.002')
  await add(1, wheel, '1')
  await add(2, wheel, '2')
  const variant = await add(3, f.catalogId, '1')
  await add(4, f.catalogId, '2', false)
  await expect(panel).toContainText('2 retained in quarantine')
  await expect(panel.getByLabel(/Unit quote/)).toHaveCount(2)
  await panel.getByRole('button', { name: 'Check recorded guides' }).click()
  await expect(panel).toContainText('This variant needs an exact quote.')
  await panel.getByLabel(/Unit quote WHEEL-/).fill('7.001')
  await expect(panel).toContainText('3 of 4 priced')
  await expect(panel).toContainText('Partial subtotal')
  await expect(compare).toBeDisabled()
  await panel.getByLabel(/Unit quote BIN-/).fill('1.1111')
  await expect(compare).toBeDisabled()
  const price = panel.getByLabel(/Unit quote BIN-/)
  await price.fill('1.11')
  await price.press('End')
  const read = (url: URL) => url.pathname.endsWith('/part-out-review')
  await duringBackgroundRead(page, read, async () => {
    await expect(price).toBeFocused()
    await expect(compare).toBeDisabled()
    await page.keyboard.type('1')
    await expect(price).toHaveValue('1.111')
  })
  await expect(compare).toBeEnabled()
  await compare.press('Enter')
  await expect(panel).toContainText('Parts would bring USD 2.112 more.')
  await expect(panel).toContainText('Intact USD 10.001 · Parts USD 12.113')
  const result = panel.getByRole('status', { name: 'Comparison result' })
  await expect(result).toBeFocused()
  await duringBackgroundRead(page, read, async () => {
    await expect(compare).toBeDisabled()
    await expect(panel.getByRole('button', { name: 'Check recorded guides' })).toBeDisabled()
    await expect(result).toBeFocused()
    await expect(panel).not.toContainText('would bring')
  })
  await expect(result).toBeFocused()
  await expect(panel).toContainText('Parts would bring USD 2.112 more.')
  await page.setViewportSize({ width: 1440, height: 950 })
  await start.scrollIntoViewIfNeeded()
  await page.screenshot({ path: info.outputPath('set-comparison.png') })
  await page.setViewportSize({ width: 320, height: 780 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await audit(page)
  const units = variant.getByLabel('Output quantity')
  await units.fill('')
  await units.fill('2')
  await expect(price).toHaveValue('1.111')
  await expect(panel).not.toContainText('would bring')
  await variant.getByLabel('Output disposition').selectOption('retained')
  await expect(panel).not.toContainText('would bring')
  await expect(panel).toContainText('3 of 3 priced')
  await variant.getByLabel('Output disposition').selectOption('stock')
  await expect(panel.getByLabel(/Unit quote BIN-/)).toHaveValue('')
  await expect(compare).toBeDisabled()
  await unchanged()
})

test('unrecorded packaging and unknown receipt cost cannot imply a sealed sale or a zero basis', async ({ page }) => {
  const { panel, compare, add, wheel, unchanged } = await receiveSet(page, false)
  await expect(panel).toContainText('Cost unverified')
  await expect(panel.getByLabel('Intact price per set')).toBeDisabled()
  await expect(panel.getByRole('link', { name: /Inspect the box/ })).toBeVisible()
  await expect(panel.getByRole('checkbox')).toHaveCount(0)
  await add(1, wheel, '5')
  await panel.getByLabel('Quote source').fill('Workshop guide')
  await panel.getByLabel('Observed on').fill('2025-01-01')
  await panel.getByLabel(/Unit quote WHEEL-/).fill('2')
  await expect(panel).toContainText('USD 10.00')
  await expect(compare).toBeDisabled()
  await unchanged()
})

test('continues after item conflicts and shows the remaining verified guide as a partial subtotal', async ({ page }) => {
  const { f, panel, compare, add, wheel, others, axle, unchanged } = await receiveSet(page, true, 3)
  await panel.getByLabel('Quote source').fill('Training sheet')
  await panel.getByLabel('Observed on').fill('2025-01-01')
  await panel.getByLabel('Intact price per set').fill('5')
  for (const [i, id] of others.entries()) await add(i + 1, id, '1')
  await add(4, wheel, '2')
  const check = panel.getByRole('button', { name: 'Check recorded guides' })
  const reads: string[] = []
  const guide = quote({ itemNumber: 'WHEEL-' + f.a.code, itemType: 'part', colorId: 1, condition: 'new' })
  const axleQuote = (i: number) => panel.getByLabel(new RegExp('Unit quote AXLE-' + i + '-'))
  await axleQuote(0).fill('2')
  await expect(panel).toContainText('1 of 5 priced')
  // Change the catalog after the set is open. Only the recorded wheel price is simulated.
  for (const [i, id] of others.entries()) {
    await f.write('catalog', 1, { ...axle(i), id, name: 'Revised axle ' + i })
  }
  await page.route('**/api/v1/receiving/intake/add-part/price-guide?*', async route => {
    const id = new URL(route.request().url()).searchParams.get('catalogId')!
    reads.push(id)
    if (id === wheel) await route.fulfill({ json: guide })
    else await route.continue()
  })
  await check.click()
  await expect(check).toBeEnabled()
  expect(reads.sort()).toEqual([...others, wheel].sort())
  await expect(panel).toContainText('2 of 5 priced')
  await expect(panel).toContainText('USD 2.02')
  await expect(panel).toContainText('Partial subtotal')
  await expect(panel.getByText('Unpriced', { exact: true })).toHaveCount(3)
  const warning = panel.getByText('Check the current catalog entry before pricing this item.')
  await expect(warning).toHaveCount(3)
  await expect(axleQuote(0)).toHaveValue('2')
  await axleQuote(1).fill('2')
  await axleQuote(2).fill('2')
  await expect(panel).toContainText('2 of 5 priced')
  await expect(warning).toHaveCount(3)
  await expect(compare).toBeDisabled()
  // A change to another output resets guide results, not the known stale identities.
  const wheelLine = page.getByRole('group', { name: 'Output 4', exact: true })
  await wheelLine.getByLabel('Output disposition').selectOption('retained')
  await expect(panel).toContainText('0 of 3 priced')
  await expect(warning).toHaveCount(3)
  await expect(compare).toBeDisabled()
  await unchanged()
})

test('a workspace conflict discards guide prices and stops queued component reads', async ({ page }) => {
  const { f, panel, compare, add, wheel, others, unchanged } = await receiveSet(page, true, 3)
  await add(1, wheel, '2')
  for (const [i, id] of others.entries()) await add(i + 2, id, '1')
  const reads: string[] = []
  const guide = quote({ itemNumber: 'WHEEL-' + f.a.code, itemType: 'part', colorId: 1, condition: 'new' })
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  const path = '**/api/v1/receiving/intake/add-part/price-guide?*'
  page.on('request', request => {
    const url = new URL(request.url())
    if (url.pathname.endsWith('/add-part/price-guide')) reads.push(url.searchParams.get('catalogId')!)
  })
  await page.route(path, async route => {
    const id = new URL(route.request().url()).searchParams.get('catalogId')!
    if (id === others[0]) {
      await route.fulfill({ status: 409, json: { code: 'workspace_mismatch', message: 'Wrong workspace.',
        correlationId: '33333333-3333-4333-8333-333333333333' } })
      return
    }
    await gate
    if (id === wheel) await route.fulfill({ json: guide })
    else await route.continue()
  })
  await panel.getByRole('button', { name: 'Check recorded guides' }).click()
  try {
    await expect(panel).toContainText('Reopen the set in its original workspace')
  } finally { release() }
  await page.unrouteAll({ behavior: 'wait' })
  await unchanged()
  expect(reads.sort()).toEqual([wheel, others[0], others[1]].sort())
  await expect(panel).toContainText('0 of 5 priced')
  await expect(panel).not.toContainText('USD 1.01 each')
  await expect(compare).toBeDisabled()
})

test('verified guides expire during comparison and a new input quantity requires a fresh seal check', async ({ page }) => {
  const { panel, f, add, wheel, unchanged, compare } = await receiveSet(page)
  const seal = panel.getByRole('checkbox', { name: /verified the factory seal/ })
  await seal.check()
  await panel.getByLabel('Quote source').fill('Training sheet')
  await panel.getByLabel('Observed on').fill('2025-01-01')
  await panel.getByLabel('Intact price per set').fill('3')
  await add(1, wheel, '3')
  const observed = new Date()
  await page.clock.install({ time: observed })
  const guide = quote({ itemNumber: 'WHEEL-' + f.a.code, itemType: 'part', colorId: 1, condition: 'new' }, observed.getTime() - 60_000)
  await page.route('**/api/v1/receiving/intake/add-part/price-guide?*', async route => {
    expect(new URL(route.request().url()).searchParams.get('catalogId')).toBe(wheel)
    await route.fulfill({ json: guide })
  })
  await panel.getByRole('button', { name: 'Check recorded guides' }).click()
  await expect(panel).toContainText('USD 1.01 each')
  await expect(compare).toBeEnabled()
  await compare.click()
  await expect(panel).toContainText('An intact sale would bring USD 2.97 more.')
  await page.clock.setSystemTime(new Date(observed.getTime() + 3_600_000))
  await compare.click()
  await expect(panel).toContainText('Guide expired.')
  await expect(panel).not.toContainText('would bring')
  await expect(compare).toBeDisabled()
  await page.clock.setSystemTime(observed)
  await panel.getByRole('button', { name: 'Check recorded guides' }).click()
  await expect(compare).toBeEnabled()
  await compare.click()
  await duringBackgroundRead(page, url => url.pathname.endsWith('/part-out-review'), async () => {
    await expect(compare).toBeDisabled()
    await page.clock.setSystemTime(new Date(observed.getTime() + 3_600_000))
  })
  await expect(panel).toContainText('Guide expired.')
  await expect(panel).not.toContainText('would bring')
  await page.clock.setSystemTime(observed)
  await panel.getByRole('button', { name: 'Check recorded guides' }).click()
  await expect(compare).toBeEnabled()
  await compare.click()
  await page.clock.fastForward(3_600_000)
  await expect(panel).toContainText('Guide expired.')
  await expect(panel).not.toContainText('would bring')
  await expect(compare).toBeDisabled()
  await page.getByLabel('Input units consumed').fill('1')
  await expect(panel).toContainText('Receipt item cost · 1 set')
  await expect(seal).not.toBeChecked()
  await expect(panel.getByLabel('Intact price per set')).toHaveValue('')
  await unchanged()
})
