import { expect, type Page } from '@playwright/test'
import { audit, fixture, purchases } from './bin-fixture'
import { test } from './trusted'
import { partOutLink } from '../src/countLinks'
import type { PartOutCommand } from '../src/api'

async function train(page: Page, paged = false) {
  const f = await fixture(page)
  const create = (number: string, name: string, itemType: string, colorId: number | null) => f.write('catalog', 0, {
    itemType, itemNumber: number + f.a.code, name, variant: null,
    colorState: colorId === null ? 'not-applicable' : 'known', colorId, condition: 'new', completeness: 'complete',
    source: 'Training catalog', license: 'operator-owned', mapping: 'confirmed' })
  const catalogId = await create('TRAIN-', 'Station shuttle', 'set', null)
  const wheels = await create('W-', 'Wheel', 'part', 7)
  const driver = await create('D-', 'Driver', 'minifigure', null)
  const spare = await create('S-', 'Spare tile', 'part', 6)
  const purchaseId = await f.write('receiving/purchases', 0, { reference: 'TRAIN-' + f.a.code, source: 'Fictional supplier',
    currency: 'USD', orderedQuantity: 2, pendingChargeMinor: null })
  const setContents = { includesBox: true, includesInstructions: true }
  const deliveryId = await f.write('receiving/deliveries', 1, { purchaseId, reference: 'Training carton', catalogId,
    quantity: 2, itemCostMinor: 1000.2, amountScaleVersion: 2, setContents })
  const position = await f.write('receiving/putaway', 2, { purchaseId, deliveryId, catalogId, quantity: 2,
    locationId: f.a.id, confirmedLocationCode: f.a.code, setContents })
  const charge = (componentKind: string, amountMinor: number | null, revision: number) =>
    f.write('receiving/invoice-components', revision, { purchaseId, componentKind, amountMinor, currency: 'USD', source: 'Training invoice' })
  await charge('freight', 11, 3)
  const components = paged ? await Promise.all(Array.from({ length: 11 }, async (_, i) => {
    const prefix = 'COMP-' + (i + 1) + '-'
    return { itemNumber: prefix + f.a.code, catalogId: await create(prefix, 'Training component ' + (i + 1), 'part', 7) }
  })) : []
  let matchingPurchaseId: string | undefined
  if (paged) {
    const { catalogId } = components[6]
    matchingPurchaseId = await f.write('receiving/purchases', 0, { reference: 'COMP-STOCK-' + f.b.code,
      source: 'Fictional supplier', currency: 'USD', orderedQuantity: 1, pendingChargeMinor: null })
    const deliveryId = await f.write('receiving/deliveries', 1, { purchaseId: matchingPurchaseId, catalogId,
      reference: 'Matching training component', quantity: 1, itemCostMinor: 45 })
    await f.write('receiving/putaway', 2, { purchaseId: matchingPurchaseId, deliveryId, catalogId,
      quantity: 1, locationId: f.b.id, confirmedLocationCode: f.b.code })
    await f.write('locations/capacities', 1, { locationId: f.b.id, pieceLimit: 7, reason: 'Training drawer capacity' })
  }
  const purchaseIds = matchingPurchaseId ? [purchaseId, matchingPurchaseId] : [purchaseId]
  const before = await purchases(page, purchaseIds)
  const url = '/' + partOutLink(position)
  const panel = page.getByRole('region', { name: 'Set contents review' })
  const resale = page.getByRole('region', { name: 'Set resale comparison' })
  const submit = page.getByRole('button', { name: 'Record part-out', exact: true })
  const apply = panel.getByRole('button', { name: 'Use counted pieces' })
  const button = (name: string) => panel.getByRole('button', { name, exact: true })
  const line = (n: number) => panel.getByRole('group', { name: new RegExp('^Line ' + n + ' ·') })
  const output = (n: number) => page.getByRole('group', { name: 'Output ' + n, exact: true })
  const partRow = (itemNumber: string, quantity: number) => '<ITEM><ITEMTYPE>P</ITEMTYPE><ITEMID>' + itemNumber +
    '</ITEMID><COLOR>7</COLOR><MINQTY>' + quantity + '</MINQTY><CONDITION>N</CONDITION></ITEM>'
  const xml = '<INVENTORY>' + partRow('W-' + f.a.code, paged ? 1 : 3) +
    '<ITEM><ITEMTYPE>M</ITEMTYPE><ITEMID>D-' + f.a.code + '</ITEMID><QTY>1</QTY><CONDITION>N</CONDITION></ITEM>' +
    components.map(({ itemNumber }) => partRow(itemNumber, 1)).join('') + '</INVENTORY>'
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await page.goto(url)
  await page.locator('summary').filter({ hasText: /^Set contents/ }).press('Enter')
  await panel.getByLabel('List source and version').fill('Workshop train · edition 1')
  await panel.getByLabel('List date').fill('2025-01-01')
  await panel.getByLabel('Right to use this list').selectOption('permitted')
  await panel.getByLabel('Contents XML').setInputFiles({ name: 'train.xml', mimeType: 'application/xml', buffer: Buffer.from(xml) })
  const load = button('Load contents for 1 set')
  await expect(load).toBeDisabled()
  await panel.getByRole('checkbox', { name: /This file describes/ }).check()
  await load.click()
  await expect(panel).toContainText('0 counted of ' + (paged ? 13 : 4) + ' expected')
  await expect(apply).toBeDisabled()
  return { f, catalogId, before, url, wheels, driver, spare, purchaseId, purchaseIds, position, components,
    panel, resale, submit, apply, button, line, output, charge }
}

