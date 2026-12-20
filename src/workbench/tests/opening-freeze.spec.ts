import { expect } from '@playwright/test'
import { signIn, audit } from './bin-fixture'
import { test } from './trusted'
import type { OrderDetail } from '../src/fulfillmentOrders'

if (process.env.BV_PREPARED_RECEIPT === '1') {
  test('blocks handoff of a parcel with postage issued before admission', async ({ page }, info) => {
    await page.goto('/#fulfillment/71049/custody')
    await signIn(page)
    const order = page.getByRole('region', { name: 'Order custody' })
    await expect(order).toContainText('Picking, packing and carrier handoff are on hold')
    const parcels = page.getByRole('region', { name: 'Parcels', exact: true })
    await expect(parcels).toContainText('FREEZE-BOX')
    await expect(parcels.getByRole('button', { name: 'Record carrier handoff' })).toBeDisabled()
    await audit(page)
    if (process.env.BV_REVIEW_OPENING === '1')
      await page.screenshot({ path: info.outputPath('freeze-prepared.png'), fullPage: true })
    await parcels.getByRole('link', { name: 'Shipping documents and postage' }).click()
    await expect(page.getByText(/Shipping is on hold/)).toBeVisible()
    const saved = page.getByRole('region', { name: 'Issued documents' })
    await expect(saved).toContainText('TRAIN-FREEZE-71049')
    await expect(saved).toContainText('Historical copy only')
    await expect(page.getByRole('region', { name: 'Print documents' }).getByRole('button')).toHaveCount(0)
    await audit(page)
  })
} else test('holds the new sale separately from the changed opening order after restart', async ({ page }, info) => {
  await page.setViewportSize({ width: 1360, height: 900 })
  await page.goto('/#fulfillment/502/shipping')
  await signIn(page)
  const documents = page.getByRole('region', { name: 'Print documents' })
  const hold = documents.getByText(/Shipping is on hold/)
  await expect(hold).toContainText('opening lot without a matching reservation')
  await expect(documents).not.toContainText('No pieces remain')
  await expect(documents.getByRole('button')).toHaveCount(0)
  await expect(page.getByRole('region', { name: 'Carrier handoff' })).toHaveCount(0)
  await expect(page.getByRole('region', { name: 'Postage and tracking' })).toHaveCount(0)
  await audit(page)
  if (process.env.BV_REVIEW_OPENING === '1')
    await page.screenshot({ path: info.outputPath('freeze-desktop.png') })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.reload()
  await expect(hold).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await audit(page)
  if (process.env.BV_REVIEW_OPENING === '1')
    await page.screenshot({ path: info.outputPath('freeze-mobile.png') })

  await page.goto('/#fulfillment/501/shipping')
  await expect(documents.getByText(/Only saved copies are available/)).toBeVisible()
  await expect(hold).toHaveCount(0)
  await expect(documents.getByRole('button')).toHaveCount(0)
  await page.getByRole('link', { name: 'Order details' }).click()
  await expect(page.getByRole('region', { name: 'Opening reservations' })).toContainText('3 reserved')
  const demand = page.getByRole('region', { name: 'Opening stock demand' })
  await expect(demand).toContainText('1 still short · 2 more requested · 1 unclaimed in eligible bins')
  await expect(demand.getByRole('listitem')).toHaveCount(4)
  for (const [name, text] of [
    ['Order 501', '4 requested · 3 protected · 1 more'],
    ['Order 502', '1 requested · 0 protected · 1 more'],
    ['Bin A-01', '3 protected · 1 held for builds · 0 unclaimed'],
    ['Bin A-02', '0 protected · 0 held for builds · 1 unclaimed']
  ]) await expect(demand.getByRole('listitem').filter({ hasText: name })).toContainText(text!)
  await expect(demand.getByRole('button')).toHaveCount(0)
  await expect(page.getByRole('region', { name: 'Order lines' })).not.toContainText('unbacked')
  await page.setViewportSize({ width: 1360, height: 900 })
  await audit(page)
  if (process.env.BV_REVIEW_OPENING === '1')
    await page.screenshot({ path: info.outputPath('shared-demand-wide.png') })
  await demand.getByRole('link', { name: 'Order 502' }).click()
  await expect(demand).toContainText('Order 502 (this order)')
  await page.setViewportSize({ width: 320, height: 780 })
  await page.reload()
  await expect(demand).toContainText('1 still short')
  await expect(demand.getByRole('link', { name: 'Order 501' })).toHaveAttribute('href', '#fulfillment/501')
  await expect(demand.getByRole('link', { name: 'Bin A-02' })).toHaveAttribute('href', /^#locations\//)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  await audit(page)
  if (process.env.BV_REVIEW_OPENING === '1')
    await demand.screenshot({ path: info.outputPath('shared-demand-narrow.png') })

  // An opening reservation can precede the first accepted order read.
  await page.route('**/fulfillment/orders/502', async route => {
    const response = await route.fetch()
    const body: OrderDetail = await response.json()
    const review = body.openingDemandReviews[0]!
    const pending = review.orders[0]!
    pending.revision = pending.requestedQuantity = pending.incrementalQuantity = null
    pending.blockers.push('untrusted-order')
    review.blockers.push('untrusted-order')
    review.incrementalQuantity = review.eligibleUnclaimedQuantity = review.shortfall = null
    await route.fulfill({ response, json:body })
  }, { times:1 })
  await page.reload()
  await expect(demand).toContainText('Order 501 · Awaiting order details')
  await expect(demand.getByRole('link', { name: 'Order 501' })).toHaveCount(0)
  await expect(demand).not.toContainText('still short')
  await expect(demand).not.toContainText('No projected shortage')

  for (const error of ['duplicate', 'stale', 'wrong revision', 'blocked row']) {
    await page.route('**/fulfillment/orders/502', async route => {
      const response = await route.fetch()
      const body: OrderDetail = await response.json()
      const review = body.openingDemandReviews[0]!
      if (error === 'duplicate') review.positions.push(review.positions[0]!)
      if (error === 'stale') review.blockers.push('stale-order')
      if (error === 'wrong revision') {
        review.positions[0]!.blockers.push('count-shortage')
        review.blockers.push('count-shortage')
        review.orders[1]!.revision = 4
      }
      if (error === 'blocked row') {
        review.orders[0]!.blockers.push('identity-changed')
        review.blockers.push('identity-changed')
        review.incrementalQuantity = review.eligibleUnclaimedQuantity = review.shortfall = null
      }
      await route.fulfill({ response, json:body })
    }, { times:1 })
    await page.reload()
    await expect(page.getByRole('button', { name: 'Refresh order', exact:true })).toBeVisible()
    await expect(demand).toHaveCount(0)
    await page.getByRole('button', { name: 'Refresh order', exact:true }).click()
    await expect(demand).toContainText('1 still short')
  }
})
