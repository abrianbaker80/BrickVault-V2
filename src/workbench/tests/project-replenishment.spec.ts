import { expect, type Locator, type Page } from '@playwright/test'
import { fixture, purchases } from './bin-fixture'
import { test } from './trusted'

const details = (page: Page) => page.getByRole('region', { name: 'Project details', exact: true })
const workflow = (page: Page) => page.getByRole('region', { name: 'Purchase workflow', exact: true })
const wanted = (page: Page) => page.getByRole('region', { name: 'Wanted list', exact: true })
const action = (scope: Page | Locator, name: string) => scope.getByRole('button', { name, exact: true })
const navigate = (page: Page, name: string) => page.getByRole('link', { name, exact: true }).click()

async function submit(page: Page, path: string, button: Locator) {
  const written = page.waitForResponse(response => response.request().method() === 'POST' &&
    new URL(response.url()).pathname === '/api/v1/' + path)
  await button.click()
  const response = await written
  expect(response.status()).toBe(200)
  const receipt: { entityId: string; revision: number } = await response.json()
  return { ...receipt, body: response.request().postDataJSON() }
}

async function savePlan(page: Page, f: Awaited<ReturnType<typeof fixture>>, name: string, priority: number) {
  await action(page, 'New project').click()
  await page.getByRole('textbox', { name: 'Project name' }).fill(name)
  await page.getByRole('spinbutton', { name: 'Priority' }).fill(String(priority))
  await page.getByRole('searchbox', { name: 'Find catalog item' }).fill(f.item)
  await page.getByRole('button', { name: new RegExp('^Add .*' + f.item) }).click()
  await page.getByRole('spinbutton', { name: 'Required quantity' }).fill('10')
  const receipt = await submit(page, 'build-projects', action(page, 'Save project'))
  expect(receipt.body).toMatchObject({ name, priority, expectedRevision: 0,
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 10 }] })
  expect(receipt.revision).toBe(1)
  await expect(details(page).getByRole('heading', { name, exact: true })).toBeVisible()
  return { name, id: receipt.entityId, revision: receipt.revision }
}

async function confirmCoverage(page: Page, available: number, missing: number, sharedShort: number, held = 0) {
  const view = details(page)
  const requirement = view.getByRole('article').filter({ has: page.getByText('10 required', { exact: true }) })
  await expect(requirement.getByText(available + ' available', { exact: true })).toBeVisible()
  const shared = view.getByRole('region', { name: 'Shared requirements', exact: true })
  await expect(shared).toContainText('20 required across 2 projects')
  await expect(shared.getByText(`${20 - sharedShort} available`, { exact: true })).toBeVisible()
  await expect(shared).toContainText(sharedShort + ' short across projects')
  const protection = requirement.getByText(/^\d+ held for this project$/)
  if (held) await expect(protection).toHaveText(held + ' held for this project')
  else await expect(protection).toHaveCount(0)
  await expect(view.getByText(missing + ' missing', { exact: true }).first()).toBeVisible()
  await action(view, 'Review wanted list').click()
  const list = wanted(page)
  if (missing) {
    const row = list.getByRole('article')
    await expect(row).toHaveCount(1)
    await expect(row).toContainText('Color ID 7')
    await expect(row.getByText(missing + ' missing', { exact: true })).toBeVisible()
  } else {
    await expect(list.getByText('No pieces missing.', { exact: true })).toBeVisible()
    await expect(list.getByRole('article')).toHaveCount(0)
    await expect(action(list, 'Download wanted list')).toBeDisabled()
  }
  await action(list, 'Close list').click()
}

