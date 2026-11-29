import { expect, type Locator, type Page } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { audit, fixture, purchases } from './bin-fixture'
import { test } from './trusted'

async function openPreview(page: Page, purchaseId: string, offerId: string) {
  await page.goto('/#receiving/' + purchaseId)
  const offer = page.getByRole('list', {name:'Unpublished offers'}).getByRole('listitem')
    .filter({has: page.getByText('Offer ' + offerId, {exact:true})})
  await offer.getByRole('button', {name:'Preview listing quantities'}).click()
  return page.getByRole('dialog', {name:'Preview listing quantities'})
}

async function calculate(panel: Locator, quantity: string, destination: 'public' | 'stockroom') {
  await panel.getByLabel('Listing destination').selectOption(destination)
  await panel.getByLabel('Quantity to preview').fill(quantity)
  await panel.getByRole('button', {name:'Calculate preview'}).click()
}

async function expectTarget(panel: Locator, publicUnits: number, stockroom: number, withheld: number) {
  const region = panel.getByRole('region', {name:'Listing preview result'})
  await expect(region.getByRole('heading', {name:'Proposed quantities'})).toBeVisible()
  await expect(region.locator('dd')).toHaveText([String(publicUnits), String(stockroom), String(withheld)])
  await expect(region).toContainText('BrickLink quantity has never been observed')
}

test('a boxed set previews public and stockroom quantities from either purchase without changing a draft', async ({page}, info) => {
  const f = await fixture(page)
  const catalogId = await f.write('catalog', 0, {itemType:'set', itemNumber:'TRAIN-'+f.a.code, variant:null,
    name:'Fictional train', colorState:'not-applicable', colorId:null, condition:'used', completeness:'complete',
    source:'Preview qualification', license:'operator-owned', mapping:'confirmed'})
  const contents = {includesBox:true, includesInstructions:true}
  async function receive(bin: typeof f.a, amount: number, currency: string) {
    const purchaseId = await f.write('receiving/purchases', 0, {reference:'TRAIN-'+bin.code, source:'Fictional supplier',
      currency, orderedQuantity:2, pendingChargeMinor:null})
    const deliveryId = await f.write('receiving/deliveries', 1, {purchaseId, catalogId, quantity:2,
      itemCostMinor:amount, reference:'Carton '+bin.code, setContents:contents})
    const placementId = await f.write('receiving/putaway', 2, {purchaseId, catalogId, deliveryId, locationId:bin.id,
      confirmedLocationCode:bin.code, quantity:2, setContents:contents})
    return {purchaseId, placementId}
  }
  const first = await receive(f.a, 500, 'USD'), second = await receive(f.b, 700, 'EUR')
  const offerId = await f.write('receiving/pooled-offers', 3, {purchaseId:first.purchaseId, catalogId, expectedCatalogRevision:1,
    currency:'IQD', unitPriceMinor:1250, setContents:contents, backing:[{placementId:first.placementId, quantity:1}],
    additionalSources:[{purchaseId:second.purchaseId, expectedRevision:3, backing:[{placementId:second.placementId, quantity:2}]}]})
  const ids = [first.purchaseId, second.purchaseId]
  const before = await purchases(page, ids)
  const methods: string[] = []
  page.on('request', request => { if (new URL(request.url()).pathname.endsWith('/target-preview')) methods.push(request.method()) })
  let panel = await openPreview(page, first.purchaseId, offerId)
  await expect(panel).toContainText('Box included · Instructions included')
  await expect(panel).toContainText('IQD 1.250 per unit')
  await expect(panel).toContainText('3 backed across 2 purchases')
  await calculate(panel, '2', 'public')
  await expectTarget(panel, 2, 0, 1)
  await page.screenshot({path:info.outputPath('preview-listing-desktop.png')})
  await panel.getByRole('button', {name:'Close listing preview'}).click()
  panel = await openPreview(page, second.purchaseId, offerId)
  await calculate(panel, '2', 'stockroom')
  await expectTarget(panel, 0, 2, 1)
  await page.setViewportSize({width:320, height:750})
  expect(await panel.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true)
  await page.screenshot({path:info.outputPath('preview-listing-compact.png')})
  await audit(page)
  await calculate(panel, '0', 'stockroom')
  await expectTarget(panel, 0, 0, 3)
  await calculate(panel, '4', 'public')
  const result = panel.getByRole('region', {name:'Listing preview result'})
  await expect(result).toContainText('The requested quantity exceeds the units backing this offer.')
  await expect(result.locator('dd')).toHaveCount(0)
  expect(methods).toEqual(['GET','GET','GET','GET'])
  expect(await purchases(page, ids)).toEqual(before)
  await panel.getByRole('button', {name:'Close listing preview'}).click()
  await f.write('inventory/draft-backing-withdrawals', 4, {purchaseId:first.purchaseId, positionId:first.placementId,
    offerId, locationId:f.a.id, confirmedLocationCode:f.a.code, quantity:1,
    expectedTotalOfferBackedQuantity:3, reason:'Withdraw the entire first contribution'})
  await page.reload()
  panel = await openPreview(page, first.purchaseId, offerId)
  await expect(panel).toContainText('2 backed across 1 purchase.')
  await calculate(panel, '2', 'public')
  await expectTarget(panel, 2, 0, 0)
  await panel.getByRole('button', {name:'Close listing preview'}).click()
  const entry = page.getByRole('list', {name:'Unpublished offers'}).getByRole('listitem')
    .filter({has:page.getByText('Offer ' + offerId, {exact:true})})
  await expect(entry.getByText('2 backed across 1 purchase', {exact:true})).toBeVisible()
  await expect(entry.getByRole('list', {name:'Contributing purchases'})).toContainText('0 backed')
})

