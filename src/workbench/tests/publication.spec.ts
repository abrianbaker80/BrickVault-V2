import { expect } from '@playwright/test'
import { audit, fixture } from './bin-fixture'
import { test } from './trusted'

test('queues one listing from its offer, then follows its confirmed wire receipt', async ({ page }, testInfo) => {
  const f = await fixture(page)
  const catalogId = await f.write('catalog', 0, {itemType:'set',itemNumber:'TRAIN-' + f.a.code,variant:null,
    name:'Fictional train',colorState:'not-applicable',colorId:null,condition:'used',completeness:'complete',
    source:'Publication qualification',license:'operator-owned',mapping:'confirmed'})
  const setContents = {includesBox:true,includesInstructions:true}
  const purchaseId = await f.write('receiving/purchases',0,{reference:'TRAIN-' + f.a.code,source:'Fictional supplier',
    currency:'USD',orderedQuantity:2,pendingChargeMinor:null})
  const deliveryId = await f.write('receiving/deliveries',1,{purchaseId,catalogId,quantity:2,itemCostMinor:1500,
    reference:'Inspected trains',setContents})
  const placementId = await f.write('receiving/putaway',2,{purchaseId,catalogId,deliveryId,locationId:f.a.id,
    confirmedLocationCode:f.a.code,quantity:2,setContents})
  await f.write('receiving/offers',3,{purchaseId,catalogId,currency:'USD',unitPriceMinor:1950,setContents,
    backing:[{placementId,quantity:2}]})
  await page.goto('/#receiving/' + purchaseId)
  await page.getByRole('link', {name:'Manage simulator listing'}).first().click()
  await expect(page.getByRole('heading', {name:'Manage simulator listing',exact:true})).toBeVisible()
  const editor = page.getByRole('region', {name:'Prepare a listing change'})
  await editor.getByLabel('Listing action').selectOption('create')
  await editor.getByLabel('Starting quantity').fill('1')
  await editor.getByLabel('Buyer-visible description').fill('Original box and printed instructions included')
  await editor.getByLabel('Reason', {exact:true}).fill('List one inspected training set')
  await editor.getByRole('button', {name:'Review listing request'}).click()
  await expect(editor.getByRole('button', {name:'Confirm listing request'})).toBeEnabled()
  await editor.getByRole('button', {name:'Confirm listing request'}).click()
  const journal = page.getByRole('region', {name:'Publication journal'})
  await expect(journal.locator('article')).toHaveCount(1)
  await expect(async () => {
    await page.getByRole('button', {name:'Refresh', exact:true}).click()
    await expect(journal.locator('article').getByText('Confirmed', {exact:true})).toBeVisible({timeout:2000})
  }).toPass({timeout:35000,intervals:[1000,1500]})
  await journal.locator('summary').click()
  await expect(journal).toContainText('Store attempt')
  await expect(journal).toContainText('Affected lots')
  await expect(journal).toContainText('Original box and printed instructions included')
  await audit(page)
  await page.screenshot({path:testInfo.outputPath('listing-request-desktop.png'),fullPage:true})
  await page.setViewportSize({width:320,height:760})
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
  await page.screenshot({path:testInfo.outputPath('listing-request-mobile.png'),fullPage:true})
})