test('a supplier receipt covers the project as each piece is put away and an explicit hold protects only its selected position', async ({ page }) => {
  page.setDefaultTimeout(12_000)
  const f = await fixture(page)
  const existingIds = [f.paid.purchaseId, f.unknown.purchaseId]
  const existingStock = await purchases(page, existingIds)
  await navigate(page, 'Build projects')
  const plan = await savePlan(page, f, 'Fictional bridge ' + f.a.code, 8)
  const competing = await savePlan(page, f, 'Fictional tower ' + f.a.code, 4)
  await action(page, 'Open ' + plan.name).click()
  await confirmCoverage(page, 8, 2, 12)

  const reference = 'SUPPLY-' + f.a.code
  const deliveryReference = 'Box of bridge plates'
  const task = workflow(page)
  await navigate(page, 'Receiving')
  await action(page, 'New purchase').click()
  const order = page.getByRole('region', { name: 'New purchase', exact: true })
  await order.getByLabel('Purchase reference', { exact: true }).fill(reference)
  await order.getByLabel('Purchase source', { exact: true }).fill('Fictional supplier')
  await order.getByLabel('Ordered quantity', { exact: true }).fill('2')
  await order.getByLabel('Currency code', { exact: true }).fill('USD')
  const purchase = await submit(page, 'receiving/purchases', action(order, 'Save purchase'))
  expect(purchase.body).toMatchObject({ reference, orderedQuantity: 2, currency: 'USD' })
  await expect(task.getByRole('heading', { name: reference, exact: true })).toBeVisible()
  const receiptRoute = '/#receiving/' + purchase.entityId
  async function stock() {
    const [row] = await purchases(page, [purchase.entityId])
    expect(row.id).toBe(purchase.entityId)
    return row
  }
  async function projectCoverage(available: number, missing: number, sharedShort: number) {
    await navigate(page, 'Build projects')
    await action(page, 'Open ' + plan.name).click()
    await confirmCoverage(page, available, missing, sharedShort)
  }
  expect(await stock()).toMatchObject({ orderedQuantity: 2, deliveries: [], balances: { physicalOnHand: 0, reserved: 0, free: 0 } })
  await projectCoverage(8, 2, 12)

  await page.goto(receiptRoute)
  await action(task, 'Receive').click()
  await task.getByLabel('Delivery reference', { exact: true }).fill(deliveryReference)
  await task.getByLabel('Units received', { exact: true }).fill('2')
  await task.getByRole('combobox', { name: 'Item identification', exact: true }).selectOption('identified')
  await task.getByRole('combobox', { name: 'Received catalog item', exact: true }).selectOption(f.catalogId)
  await task.getByRole('combobox', { name: 'Item cost basis', exact: true }).selectOption('known')
  await task.getByLabel('Total item cost (USD)', { exact: true }).fill('2.50')
  const receipt = await submit(page, 'receiving/deliveries', action(task, 'Receive delivery'))
  expect(receipt.body).toMatchObject({ purchaseId: purchase.entityId, catalogId: f.catalogId, reference: deliveryReference, quantity: 2 })
  await expect(task).toContainText(deliveryReference + ' · 2 of 2 left to put away')
  expect(await stock()).toMatchObject({ balances: { physicalOnHand: 2, unavailable: 2, reserved: 0, free: 0 }, deliveries: [
    { id: receipt.entityId, catalogId: f.catalogId, catalogRevision: 1, quantity: 2, intakeQuantity: 2, placements: [] }
  ] })
  await projectCoverage(8, 2, 12)

  const putawayRoute = receiptRoute + '/putaway/' + receipt.entityId
  async function place(bin: typeof f.a, remainder: number) {
    const linkName = 'Put away ' + remainder + ' · ' + reference + ' · ' + deliveryReference
    const direct = details(page).getByRole('link', { name: linkName, exact: true })
    await expect(direct).toHaveAttribute('href', putawayRoute.slice(1))
    // One existing piece from a different delivery still awaits putaway in this fixture.
    await expect(details(page)).toContainText((remainder + 1) + ' awaiting putaway')
    if (remainder === 2) {
      await action(details(page), 'Review wanted list').click()
      await wanted(page).getByRole('link', { name: linkName, exact: true }).click()
    } else await direct.click()
    await expect(page).toHaveURL(new URL(putawayRoute, page.url()).href)
    await expect(task.getByRole('combobox', { name: 'Delivery to put away', exact: true })).toHaveValue(receipt.entityId)
    await task.getByRole('combobox', { name: 'Destination bin', exact: true }).selectOption(bin.id)
    await task.getByLabel('Confirm bin code', { exact: true }).fill(bin.code)
    const count = task.getByLabel('Count placed', { exact: true })
    await expect(count).toHaveAttribute('max', String(remainder))
    await count.fill('1')
    const placed = await submit(page, 'receiving/putaway', action(task, 'Confirm putaway'))
    expect(placed.body).toMatchObject({ purchaseId: purchase.entityId, deliveryId: receipt.entityId,
      locationId: bin.id, confirmedLocationCode: bin.code, quantity: 1 })
    return placed
  }

  const first = await place(f.empty, 2)
  await expect(task).toContainText(deliveryReference + ' · 1 of 2 left to put away')
  expect(await stock()).toMatchObject({ balances: { physicalOnHand: 2, unavailable: 1, reserved: 0, free: 1 }, deliveries: [
    { id: receipt.entityId, quantity: 2, intakeQuantity: 1, placements: [{ id: first.entityId, locationId: f.empty.id, quantity: 1 }] }
  ] })
  await projectCoverage(9, 1, 11)

  const second = await place(f.b, 1)
  await expect(task.getByText('Stored', { exact: true })).toBeVisible()
  expect(await stock()).toMatchObject({ balances: { physicalOnHand: 2, unavailable: 0, reserved: 0, free: 2 },
    deliveries: [{ id: receipt.entityId, quantity: 2, intakeQuantity: 0 }] })
  await projectCoverage(10, 0, 10)
  await expect(details(page).getByRole('region', { name: 'Received pieces awaiting putaway' })).toHaveCount(0)

  const view = details(page)
  await action(view, 'Manage holds in ' + f.empty.code + ' · ' + reference + ' · ' + deliveryReference).click()
  const holds = page.getByRole('dialog', { name: 'Build holds', exact: true })
  await expect(holds.getByRole('region', { name: 'Selected receipt position' })).toContainText(reference + ' · ' + deliveryReference)
  await action(holds, 'Create build hold').click()
  await holds.getByLabel('Confirm physical bin code', { exact: true }).fill(f.empty.code)
  await holds.getByLabel('Quantity to reserve', { exact: true }).fill('1')
  await holds.getByLabel('Reason', { exact: true }).fill('Set aside the first bridge plate received from this order')
  const held = await submit(page, 'receiving/holds', action(holds, 'Confirm hold'))
  expect(held.body).toMatchObject({ project: { id: plan.id, revision: plan.revision }, purpose: plan.name,
    purchaseId: purchase.entityId, expectedRevision: second.revision, positionId: first.entityId, locationId: f.empty.id,
    confirmedLocationCode: f.empty.code, quantity: 1 })
  await expect(holds.getByRole('list', { name: 'Project holds' })).toContainText(held.entityId)
  await action(holds, 'Close build holds').click()
  await confirmCoverage(page, 9, 0, 10, 1)
  await action(page, 'Open ' + competing.name).click()
  await confirmCoverage(page, 9, 1, 10)

  await action(page, 'All active projects · Wanted list').click()
  const grouped = wanted(page).getByRole('article').filter({ hasText: f.item })
  await expect(grouped).toContainText(plan.name + ' × 10')
  await expect(grouped).toContainText(competing.name + ' × 10')
  await expect(grouped).toContainText('20 required · 10 available · 10 missing')
  await expect(grouped).toContainText('1 held for these plans included in availability.')
  await expect(grouped.getByRole('link', { name: /^Put away / })).toHaveCount(1)
  await expect(grouped.getByRole('link', { name: /^Put away / })).toHaveAttribute('href',
    '#receiving/' + f.unknown.purchaseId + '/putaway/' + f.unknown.deliveryId)

  const final = await stock()
  expect(final).toMatchObject({ revision: held.revision, balances: { physicalOnHand: 2, unavailable: 0, reserved: 1, free: 1 }, offers: [] })
  expect(final.deliveries).toHaveLength(1)
  const [lot] = final.deliveries
  expect(lot).toMatchObject({ id: receipt.entityId, catalogId: f.catalogId, catalogRevision: 1, quantity: 2, intakeQuantity: 0 })
  expect(Number(lot.itemCostMinor)).toBe(250)
  expect(lot.placements).toHaveLength(2)
  expect(lot.placements).toEqual(expect.arrayContaining([
    expect.objectContaining({ id: first.entityId, locationId: f.empty.id, quantity: 1, freeToBackQuantity: 0 }),
    expect.objectContaining({ id: second.entityId, locationId: f.b.id, quantity: 1, freeToBackQuantity: 1 })
  ]))
  expect(await purchases(page, existingIds)).toEqual(existingStock)
})
