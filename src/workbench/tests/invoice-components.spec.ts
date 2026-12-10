import { expect, type Locator } from '@playwright/test'
import { audit, fixture, purchases } from './bin-fixture'
import { money } from '../src/receiving'
import { test } from './trusted'

async function startEntry(panel: Locator, kind: string, amount: string | null, source: string) {
  await panel.getByRole('button', {name:'Add invoice entry'}).click()
  await expect(panel.getByLabel('Entry type')).toBeFocused()
  await panel.getByLabel('Entry type').selectOption(kind)
  await panel.getByLabel('Amount status').selectOption(amount === null ? 'unknown' : 'known')
  if (amount !== null) await panel.getByLabel('Amount in').fill(amount)
  await panel.getByLabel('Document or invoice line').fill(source)
}

test('itemized invoice keeps the original charge, costs and draft while confirming a single retry', async ({page}, info) => {
  const f = await fixture(page)
  const purchaseId = await f.write('receiving/purchases', 0, {reference:'Invoice-'+f.a.code, source:'Supplier statement A',
    currency:'JOD', orderedQuantity:5, pendingChargeMinor:11})
  const deliveryId = await f.write('receiving/deliveries', 1, {purchaseId, catalogId:f.catalogId, reference:'First carton',
    quantity:3, itemCostMinor:200})
  await f.write('receiving/deliveries', 2, {purchaseId, catalogId:null, reference:'Mixed carton', quantity:2, itemCostMinor:null})
  const placementId = await f.write('receiving/putaway', 3, {purchaseId, catalogId:f.catalogId, deliveryId,
    locationId:f.a.id, confirmedLocationCode:f.a.code, quantity:3})
  await f.write('receiving/offers', 4, {purchaseId, catalogId:f.catalogId, currency:'JOD', unitPriceMinor:1000,
    backing:[{placementId, quantity:2}]})
  const [before] = await purchases(page,[purchaseId])
  await page.goto('/#receiving/'+purchaseId)
  const panel = page.getByRole('region', {name:'Purchase invoice'})
  const entries = panel.getByRole('list', {name:'Invoice entries'})
  await expect(entries).toContainText('Unclassified purchase charge')
  await expect(entries).toContainText('Supplier statement A')
  await expect(panel).toContainText(/JOD\s*0\.211/)
  const save = panel.getByRole('button', {name:'Save invoice entry'})
  await startEntry(panel,'freight','0.0201','Freight bill F-12')
  await save.click()
  await expect(panel.getByRole('alert')).toContainText('up to 3 decimal places')
  await panel.getByLabel('Amount in JOD').fill('0.020')
  const path = '**/api/v1/receiving/invoice-components'
  let original = '', correlation = ''
  await page.route(path, async route => {
    original = route.request().postData()!
    const response = await route.fetch()
    expect(response.status()).toBe(200)
    correlation = (await response.json()).correlationId
    await response.dispose()
    await route.abort('connectionreset')
  }, {times:1})
  await save.click()
  const pending = page.getByRole('region', {name:'Pending confirmations'})
  await expect(pending).toContainText('Freight bill F-12')
  await page.reload()
  await expect(pending).toContainText(JSON.parse(original).commandId)
  const replay = page.waitForRequest(request => request.url().endsWith('/receiving/invoice-components') && request.method() === 'POST')
  await pending.getByRole('button', {name:'Retry command'}).click()
  expect((await replay).postData()).toBe(original)
  await expect(page.getByText('Correlation ID '+correlation)).toBeVisible()
  await expect(entries.getByText('Freight bill F-12', {exact:true})).toHaveCount(1)

  await startEntry(panel,'fee','0','Waived handling fee, line 3')
  await page.route(path, async route => {
    await f.write('receiving/invoice-components', 6, {purchaseId, currency:'JOD', componentKind:'fee',
      amountMinor:null, source:'Bill pending, line 7'})
    await route.continue()
  }, {times:1})
  const stale = page.waitForResponse(response => response.url().endsWith('/receiving/invoice-components') && response.status() === 409)
  await save.click()
  await stale
  await expect(save).toBeDisabled()
  await expect(entries).toContainText('Bill pending, line 7')
  await panel.getByRole('button', {name:'Use revision 7'}).click()
  await expect(panel.getByLabel('Document or invoice line')).toHaveValue('Waived handling fee, line 3')
  await save.click()
  await expect(entries.getByRole('listitem').filter({hasText:'Waived handling fee, line 3'})).toContainText(/JOD\s*0\.000/)
  await startEntry(panel,'discount','0.232','Supplier credit, line 9')
  await save.click()
  await expect(panel.locator('dd').first()).toContainText(/-JOD\s*0\.001/)
  await expect(panel.locator('dd').last()).toContainText(/-JOD\s*0\.201/)
  await expect(panel).toContainText('1 receipt and 1 invoice entry with unknown amounts')
  await expect(entries.getByRole('listitem').filter({hasText:'Supplier credit, line 9'})).toContainText(/-JOD\s*0\.232/)
  const [after] = await purchases(page,[purchaseId])
  expect(after.deliveries).toEqual(before.deliveries)
  expect(after.offers).toEqual(before.offers)
  expect(after.balances).toEqual(before.balances)
  expect(after.invoice).toMatchObject({knownNetMinor:'-1',unappliedMinor:'-201',unknownReceiptCount:1,unknownComponentCount:1})
  await panel.scrollIntoViewIfNeeded()
  await page.screenshot({path:info.outputPath('invoice-desktop.png')})
  await page.setViewportSize({width:320,height:780})
  await startEntry(panel,'discount',null,'Provisional credit')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await audit(page)
  await page.screenshot({path:info.outputPath('invoice-compact.png')})
  await panel.getByRole('button', {name:'Cancel'}).click()
})