test('changed backing requires a fresh receiving read and superseded preview replies cannot replace the new result', async ({page}) => {
  const f = await fixture(page)
  const panel = await openPreview(page, f.paid.purchaseId, f.firstOffer)
  const endpoint = '/api/v1/receiving/offers/' + f.firstOffer + '/target-preview'
  await f.write('inventory/draft-backing-withdrawals', 5, {purchaseId:f.paid.purchaseId, positionId:f.position,
    offerId:f.firstOffer, locationId:f.a.id, confirmedLocationCode:f.a.code, quantity:1,
    expectedTotalOfferBackedQuantity:3, reason:'One unit held back for inspection'})
  await calculate(panel, '2', 'public')
  await expect(panel).toContainText('The preview differs from the receiving records on screen')
  await expect(panel.getByRole('region', {name:'Listing preview result'})).toHaveCount(0)
  await panel.getByRole('button', {name:'Refresh receiving'}).click()
  await expect(panel).toContainText('2 backed across 1 purchase.')

  let arrived!: () => void, release!: () => void
  const started = new Promise<void>(resolve => { arrived = resolve })
  const resume = new Promise<void>(resolve => { release = resolve })
  await page.route('**'+endpoint+'?**', async route => {
    const real = await route.fetch()
    try { arrived(); await resume; await route.fulfill({response:real}) }
    finally { await real.dispose() }
  }, {times:1})
  const oldResponse = page.waitForResponse(response => {
    const url = new URL(response.url())
    return url.pathname === endpoint && url.searchParams.get('destination') === 'public' && url.searchParams.get('quantity') === '2'
  })
  try {
    await calculate(panel, '2', 'public')
    await started
    await calculate(panel, '1', 'stockroom')
    await expectTarget(panel, 0, 1, 1)
  } finally { release() }
  await (await oldResponse).finished()
  await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))
  await expectTarget(panel, 0, 1, 1)

  await page.route('**'+endpoint+'?**', async route => {
    const real = await route.fetch()
    try { await route.fulfill({response:real, json:{...await real.json(), workspaceId:randomUUID()}}) }
    finally { await real.dispose() }
  }, {times:1})
  await calculate(panel, '0', 'public')
  await expect(panel).toContainText('could not verify the server response')
  await expect(panel.getByRole('region', {name:'Listing preview result'})).toHaveCount(0)
  await page.route('**'+endpoint+'?**', async route => {
    const real = await route.fetch()
    try { await route.fulfill({response:real, json:{...await real.json(), observedQuantity:0}}) }
    finally { await real.dispose() }
  }, {times:1})
  await calculate(panel, '1', 'public')
  await expect(panel).toContainText('could not verify the server response')
  await expect(panel.getByRole('region', {name:'Listing preview result'})).toHaveCount(0)
  await page.route('**'+endpoint+'?**', route => route.fulfill({status:401, contentType:'application/json',
    json:{code:'session_required', message:'Sign in again.', correlationId:randomUUID()}}), {times:1})
  await calculate(panel, '1', 'public')
  await expect(page.getByLabel('Password')).toBeVisible()
})