test('review expected items, resume actual counts and bin choices, post exactly once and reuse the list', async ({ page }, info) => {
  const { f, before, url, wheels, driver, spare, purchaseId, panel, resale, submit, apply, button, line, output } = await train(page)
  const compare = page.getByText('Compare intact and part-out resale', { exact: true })
  await compare.click()
  await expect(resale).toContainText('0 of 4 priced')
  await expect(resale).toContainText('Adjusted cost · USD 5.051')
  await expect(resale).toContainText('3 × W-')
  await expect(resale).toContainText('1 × D-')
  await compare.click()
  await button('Remember contents for this set').click()
  await expect(panel).toContainText('Saved one set’s expected contents')
  await line(1).getByLabel('Counted').fill('2')
  await line(2).getByRole('button', { name: 'Use expected 1' }).click()
  await panel.getByLabel('Find an extra part or figure').fill('S-' + f.a.code)
  await panel.getByLabel('Extra catalog item').selectOption(spare)
  await button('Add extra item').click()
  await line(3).getByLabel('Counted').fill('1')
  await line(3).getByLabel('Quarantine').check()
  await expect(panel).toContainText('1 missing')
  await expect(panel).toContainText('1 extra')
  await expect(panel).toContainText('0 lines to check')
  await page.setViewportSize({ width: 1440, height: 1050 })
  await panel.evaluate(el => el.closest('details')!.scrollIntoView())
  await page.screenshot({ path: info.outputPath('set-count.png') })
  await page.setViewportSize({ width: 320, height: 780 })
  await expect(line(3)).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await audit(page)
  await apply.press('Enter')
  await expect(output(1)).toContainText('2 × W-')
  await expect(output(2)).toContainText('1 × D-')
  await expect(output(3)).toContainText('Quarantine')
  const bins = [f.b, f.empty, f.a]
  const costs = ['3.001', '1', '1']
  for (let i = 0; i < bins.length; i++) {
    const row = output(i + 1)
    await row.getByRole('combobox', { name: 'Output bin', exact: true }).selectOption(bins[i].id)
    await row.getByLabel('Confirm output bin code').fill(bins[i].code)
    await row.getByLabel('Output cost basis').selectOption('known')
    await row.getByLabel('Assigned cost').fill(costs[i])
  }
  await page.getByLabel('Confirm input bin code').fill(f.a.code)
  await button('Save progress').click()
  await expect(panel).toContainText('Count saved on this browser')
  expect(await purchases(page, [purchaseId])).toEqual(before)
  await page.reload()
  await button('Resume count · 1 set').click()
  await expect(panel).toContainText('1 missing')
  await expect(line(3).getByLabel('Quarantine')).toBeChecked()
  await apply.click()
  await expect(page.getByLabel('Confirm input bin code')).toHaveValue('')
  await expect(submit).toBeDisabled()
  for (let i = 0; i < bins.length; i++) {
    const row = output(i + 1)
    await expect(row.getByRole('combobox', { name: 'Output bin', exact: true })).toHaveValue(bins[i].id)
    await expect(row.getByLabel('Assigned cost')).toHaveValue(costs[i])
    await expect(row.getByLabel('Confirm output bin code')).toHaveValue('')
    await row.getByLabel('Confirm output bin code').fill(bins[i].code)
  }
  await page.getByLabel('Confirm input bin code').fill(f.a.code)
  await page.getByRole('combobox', { name: 'Discarded or lost material', exact: true }).selectOption('none')
  await page.getByLabel('Unallocated residual').fill('0.001')
  await page.getByLabel('Reason for part-out').fill('Checked training set against contents')
  await page.getByLabel('I confirmed the physical input').check()
  await expect(submit).toBeDisabled()
  await page.getByLabel('Unallocated residual').fill('0')
  await page.getByLabel('I confirmed the physical input').check()
  let original = ''
  await page.route('**/api/v1/receiving/part-outs', async route => {
    original = route.request().postData()!
    const response = await route.fetch()
    expect(response.status(), await response.text()).toBe(200)
    await response.dispose()
    await route.abort('connectionreset')
  }, { times: 1 })
  await submit.click()
  const retry = page.getByRole('button', { name: 'Retry command' })
  await expect(retry).toBeVisible()
  const body = JSON.parse(original) as PartOutCommand
  expect(body.outputs.map(o => [o.catalogId, o.quantity, o.disposition, o.itemCostMinor])).toEqual([
    [wheels, 2, 'stock', 300.1], [driver, 1, 'stock', 100], [spare, 1, 'retained', 100]
  ])
  await page.reload()
  const again = page.waitForRequest(r => r.method() === 'POST' && r.url().endsWith('/receiving/part-outs'))
  await retry.click()
  expect((await again).postData()).toBe(original)
  await page.getByRole('link', { name: 'View part-out receipt', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Part-out receipt' }).locator('dd'))
    .toHaveText(['1', 'USD 5.001', 'USD 5.001', 'USD 0.00'])
  const [after] = await purchases(page, [purchaseId])
  expect(after.revision).toBe(5)
  expect(after.balances).toMatchObject({ physicalOnHand: 5, unavailable: 1, publishedQuantity: 0 })
  await page.goto(url)
  await button('Use saved contents').click()
  await expect(panel).toContainText('0 counted of 4 expected')
  await expect(line(1).getByLabel('Counted')).toHaveValue('')
  await expect(line(3)).toHaveCount(0)
  await expect(apply).toBeDisabled()
})

test('uses only the saved edition on a different receipt and prices its own actual count', async ({ page }) => {
  const { f, catalogId, panel, resale, button, line, output, apply, submit, purchaseId } = await train(page)
  await button('Remember contents for this set').click()
  await expect(panel).toContainText('Saved one set’s expected contents')
  await line(1).getByLabel('Counted').fill('1')
  await line(2).getByLabel('Counted').fill('0')
  await apply.click()
  await output(1).getByRole('combobox', { name: 'Output bin', exact: true }).selectOption(f.b.id)
  await output(1).getByLabel('Confirm output bin code').fill(f.b.code)
  await output(1).getByLabel('Output cost basis').selectOption('known')
  await output(1).getByLabel('Assigned cost').fill('5.001')
  await button('Save progress').click()
  await expect(panel).toContainText('Count saved on this browser')

  const next = await f.write('receiving/purchases', 0, { reference: 'NEXT-' + f.a.code, source: 'Next supplier',
    currency: 'USD', orderedQuantity: 1, pendingChargeMinor: null })
  const setContents = { includesBox: false, includesInstructions: false }
  const deliveryId = await f.write('receiving/deliveries', 1, { purchaseId: next, reference: 'Second carton',
    catalogId, quantity: 1, itemCostMinor: 725, setContents })
  const position = await f.write('receiving/putaway', 2, { purchaseId: next, deliveryId, catalogId, quantity: 1,
    locationId: f.a.id, confirmedLocationCode: f.a.code, setContents })
  const before = await purchases(page, [purchaseId, next])
  await page.goto('/' + partOutLink(position))
  await button('Use saved contents').click()
  await expect(panel).toContainText('0 counted of 4 expected')
  await expect(line(1).getByLabel('Counted')).toHaveValue('')
  await expect(line(2).getByLabel('Counted')).toHaveValue('')
  await page.getByText('Compare intact and part-out resale', { exact: true }).click()
  await expect(resale).toContainText('Adjusted cost · USD 7.25')
  await expect(resale.getByRole('checkbox', { name: /verified the factory seal/ })).toHaveCount(0)
  await resale.getByLabel('Quote source').fill('Fictional comparison')
  await resale.getByLabel('Observed on').fill('2025-01-01')
  await resale.getByLabel('Intact price per set').fill('10')
  await resale.getByLabel(/Unit quote W-/).fill('3')
  await resale.getByLabel(/Unit quote D-/).fill('2')
  const compare = resale.getByRole('button', { name: 'Compare reviewed quantities' })
  await compare.click()
  await expect(resale).toContainText('Parts would bring USD 1.00 more.')
  await line(1).getByLabel('Counted').fill('2')
  await line(2).getByLabel('Counted').fill('1')
  await expect(resale).not.toContainText('would bring')
  await compare.click()
  await expect(resale).toContainText('An intact sale would bring USD 2.00 more.')
  await apply.click()
  for (const row of [output(1), output(2)]) {
    await expect(row.getByRole('combobox', { name: 'Output bin', exact: true })).toHaveValue('')
    await expect(row.getByLabel('Confirm output bin code')).toHaveValue('')
    await row.getByLabel('Output cost basis').selectOption('known')
    await expect(row.getByLabel('Assigned cost')).toHaveValue('')
  }
  await expect(submit).toBeDisabled()
  expect(await purchases(page, [purchaseId, next])).toEqual(before)
})

test('a newer receipt invalidates a saved count and unresolved freight suppresses adjusted cost', async ({ page }) => {
  const { panel, resale, button, line, charge, submit } = await train(page)
  await line(1).getByLabel('Counted').fill('2')
  await button('Save progress').click()
  await expect(panel).toContainText('Count saved on this browser')
  await charge('fee', null, 4)
  await page.reload()
  await expect(panel).toContainText('earlier receipt or bin revision')
  await expect(panel.getByRole('button', { name: /Resume count/ })).toHaveCount(0)
  await button('Discard saved count').click()
  await button('Confirm discard').click()
  await page.getByLabel('Input units consumed').fill('1')
  await page.getByText('Compare intact and part-out resale', { exact: true }).click()
  await expect(resale).toContainText('Adjusted cost incomplete')
  await expect(resale).toContainText('Known invoice adjustments · USD 0.05')
  await expect(submit).toBeDisabled()
})

test('closing edits restores only saved counts, and a concurrent count cannot overwrite a newer copy', async ({ page, context }) => {
  const { panel, line, button, url, apply, submit } = await train(page)
  await line(1).getByLabel('Counted').fill('2')
  await line(2).getByLabel('Counted').fill('0')
  await button('Save progress').click()
  await expect(panel).toContainText('Count saved on this browser')
  await button('Close count without saving changes').click()
  await button('Resume count · 1 set').click()
  await line(1).getByLabel('Counted').fill('3')
  await button('Close count without saving changes').click()
  await button('Resume count · 1 set').click()
  await expect(line(1).getByLabel('Counted')).toHaveValue('2')
  await expect(apply).toBeEnabled()
  const other = await context.newPage()
  await other.goto(new URL(url, page.url()).href)
  const otherPanel = other.getByRole('region', { name: 'Set contents review' })
  await otherPanel.getByRole('button', { name: 'Resume count · 1 set' }).click()
  await otherPanel.getByRole('group', { name: /^Line 1 ·/ }).getByLabel('Counted').fill('1')
  await otherPanel.getByRole('button', { name: 'Save progress' }).click()
  await expect(panel.getByRole('alert')).toContainText('Another tab changed')
  await expect(button('Save progress')).toBeDisabled()
  await expect(apply).toBeDisabled()
  await expect(submit).toBeDisabled()
  await other.close()
  await page.reload()
  await button('Resume count · 1 set').click()
  await expect(line(1).getByLabel('Counted')).toHaveValue('1')
})

test('a missing catalog match cannot also be counted as an extra', async ({ page }) => {
  const { panel, line, button, f, wheels, apply } = await train(page)
  await line(1).getByLabel('Counted').fill('0')
  await line(2).getByLabel('Counted').fill('0')
  await expect(panel).toContainText('No pieces found')
  await panel.getByLabel('Find an extra part or figure').fill('W-' + f.a.code)
  await panel.getByLabel('Extra catalog item').selectOption(wheels)
  await expect(button('Add extra item')).toBeDisabled()
  await expect(panel).toContainText('Already on line 1')
  await expect(apply).toBeDisabled()
  await line(1).getByLabel('Counted').fill('4')
  await expect(panel).toContainText('1 missing')
  await expect(panel).toContainText('1 extra')
  await expect(apply).toBeEnabled()
})

test('a changed purchase leaves the unsaved count readable until explicit discard', async ({ page }) => {
  const { panel, line, apply, charge, submit } = await train(page)
  await line(1).getByLabel('Counted').fill('2')
  await line(2).getByLabel('Counted').fill('0')
  await apply.click()
  await charge('fee', null, 4)
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await page.getByRole('button', { name: 'Review stock and keep counts' }).click()
  await expect(line(1).getByLabel('Counted')).toHaveValue('2')
  await expect(line(2).getByLabel('Counted')).toHaveValue('0')
  const discard = page.getByRole('button', { name: 'Discard unsaved count and start over' })
  await expect(discard).toBeEnabled()
  await expect(apply).toBeDisabled()
  await expect(submit).toBeDisabled()
  await discard.click()
  await expect(panel.getByRole('group', { name: 'Physical count' })).toHaveCount(0)
  await expect(page.getByLabel('Input units consumed')).toHaveValue('')
})

test('count and output review keeps unfinished lines and assigned bins across pages', async ({ page }) => {
  const { f, before, position, purchaseIds, components, wheels, panel, submit, apply, button, line, output } = await train(page, true)
  for (let n = 2; n <= 12; n++) await line(n).getByLabel('Counted').fill('1')
  await button('Next components').press('Enter')
  await line(13).getByLabel('Counted').fill('1')
  await expect(line(1)).toHaveCount(0)
  await expect(panel).toContainText('12 counted of 13 expected')
  await expect(apply).toBeDisabled()

  await button('Go to line 1').press('Enter')
  const firstCount = line(1).getByLabel('Counted')
  await expect(firstCount).toBeFocused()
  await expect(firstCount).toHaveValue('')
  await firstCount.fill('1')
  await line(12).getByLabel('Counted').fill('0')
  await expect(panel).toContainText('1 missing')
  await expect(panel).toContainText('0 lines to check')
  await apply.press('Enter')

  const ready = (n: number) => page.getByText(n + ' of 12 outputs ready', { exact: true })
  const first = output(1)
  await first.getByRole('combobox', { name: 'Output bin', exact: true }).selectOption(f.b.id)
  await expect(ready(0)).toBeVisible()
  const next = page.getByRole('button', { name: 'Next outputs', exact: true })
  await next.press('Enter')
  await expect(first).toHaveCount(0)

  const ninth = output(9)
  const item = components[6]
  await expect(ninth).toContainText('1 × ' + item.itemNumber)
  const request = page.waitForRequest(r => r.method() === 'POST' && r.url().endsWith('/receiving/part-out/bins'))
  await ninth.getByRole('button', { name: 'Find a bin', exact: true }).press('Enter')
  expect((await request).postDataJSON()).toEqual({
    sourcePositionId: position, expectedRevision: 4, quantity: 1, catalogId: item.catalogId, catalogRevision: 1, incoming: 1,
    assigned: [{ locationId: f.b.id, catalogId: wheels, catalogRevision: 1, quantity: 1 }]
  })
  const suggestions = ninth.getByRole('region', { name: 'Suggested output bins' })
  const bin = suggestions.getByRole('button', { name: new RegExp('^' + f.b.code) })
  await expect(bin).toContainText('1 matching piece · 3 spaces')
  await bin.press('Enter')
  const ninthLabel = ninth.getByLabel('Confirm output bin code')
  await expect(ninthLabel).toHaveValue('')
  await ninth.getByLabel('Output cost basis').selectOption('known')
  await ninth.getByLabel('Assigned cost').fill('0.50')
  await expect(ready(0)).toBeVisible()
  await ninthLabel.fill(f.b.code)
  await expect(ready(1)).toBeVisible()

  await page.getByRole('button', { name: 'Go to output 1', exact: true }).press('Enter')
  const firstLabel = first.getByLabel('Confirm output bin code')
  await expect(firstLabel).toBeFocused()
  await expect(firstLabel).toHaveValue('')
  await expect(first.getByRole('combobox', { name: 'Output bin', exact: true })).toHaveValue(f.b.id)
  await firstLabel.fill(f.b.code)
  await expect(ready(1)).toBeVisible()
  await first.getByLabel('Output cost basis').selectOption('known')
  await first.getByLabel('Assigned cost').fill('1')
  await expect(ready(2)).toBeVisible()
  await next.press('Enter')
  await expect(ready(2)).toBeVisible()
  await expect(ninthLabel).toHaveValue(f.b.code)
  await expect(ninth.getByLabel('Assigned cost')).toHaveValue('0.50')
  await expect(submit).toBeDisabled()
  expect(await purchases(page, purchaseIds)).toEqual(before)
})