test('no entries, an unknown amount and a documented zero have distinct invoice readbacks', async ({page}) => {
  const f = await fixture(page)
  const id = await f.write('receiving/purchases',0,{reference:'Pending-'+f.a.code,source:'Fictional invoice',
    orderedQuantity:1,currency:'JPY',pendingChargeMinor:null})
  await page.goto('/#receiving/'+id)
  const panel = page.getByRole('region',{name:'Purchase invoice'})
  await expect(panel.locator('dd')).toHaveText(['Unrecorded','Unrecorded'])
  await startEntry(panel,'freight',null,'Awaiting freight bill')
  await panel.getByRole('button',{name:'Save invoice entry'}).click()
  await expect(panel.locator('dd')).toHaveText(['Unknown','Unknown'])
  await startEntry(panel,'fee','0.1','Handling waived')
  await panel.getByRole('button',{name:'Save invoice entry'}).click()
  await expect(panel.getByRole('alert')).toContainText('up to 0 decimal places')
  await panel.getByLabel('Amount in JPY').fill('0')
  await panel.getByRole('button',{name:'Save invoice entry'}).click()
  await expect(panel.locator('dd')).toHaveText([/JPY\s*0/,/JPY\s*0/])
  await expect(panel.getByRole('list',{name:'Invoice entries'})).toContainText('Unknown')
})

test('signed invoice totals format without rounding even above the JavaScript safe integer range', () => {
  expect(money('-1','JOD')).toMatch(/-JOD\s*0\.001/)
  expect(money('9007199254740993','USD')).toMatch(/USD\s*90,071,992,547,409\.93/)
  expect(money('-9007199254740993','JPY')).toMatch(/-JPY\s*9,007,199,254,740,993/)
})

test('complete single receipt allocates documented freight without changing the original invoice', async ({page}) => {
  const f = await fixture(page)
  await page.goto('/#receiving/' + f.paid.purchaseId)
  const panel = page.getByRole('region',{name:'Purchase invoice'})
  await startEntry(panel,'freight','1.20','Single-receipt freight confirmation')
  const effectiveDate = new Date(Date.now()-86400000).toISOString().slice(0,10)
  await panel.getByLabel('Effective invoice date').fill(effectiveDate)
  await panel.getByRole('button',{name:'Save invoice entry'}).click()
  await expect(panel.locator('dd')).toHaveText([/USD\s*13\.54/,/USD\s*0\.00/])
  const [purchase] = await purchases(page,[f.paid.purchaseId])
  expect(purchase.invoice!.components).toMatchObject([{amountMinor:120,allocatedMinor:120,effectiveDate}])
  await expect(panel.getByText('Invoice effective date · '+effectiveDate)).toBeVisible()
  expect(purchase.deliveries[0].itemCostMinor).toBe(1234)
})

