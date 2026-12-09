import { expect, type Page } from '@playwright/test'
import { audit, signIn } from './bin-fixture'
import { test } from './trusted'
import type { BuyerHistory } from '../src/api'

const capabilities = { 'X-BrickVault-Buyer-Demand': '1', 'X-BrickVault-Set-Contents': '1',
  'X-BrickVault-Price-Scale': '1' }

async function readHistory(page: Page, path: string, buyerAfter?: string, buyer = true) {
  return page.evaluate(async ({ path, buyerAfter, headers, buyer }) => {
    const url = new URL(path, location.origin)
    url.searchParams.set('limit', '1')
    if (buyerAfter) url.searchParams.set('buyerAfter', buyerAfter)
    const opts = new Headers(headers)
    if (!buyer) opts.delete('X-BrickVault-Buyer-Demand')
    const response = await fetch(url, { headers: opts })
    return { status: response.status, body: await response.json() as { buyerHistory?: BuyerHistory; code?: string } }
  }, { path, buyerAfter, headers: capabilities, buyer })
}

test('traces retained buyer stock to the original order line and reconciles the offer history', async ({ page }) => {
  const failures: string[] = []
  page.on('pageerror', err => failures.push(err.message))
  await page.goto('/#order-discovery/71051/customer-demand')
  await signIn(page)
  const line = page.getByRole('region', { name: 'Buyer demand for lot 41493' })
  await expect(line).toContainText('The protected quantity is 2 pending review.')
  const source = line.getByRole('link', { name: 'View accepted lot 41493 and ownership evidence' })
  await expect(source).toHaveAttribute('href', '#order-discovery/71051/revisions/4/lots/41493')
  await source.click()
  const accepted = page.getByRole('region', { name: 'Original accepted line' })
  await expect(accepted.getByText('41493', { exact: true })).toBeVisible()
  await expect(accepted.locator('dt').filter({hasText:'Accepted revision'}).locator('..').locator('dd')).toHaveText('4')
  await expect(accepted.locator('dt').filter({hasText:/^Quantity$/}).locator('..').locator('dd')).toHaveText('1')
  await page.goBack()
  const position = line.getByRole('region').filter({ has: page.getByRole('heading',{ name:'Bin AMEND-49' }) })
  const positionLink = position.locator('dt').filter({hasText:'Receipt position ID'}).locator('..').locator('dd a')
  const positionId = (await positionLink.textContent())!
  const offerId = (await line.getByText(/^Local offer /).textContent())!.split(' ').at(-1)!
  await positionLink.click()
  const history = page.getByRole('region', { name:'Buyer reservation history' })
  await expect(history).toContainText('2 currently reserved for buyers.')
  const reserve = history.getByRole('listitem').filter({ hasText: 'Order 71051' })
  await expect(reserve).toHaveCount(1)
  await expect(reserve).toContainText('+2 buyer reserved')
  await expect(reserve).toContainText('-1 offer backed')
  await expect(history.getByRole('listitem')).toHaveCount(9)
  await page.getByRole('link',{name:'View posted loss receipt'}).click()
  const posting = page.getByRole('dialog',{name:'Posted stock loss'})
  await expect(posting.getByText('Protected buyer reservations',{exact:true}).locator('xpath=following-sibling::dd[1]')).toHaveText('2')
  await page.goBack()
  await expect(history).toBeVisible()
  const timelinePath = '/api/v1/inventory/positions/'+positionId+'/timeline?withdrawals=true&quarantine=true&closures=true&recoveries=true&partOuts=true'
  const olderClient = await readHistory(page,timelinePath,undefined,false)
  expect([olderClient.status,olderClient.body.code]).toEqual([426,'buyer_reservation_client_upgrade_required'])
  const firstPage = await readHistory(page,timelinePath)
  expect(firstPage.status).toBe(200)
  const cursor = firstPage.body.buyerHistory!.nextAfter!
  const nextPage = await readHistory(page,timelinePath,cursor)
  expect(nextPage.status).toBe(200)
  expect(firstPage.body.buyerHistory!.changes[0].eventId).not.toBe(nextPage.body.buyerHistory!.changes[0].eventId)
  await page.getByRole('link',{name:'Review draft offer backing at this position'}).click()
  await page.getByRole('link',{name:'Review offer '+offerId,exact:true}).click()
  await expect(history).toContainText('1 converted to buyer reservations. 0 still backing the offer.')
  await expect(history.getByRole('listitem')).toHaveCount(3)
  const released = history.getByRole('listitem').filter({hasText:'Order 71050'}).filter({hasText:'-3 buyer reserved'})
  await expect(released).toContainText('+1 offer backed')
  await expect(released.getByRole('link',{name:'View lot 41493 in revision 1'})).toHaveAttribute('href','#order-discovery/71050/revisions/1/lots/41493')
  const offerPath='/api/v1/inventory/positions/'+positionId+'/draft-backing/'+offerId+'/history?quarantine=true&pooledOffers=true'
  const wrongScope = await readHistory(page,offerPath,cursor)
  expect([wrongScope.status,wrongScope.body.code]).toEqual([400,'invalid_buyer_history_cursor'])
  const deltas: Array<[number,number]> = []
  let after: string | undefined
  do {
    const response = await readHistory(page,offerPath,after)
    expect(response.status).toBe(200)
    const batch = response.body.buyerHistory!
    expect(batch.changes).toHaveLength(1)
    deltas.push([batch.changes[0].reservedDelta,batch.changes[0].offerBackingDelta])
    after = batch.nextAfter ?? undefined
  } while (after && deltas.length < 4)
  expect(deltas).toEqual([[2,-1],[-3,1],[3,-1]])
  await audit(page)
  await reserve.getByRole('link',{name:'View order 71051 revision 1'}).click()
  await expect(page.getByRole('heading',{name:'Historical accepted revision 1'})).toBeVisible()
  expect(failures).toEqual([])
})
