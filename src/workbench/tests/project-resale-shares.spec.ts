import { randomUUID } from 'node:crypto'
import { expect, type Locator, type Page } from '@playwright/test'
import { audit, fixture, purchases } from './bin-fixture'
import { test } from './trusted'

async function receipt(f: Awaited<ReturnType<typeof fixture>>, reference: string, cost: number | null) {
  const purchaseId = await f.write('receiving/purchases', 0, {
    reference, source: 'Fictional project supplier', currency: 'USD', orderedQuantity: 1, pendingChargeMinor: null
  })
  const deliveryId = await f.write('receiving/deliveries', 1, {
    purchaseId, reference: 'Box ' + reference, catalogId: f.catalogId, quantity: 1, itemCostMinor: cost
  })
  const positionId = await f.write('receiving/putaway', 2, {
    purchaseId, deliveryId, catalogId: f.catalogId, locationId: f.empty.id, confirmedLocationCode: f.empty.code, quantity: 1
  })
  return { purchaseId, positionId, reference }
}

async function setup(page: Page, secondCost: number | null) {
  const f = await fixture(page)
  const first = await receipt(f, 'FIRST-' + f.a.code, 1500)
  const second = await receipt(f, 'SECOND-' + f.a.code, secondCost)
  const plan = { id: randomUUID(), name: 'Fictional resale build ' + f.a.code, priority: 5, notes: '', archived: false,
    workflow: { status: 'in-progress', permanentUse: 'resale' },
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 2 }] }
  expect(await f.write('build-projects', 0, plan)).toBe(plan.id)
  for (const { purchaseId, positionId } of [first, second]) {
    await f.write('receiving/holds', 3, { purchaseId, positionId, quantity: 1, locationId: f.empty.id,
      confirmedLocationCode: f.empty.code, purpose: plan.name, reason: 'Protect a receipt piece for the fictional build',
      project: { id: plan.id, revision: 1 } })
  }
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  await page.getByRole('button', { name: 'Open ' + plan.name, exact: true }).click()
  const details = page.getByRole('region', { name: 'Project details', exact: true })
  const openCosts = details.getByRole('button', { name: 'Review material costs', exact: true })
  await openCosts.click()
  const costs = details.getByRole('region', { name: 'Material costs', exact: true })
  const sale = costs.getByRole('region', { name: 'Sale by purchase', exact: true })
  return { f, plan, first, second, details, openCosts, costs, sale }
}

function quote(page: Page, projectId: string, amount: number, currency = 'USD') {
  return page.waitForResponse(response => {
    const url = new URL(response.url())
    return response.request().method() === 'GET' && url.pathname === `/api/v1/build-projects/${projectId}/material-costs` &&
      url.searchParams.get('revision') === '1' && url.searchParams.get('saleMinor') === String(amount) &&
      url.searchParams.get('saleCurrency') === currency
  })
}

const dollars = (amount: number) => new RegExp('USD\\s*' + amount.toFixed(2).replace('.', '\\.'))

async function expectShare(sale: Locator, reference: string, material: number, share: number) {
  const row = sale.getByRole('listitem').filter({ hasText: reference })
  await expect(row).toHaveCount(1)
  await expect(row).toContainText(new RegExp(dollars(material).source + '[\\s\\S]*' + dollars(share).source))
}

async function expectUnallocated(sale: Locator, amount: number) {
  await expect(sale).toContainText('Unallocated sale')
  await expect(sale).toContainText(dollars(amount))
  await expect(sale.getByRole('listitem')).toHaveCount(0)
  await expect(sale).not.toContainText('Allocated sale')
}

test('resale shares follow exact material weights and reflect invoice changes without recording a sale', async ({ page }, info) => {
  page.setDefaultTimeout(12_000)
  const { f, plan, first, second, costs, sale } = await setup(page, 500)
  const ids = [first.purchaseId, second.purchaseId]
  const before = await purchases(page, ids)
  const amount = sale.getByRole('textbox', { name: 'Expected sale amount (USD)', exact: true })
  const calculate = sale.getByRole('button', { name: 'Calculate shares', exact: true })
  const refresh = costs.getByRole('button', { name: 'Refresh costs', exact: true })

  await page.setViewportSize({ width: 320, height: 760 })
  await amount.fill('100.00')
  await amount.press('Tab')
  await expect(calculate).toBeFocused()
  const initial = quote(page, plan.id, 10000)
  await calculate.press('Enter')
  expect((await initial).status()).toBe(200)
  await expect(sale.getByRole('listitem')).toHaveCount(2)
  await expectShare(sale, first.reference, 15, 75)
  await expectShare(sale, second.reference, 5, 25)
  await expect(sale).toContainText('Allocated sale')
  await expect(sale).toContainText(dollars(100))
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
  await sale.screenshot({ path: info.outputPath('resale-shares.png') })
  await audit(page)
  expect(await purchases(page, ids)).toEqual(before)

  await f.write('receiving/invoice-components', 4, { purchaseId: second.purchaseId, currency: 'USD',
    componentKind: 'freight', amountMinor: 500, source: 'Fictional freight' })
  const afterFreight = await purchases(page, ids)
  const recomputed = quote(page, plan.id, 10000)
  await refresh.click()
  expect((await recomputed).status()).toBe(200)
  await expectShare(sale, first.reference, 15, 60)
  await expectShare(sale, second.reference, 10, 40)
  await expect(sale).not.toContainText(dollars(75))
  await expect(sale).toContainText(dollars(100))
  expect(await purchases(page, ids)).toEqual(afterFreight)

  await amount.fill('50.00')
  await expect(sale.getByRole('listitem')).toHaveCount(0)
  await expect(sale).not.toContainText('Allocated sale')
  const revised = quote(page, plan.id, 5000)
  await calculate.click()
  expect((await revised).status()).toBe(200)
  await expectShare(sale, first.reference, 15, 30)
  await expectShare(sale, second.reference, 10, 20)
  await expect(sale).toContainText(dollars(50))

  await f.write('receiving/invoice-components', 5, { purchaseId: second.purchaseId, currency: 'USD',
    componentKind: 'fee', amountMinor: null, source: 'Fictional charge pending' })
  const afterFee = await purchases(page, ids)
  const unresolved = quote(page, plan.id, 5000)
  await refresh.click()
  expect((await unresolved).status()).toBe(200)
  await expectUnallocated(sale, 50)
  expect(await purchases(page, ids)).toEqual(afterFee)
})

