import { expect } from '@playwright/test'
import { signIn, audit } from './bin-fixture'
import { test } from './trusted'

if (process.env.BV_SHARED_TRACKING === '1') {
  test('distinguishes named parcels sharing one tracking number', async ({ page }) => {
    await page.goto('/#fulfillment/501/shipping')
    await signIn(page)
    const steps = page.getByRole('region', { name: 'Marketplace dispatch' })
    const tracking = steps.getByRole('listitem').filter({ hasText: 'Parcel tracking TRAIN-SHARED' })
    await expect(tracking).toHaveCount(2)
    for (const label of ['BOX-A', 'BOX-B'])
      await expect(tracking.filter({ hasText: 'Parcel ' + label })).toHaveCount(1)
    await expect(steps.getByRole('listitem').filter({ hasText: 'Drive Thru' })).toHaveCount(1)
    await audit(page)
  })
} else if (process.env.BV_OPENING_CANCELLED === '1') {
  test('reconciles a cancellation received after the final handoff', async ({ page }) => {
    await page.goto('/#fulfillment/501')
    await signIn(page)
    const action = 'Reconcile the changed order with its shipped parcels'
    await expect(page.getByText(action, { exact: true })).toBeVisible()
    const reservations = page.getByRole('region', { name: 'Opening reservations' })
    await expect(reservations).toContainText('0 reserved · 0 in bins · 0 in tote · 0 packed · 3 shipped')
    await expect(reservations).not.toContainText('remain reserved separately')
    await expect(reservations).toContainText('Check the carrier receipts')
    await page.getByRole('link', { name: 'Picking, packing and recovery' }).click()
    await expect(page.getByRole('region', { name: 'Order custody' })).toContainText(action)
    const stock = page.getByRole('region', { name: 'Opening stock' })
    await expect(stock).toContainText('3 shipped')
    await expect(stock.getByRole('button')).toHaveCount(0)
    await page.getByRole('link', { name: 'Order 501', exact: true }).click()
    await page.getByRole('link', { name: 'Documents and shipping' }).click()
    const receipts = page.getByRole('region', { name: 'Carrier handoff' })
    await expect(receipts).toContainText('TRAIN-A')
    await expect(receipts).toContainText('TRAIN-B')
    await expect(receipts.getByRole('button')).toHaveCount(0)
    const steps = page.getByRole('region', { name: 'Marketplace dispatch' })
    await expect(steps.getByRole('listitem')).toHaveCount(4)
    await expect(steps).toContainText('Parcel tracking TRAIN-B')
    await expect(page.getByText(/Only saved copies are available/)).toBeVisible()
    await audit(page)
  })
} else test('records separate tracking and one opening handoff despite lost replies', async ({ page }, info) => {
  await page.goto('/#fulfillment/501/shipping')
  await signIn(page)
  const docs = page.getByRole('region', { name: 'Issued documents' })
  await expect(page.getByRole('region', { name: 'Marketplace dispatch' })).toContainText('Simulator only.')
  const postage = page.getByRole('region', { name: 'Postage and tracking' })
  const handoff = page.getByRole('region', { name: 'Carrier handoff' })
  const review = handoff.getByRole('button', { name: 'Review carrier handoff' })
  const choose = page.getByLabel('Packed parcel')
  await expect(page.getByText(/Opening stock rehearsal/)).toBeVisible()
  await expect(choose.locator('option')).toHaveText(['BOX-A · 1 packed', 'BOX-B · 1 packed'])
  await expect(review).toHaveCount(0)
  await page.getByRole('button', { name: 'Issue pick list' }).click()
  await expect(docs.getByRole('listitem')).toHaveCount(1)
  await expect(docs).toContainText('Saved snapshot. Check current quantities')
  await expect(docs.getByRole('link', { name: 'Pick and pack' })).toHaveAttribute('href', '#fulfillment/501/custody')
  await page.getByRole('button', { name: 'Issue packing slip' }).click()
  await expect(docs).toContainText('Packing slip · Letter')
  await expect(docs.getByRole('listitem').first()).toContainText('BOX-A')
  let writes = 0
  page.on('request', r => {
    if (r.method() === 'POST' && r.url().endsWith('/fulfillment/postage')) writes++
  })
  const confirm = postage.getByRole('checkbox')
  const save = postage.getByRole('button', { name: 'Record purchased postage' })
  for (const label of ['A', 'B']) {
    await choose.selectOption({ label: 'BOX-' + label + ' · 1 packed' })
    const carrier = postage.getByLabel('Carrier', { exact: true })
    await expect(carrier).toHaveValue('')
    await expect(confirm).not.toBeChecked()
    await carrier.fill('Training Carrier')
    await postage.getByLabel('Service').fill('Training service')
    await postage.getByLabel('Purchase reference').fill('TRAINING-PURCHASE-' + label)
    await postage.getByLabel('Actual postage').fill('4.875')
    await expect(save).toBeDisabled()
    await confirm.check()
    const tracking = postage.getByLabel('Tracking number')
    await save.click()
    await expect(tracking).toBeFocused()
    await tracking.fill('TRAIN-' + label)
    expect(writes).toBe(label === 'A' ? 0 : 1)
    if (label === 'B') {
      await page.setViewportSize({ width: 390, height: 844 })
      await page.route('**/fulfillment/postage', async route => {
        const response = await route.fetch()
        expect(response.status()).toBe(200)
        await response.dispose()
        await route.abort('connectionreset')
      }, { times: 1 })
    }
    await audit(page)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    if (process.env.BV_REVIEW_OPENING === '1')
      await page.screenshot({ path: info.outputPath('shipping-' + label + '.png'), fullPage: true })
    const lost = label === 'B'
      ? page.waitForEvent('requestfailed', r => r.method() === 'POST' && r.url().endsWith('/fulfillment/postage'))
      : undefined
    await save.click()
    if (lost) {
      await lost
      const pending = page.getByRole('region', { name: 'Pending fulfillment command' })
      await expect(pending).toBeVisible()
      await page.reload()
      await expect(docs).toContainText('TRAIN-B')
      await pending.getByRole('button', { name: 'Check saved command' }).click()
      await expect(page.getByText(/Verified saved request/)).toBeVisible()
      await expect(pending).toHaveCount(0)
    }
    await expect(docs.getByRole('listitem').filter({ hasText: 'TRAIN-' + label })).toContainText('BOX-' + label)
  }
  await expect(docs.getByRole('listitem')).toHaveCount(4)
  expect(writes).toBe(2)
  await page.getByRole('link', { name: 'Order details' }).click()
  await page.getByRole('button', { name: 'Record address correction' }).click()
  await page.getByLabel('Complete address').fill('17 Training Avenue')
  await page.getByLabel('Decision reason').fill('Verified fictional address change')
  await page.getByRole('button', { name: 'Confirm address decision' }).click()
  await expect(page.getByText('Approved destination')).toBeVisible()
  await page.getByRole('link', { name: 'Documents and shipping' }).click()
  await expect(postage).toContainText('17 Training Avenue')
  await expect(postage).toContainText('Verify the original label and service')
  await expect(confirm).not.toBeChecked()
  await expect(docs.getByText(/Historical copy only/)).toHaveCount(3)
  await expect(postage.getByRole('button', { name: 'Confirm existing postage' })).toBeDisabled()
  await audit(page)
  expect(writes).toBe(2)

  // Both tracking numbers are historical after the address change. Recheck just BOX-A.
  await expect(review).toHaveCount(0)
  await expect(handoff).toContainText('Confirm current postage and tracking for parcel BOX-A')
  await confirm.check()
  await postage.getByRole('button', { name: 'Confirm existing postage' }).click()
  await expect(review).toBeEnabled()
  await expect(docs.getByRole('listitem')).toHaveCount(5)
  await expect(handoff).toContainText('Training Carrier · TRAIN-A')
  await expect(handoff).toContainText('$0.001 item cost')
  expect(writes).toBe(3)
  const form = handoff.getByRole('form', { name: 'Inspect carrier handoff' })
  const order = form.getByLabel('Confirm order number')
  await review.click()
  await order.fill('501')
  await choose.selectOption({ label: 'BOX-B · 1 packed' })
  await expect(form).toHaveCount(0)
  await expect(review).toHaveCount(0)
  await choose.selectOption({ label: 'BOX-A · 1 packed' })
  await review.click()
  await expect(order).toBeFocused()
  const fields = [
    ['Confirm order number', '502', '501', 'order number differs'],
    ['Confirm parcel label', 'BOX-B', 'BOX-A', 'label differs'],
    ['Confirm tote code', 'TWO', 'ONE', 'tote differs'],
    ['Confirm tracking number', 'TRAIN-B', 'TRAIN-A', 'tracking number differs'],
    ['Confirm piece count', '2', '1', 'full count'],
  ]
  for (const [field, wrong] of fields) {
    await expect(form.getByLabel(field)).toHaveValue('')
    await form.getByLabel(field).fill(wrong)
  }
  await form.getByLabel('Carrier receipt or collection evidence').fill('Training collection receipt 501-A')
  const record = form.getByRole('button', { name: 'Record carrier handoff' })
  let handoffs = 0
  page.on('request', r => {
    if (r.method() === 'POST' && r.url().endsWith('/fulfillment/opening-handoffs')) handoffs++
  })
  await expect(form.getByRole('checkbox')).not.toBeChecked()
  await record.click()
  await expect(form.getByRole('checkbox')).toBeFocused()
  await form.getByRole('checkbox').check()
  for (const [field, , correct, error] of fields) {
    await record.click()
    await expect(form.getByRole('alert')).toContainText(error)
    await expect(form.getByLabel(field)).toBeFocused()
    await form.getByLabel(field).fill(correct)
  }
  expect(handoffs).toBe(0)
  async function checkDocumentWarnings() {
    const warnings = docs.getByText(/Historical copy only|Saved snapshot/)
    expect(await warnings.count()).toBeGreaterThan(0)
    expect(await warnings.evaluateAll(notes => notes.every(note => {
      const bounds = note.getBoundingClientRect()
      const issued = note.nextElementSibling?.getBoundingClientRect()
      const title = note.previousElementSibling?.getBoundingClientRect()
      return title && issued && bounds.top >= title.bottom && bounds.bottom <= issued.top
    }))).toBe(true)
  }
  await checkDocumentWarnings()
  await audit(page)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  if (process.env.BV_REVIEW_OPENING === '1')
    await page.screenshot({ path: info.outputPath('opening-handoff-mobile.png'), fullPage: true })

  // The carrier has the parcel. Losing the reply must never cause a second handoff.
  await page.route('**/fulfillment/opening-handoffs', async route => {
    const response = await route.fetch()
    expect(response.status()).toBe(200)
    await response.dispose()
    await route.abort('connectionreset')
  }, { times: 1 })
  const lostHandoff = page.waitForEvent('requestfailed', r =>
    r.method() === 'POST' && r.url().endsWith('/fulfillment/opening-handoffs'))
  await record.click()
  await lostHandoff
  const pending = page.getByRole('region', { name: 'Pending fulfillment command' })
  await expect(pending).toContainText('fulfillment-opening-handoff')
  await page.reload()
  await expect(pending).toContainText('fulfillment-opening-handoff')
  await expect(handoff).toContainText('Parcel BOX-A · 1 shipped')
  await expect(page.getByRole('button', { name: 'Issue packing slip' })).toBeDisabled()
  await pending.getByRole('button', { name: 'Check saved command' }).click()
  await expect(page.getByText(/Verified saved request/)).toBeVisible()
  await expect(pending).toHaveCount(0)
  await expect(choose.locator('option')).toHaveText(['BOX-B · 1 packed'])
  await expect(handoff).toContainText('Training collection receipt 501-A')
  await expect(handoff).toContainText('Training Carrier · TRAIN-A')
  await expect(review).toHaveCount(0)
  const copies = docs.getByRole('listitem').filter({ hasText: 'BOX-A' })
  await expect(copies).toHaveCount(3)
  await expect(copies.getByText(/Historical copy only/)).toHaveCount(3)
  await expect(copies.getByRole('button', { name: 'Open printable document' })).toHaveCount(3)
  const steps = page.getByRole('region', { name: 'Marketplace dispatch' })
  await expect(steps.getByRole('button')).toHaveCount(0)
  await expect(steps.getByRole('listitem')).toHaveCount(3)
  await expect(steps).toContainText('Parcel tracking TRAIN-A')
  await expect(steps).not.toContainText('TRAIN-B')
  await page.setViewportSize({ width: 1280, height: 900 })
  await checkDocumentWarnings()
  await audit(page)
  if (process.env.BV_REVIEW_OPENING === '1')
    await page.screenshot({ path: info.outputPath('opening-handoff-desktop.png'), fullPage: true })
  await page.getByRole('link', { name: 'Order details' }).click()
  await expect(page.getByRole('region', { name: 'Opening reservations' })).toContainText(
    '2 reserved · 1 in bins · 0 in tote · 1 packed · 1 shipped')
  await page.getByRole('link', { name: 'Picking, packing and recovery' }).click()
  const stock = page.getByRole('region', { name: 'Opening stock' })
  await expect(stock).toContainText('Parcel BOX-A · Tote ONE · 1 shipped')
  await expect(stock).toContainText('Parcel BOX-B · Tote ONE · 1 packed')
  await expect(stock).toContainText('0 of 2 still in tote · 1 packed · 1 shipped')
  await expect(stock).not.toContainText('1 returned')
  await expect(stock.getByRole('button', { name: 'Inspect and unpack' })).toHaveCount(1)
  await expect(stock.getByRole('button', { name: 'Pick units' })).toBeEnabled()
  expect(handoffs).toBe(1)
  expect(writes).toBe(3)
})