for (const delayedCommits of [true, false]) {
  test('a size-rejected invoice retry ' + (delayedCommits ? 'keeps a delayed original pending' : 'releases a superseded revision'), async ({page}) => {
    const f = await fixture(page)
    await page.goto('/#receiving/' + f.paid.purchaseId)
    const panel = page.getByRole('region', {name:'Purchase invoice'})
    const pending = page.getByRole('region', {name:'Pending confirmations'})
    const retry = pending.getByRole('button', {name:'Retry command'})
    const endpoint = '/api/v1/receiving/invoice-components'
    const headers = {...f.headers, 'Content-Type':'application/json'}
    await startEntry(panel,'freight','1.20','Fictional carrier bill')
    let original = ''
    await page.route('**'+endpoint, async route => {
      original = route.request().postData()!
      await route.abort('connectionreset')
    }, {times:1})
    await panel.getByRole('button', {name:'Save invoice entry'}).click()
    await expect(pending).toContainText('Fictional carrier bill')
    const body = JSON.parse(original)
    await page.reload()
    await expect(pending).toContainText(body.commandId)
    if (!delayedCommits) {
      await f.write('receiving/invoice-components', body.expectedRevision, {purchaseId:body.purchaseId,
        currency:body.currency, componentKind:'fee', amountMinor:0, source:'Separate waived fee'})
    }
    await page.route('**'+endpoint, async route => {
      expect(route.request().postData()).toBe(original)
      const postData = original + ' '.repeat(16384)
      const oversized = await route.fetch({postData, headers:{...route.request().headers(), 'content-length':String(Buffer.byteLength(postData))}})
      expect(oversized.status()).toBe(413)
      expect((await oversized.json()).code).toBe('request_too_large')
      await route.fulfill({response:oversized})
      await oversized.dispose()
    }, {times:1})
    await retry.click()
    if (!delayedCommits) {
      await expect(panel.getByRole('button', {name:'Add invoice entry'})).toBeEnabled()
      await expect(pending).toHaveCount(0)
      const rejected = await page.request.post(endpoint, {headers, data:original})
      expect(rejected.status()).toBe(409)
      expect((await rejected.json()).code).toBe('revision_conflict')
      const [purchase] = await purchases(page,[body.purchaseId])
      expect(purchase.invoice!.components.map(row => row.source)).toEqual(['Separate waived fee'])
      return
    }
    await expect(page.getByRole('alert')).toContainText('original invoice entry is still pending')
    await expect(pending).toContainText(body.commandId)
    await expect(panel.getByRole('button', {name:'Add invoice entry'})).toBeDisabled()
    const late = await page.request.post(endpoint, {headers, data:original})
    expect(late.status()).toBe(200)
    const receipt = await late.json()
    await page.reload()
    await expect(pending).toContainText(body.commandId)
    const replay = page.waitForResponse(response => response.url().endsWith(endpoint) && response.request().method() === 'POST')
    await retry.click()
    const confirmed = await replay
    expect(confirmed.request().postData()).toBe(original)
    expect(await confirmed.json()).toEqual(receipt)
    await expect(pending).toHaveCount(0)
    await expect(panel.getByRole('listitem').filter({hasText:'Fictional carrier bill'})).toHaveCount(1)
    const [purchase] = await purchases(page,[body.purchaseId])
    expect(purchase.revision).toBe(body.expectedRevision + 1)
  })
}

test('Workbench requires consistent totals and server support before offering invoice entry', async ({page}) => {
  const f = await fixture(page)
  const current = '**/api/v1/receiving/current?**'
  await page.route(current, async route => {
    const response = await route.fetch()
    const body = await response.json()
    body.purchases = body.purchases.filter((p: {id:string}) => p.id === f.paid.purchaseId)
    delete body.purchases[0].invoice
    const headers = {...response.headers()}
    delete headers['x-brickvault-invoice-components']
    delete headers['content-length']
    await route.fulfill({status:200, headers, json:body})
    await response.dispose()
  })
  await page.goto('/#receiving/'+f.paid.purchaseId)
  await expect(page.getByRole('heading',{name:f.paid.purchase})).toBeVisible()
  await expect(page.getByText('Known purchase components',{exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'Add invoice entry'})).toHaveCount(0)
  await page.unroute(current)
  await page.route(current, async route => {
    const response = await route.fetch()
    const body = await response.json()
    body.purchases.find((p: {id:string}) => p.id === f.paid.purchaseId).invoice.knownNetMinor = '0'
    await route.fulfill({response, json:body})
    await response.dispose()
  })
  await page.getByRole('button',{name:'Refresh',exact:true}).click()
  await expect(page.getByRole('alert')).toContainText('could not verify the server response')
  await expect(page.getByRole('button',{name:'New purchase'})).toBeDisabled()
})