test('unknown material cost leaves the entered sale unallocated and personal use has no resale estimator', async ({ page }) => {
  const { f, plan, first, second, details, openCosts, costs, sale } = await setup(page, null)
  const ids = [first.purchaseId, second.purchaseId]
  const before = await purchases(page, ids)
  await expect(costs).toContainText('Unknown item cost')
  await sale.getByRole('textbox', { name: 'Expected sale amount (USD)', exact: true }).fill('100.00')
  const requested = quote(page, plan.id, 10000)
  await sale.getByRole('button', { name: 'Calculate shares', exact: true }).click()
  expect((await requested).status()).toBe(200)
  await expectUnallocated(sale, 100)
  expect(await purchases(page, ids)).toEqual(before)

  await f.write('build-projects', 1, { ...plan, workflow: { status: 'in-progress', permanentUse: 'personal' } })
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(details).toContainText('Personal use')
  await openCosts.click()
  await expect(costs).toContainText('Unknown item cost')
  await expect(sale).toHaveCount(0)
  expect(await purchases(page, ids)).toEqual(before)
})

test('a late response never restores an edited estimate or changes stock', async ({ page }) => {
  const { first, second, sale } = await setup(page, 500)
  const ids = [first.purchaseId, second.purchaseId]
  const before = await purchases(page, ids)
  const amount = sale.getByRole('textbox', { name: 'Expected sale amount (USD)' })
  const submit = sale.getByRole('button', { name: 'Calculate shares' })
  await amount.fill('0.001')
  await submit.click()
  await expect(sale.getByRole('alert')).toContainText('up to 2 decimal places')
  await amount.fill('100')
  let release!: () => void, received!: () => void
  const waiting = new Promise<void>(resolve => { release = resolve })
  const ready = new Promise<void>(resolve => { received = resolve })
  await page.route(url => url.pathname.endsWith('/material-costs') && url.searchParams.has('saleMinor'), async route => {
    const response = await route.fetch()
    received()
    try { await waiting; await route.fulfill({ response }) }
    finally { await response.dispose() }
  }, { times: 1 })
  try {
    await submit.click()
    await ready
    await amount.fill('20')
  } finally { release() }
  await expect(submit).toBeEnabled()
  await expect(sale.getByRole('listitem')).toHaveCount(0)
  await expect(sale).not.toContainText('Allocated sale')
  await amount.press('Enter')
  await expectShare(sale, first.reference, 15, 15)
  await expectShare(sale, second.reference, 5, 5)
  expect(await purchases(page, ids)).toEqual(before)
})

test('the sale currency can differ from a single material currency without assuming an exchange rate', async ({ page }) => {
  const { plan, sale } = await setup(page, 500)
  const currency = sale.getByRole('textbox', { name: 'Sale currency', exact: true })
  const price = sale.getByRole('textbox', { name: /Expected sale amount/ })
  const calculate = sale.getByRole('button', { name: 'Calculate shares' })
  await expect(currency).toHaveValue('USD')
  await price.fill('100')
  await calculate.click()
  await expect(sale.getByRole('listitem')).toHaveCount(2)
  await currency.fill('jpy')
  await expect(sale.getByRole('listitem')).toHaveCount(0)
  await expect(price).toHaveAccessibleName('Expected sale amount (JPY)')
  await price.fill('100.01')
  await calculate.click()
  await expect(sale.getByRole('alert')).toContainText('JPY')
  await price.fill('100')
  const requested = quote(page, plan.id, 100, 'JPY')
  await calculate.click()
  expect((await requested).status()).toBe(200)
  await expect(sale).toContainText(/Unallocated sale · JPY\s*100/)
  await expect(sale).toContainText('No currency conversion was made.')
  await expect(sale.getByRole('listitem')).toHaveCount(0)
  await currency.fill('USD')
  await expect(sale).not.toContainText('Unallocated sale')
  await calculate.click()
  await expect(sale.getByRole('listitem')).toHaveCount(2)
})

test('an open resale plan with no protected materials cannot attribute a sale', async ({ page }) => {
  const f = await fixture(page)
  const name = 'Fictional unfunded build ' + f.a.code
  await f.write('build-projects', 0, { id: randomUUID(), name, priority: 5, notes: '', archived: false,
    workflow: { status: 'planned', permanentUse: 'resale' },
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 1 }] })
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  await page.getByRole('button', { name: 'Open ' + name }).click()
  await page.getByRole('button', { name: 'Review material costs' }).click()
  const sale = page.getByRole('region', { name: 'Sale by purchase' })
  const price = sale.getByRole('textbox', { name: 'Expected sale amount (USD)' })
  await price.fill('100')
  await price.press('Enter')
  await expectUnallocated(sale, 100)
  await expect(price).toHaveValue('100')
  await expect(sale).toContainText('Reserve all required pieces')
})
