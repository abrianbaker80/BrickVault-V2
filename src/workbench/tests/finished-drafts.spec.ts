import { randomUUID } from 'node:crypto'
import { expect } from '@playwright/test'
import { createFinishedSet } from './finished-fixture'
import { test } from './trusted'

test('back and withdraw a finished set, replay creation, and explicitly reduce the next draft on loss', async ({ page }) => {
  const { f, headers, positionId, catalogId, contents, link } = await createFinishedSet(page)
  const currentHeaders = { ...headers, 'X-BrickVault-Finished-Drafts': '1' }
  await page.goto(link)
  const inspector = page.getByRole('complementary', { name: 'Finished item inspector' })
  const draft = inspector.getByRole('region', { name: 'Finished item draft' })
  const post = (url: URL) => url.pathname === '/api/v1/finished-drafts'
  async function prepare() {
    await draft.getByRole('button', { name: 'Create draft offer' }).click()
    await expect(draft).toContainText('Box included · No instructions')
    await draft.getByLabel('Confirm draft bin label').fill(f.b.code)
    await draft.getByLabel('Selling currency').fill('KWD')
    await draft.getByLabel('Unit price (KWD)').fill('12.3456')
    await draft.getByLabel('Draft reason').fill('Reviewed boxed display set')
    await draft.getByLabel('I confirm the item').check()
    const save = draft.getByRole('button', { name: 'Confirm draft offer' })
    await expect(save).toBeDisabled()
    await draft.getByLabel('Unit price (KWD)').fill('12.345')
    await draft.getByLabel('I confirm the item').check()
    return save
  }
  const create = await prepare()
  let receipt: unknown
  await page.route(post, async route => {
    const response = await route.fetch()
    expect(response.status(), await response.text()).toBe(200)
    receipt = await response.json()
    await response.dispose()
    await route.abort('connectionreset')
  }, { times: 1 })
  const issued = page.waitForRequest(request => post(new URL(request.url())))
  await create.click()
  const request = await issued, body = request.postDataJSON()
  expect(body).toMatchObject({ action: 'create', offerId: body.commandId, expectedDraftVersion: 0,
    positionId, locationId: f.b.id, confirmedLocationCode: f.b.code, catalogId, catalogRevision: 1,
    setContents: contents, currency: 'KWD', unitPriceMinor: 12345, confirmed: true })
  const pending = page.getByRole('region', { name: 'Pending confirmations' })
  await expect(pending).toContainText(body.commandId)
  await page.reload()
  const result = page.waitForResponse(response => post(new URL(response.url())))
  await pending.getByRole('button', { name: 'Retry command' }).click()
  const replay = await result
  expect(replay.status()).toBe(200)
  expect(await replay.json()).toEqual(receipt)
  expect(replay.request().postData()).toBe(request.postData())
  await expect(pending).toHaveCount(0)
  await page.goto(link)
  await draft.getByRole('button', { name: 'Withdraw draft backing' }).click()
  await expect(draft).toContainText(/KWD\s*12\.345/)
  await draft.getByLabel('Confirm draft bin label').fill(f.b.code)
  await draft.getByLabel('Draft reason').fill('Owner withdrew the display set')
  await draft.getByLabel('I confirm the item').check()
  const withdrawing = page.waitForResponse(response => post(new URL(response.url())))
  await draft.getByRole('button', { name: 'Confirm withdrawal' }).click()
  const withdrawn = await withdrawing
  expect(withdrawn.status(), await withdrawn.text()).toBe(200)
  expect(withdrawn.request().postDataJSON()).toMatchObject({ action: 'withdraw', offerId: body.offerId,
    expectedDraftVersion: 1, currency: 'KWD', unitPriceMinor: 12345, setContents: contents })
  const again = await prepare()
  const second = page.waitForResponse(response => post(new URL(response.url())))
  await again.click()
  const backed = await second
  expect(backed.status(), await backed.text()).toBe(200)
  const secondOffer = backed.request().postDataJSON().offerId
  expect(secondOffer).not.toBe(body.offerId)
  const missing = await page.request.post('/api/v1/finished-inspections', { headers: currentHeaders, data: {
    commandId: randomUUID(), positionId, locationId: f.b.id, confirmedLocationCode: f.b.code,
    expectedRevision: 1, expectedInspectionVersion: 0, countedQuantity: 0, assessment: 'missing',
    reason: 'The registered bin was empty', closeReview: false } })
  expect(missing.status(), await missing.text()).toBe(200)
  await page.reload()
  await expect(draft).toContainText('Backing suspended for review')
  await inspector.getByRole('button', { name: 'Post finished item loss' }).click()
  const loss = page.getByRole('dialog', { name: 'Post finished item loss' })
  await loss.getByLabel('Confirm source bin label').fill(f.b.code)
  await loss.getByLabel('Reason', { exact: true }).fill('Search complete; reduce this specific draft')
  await loss.getByRole('checkbox', { name: /I confirm the item is missing/ }).check()
  await expect(loss.getByRole('button', { name: 'Confirm loss' })).toBeDisabled()
  await loss.getByRole('checkbox', { name: 'Reduce draft offer ' + secondOffer, exact: false }).check()
  await loss.getByRole('checkbox', { name: /I confirm the item is missing/ }).check()
  const posting = page.waitForResponse(response => new URL(response.url()).pathname === '/api/v1/finished-dispositions')
  await loss.getByRole('button', { name: 'Confirm loss' }).click()
  const lost = await posting
  expect(lost.status(), await lost.text()).toBe(200)
  expect(lost.request().postDataJSON()).toMatchObject({ reducedOfferId: secondOffer, reducedDraftVersion: 3 })
  await expect(inspector).toContainText('Lost · 0 on hand')
  const lossReceipt = await lost.json()
  const recovered = await page.request.post('/api/v1/finished-dispositions', { headers: currentHeaders, data: {
    commandId: randomUUID(), positionId, expectedRevision: lossReceipt.revision, expectedInspectionVersion: 1,
    action: 'recover', referenceId: lossReceipt.commandId, sourceLocationId: f.b.id, confirmedSourceLocationCode: f.b.code,
    destinationLocationId: f.b.id, confirmedDestinationLocationCode: f.b.code, assessment: 'match',
    observedContents: contents, reason: 'Found and inspected this boxed set', confirmed: true } })
  expect(recovered.status(), await recovered.text()).toBe(200)
  await page.reload()
  await expect(draft.getByRole('button', { name: 'Create draft offer' })).toBeEnabled()
  await expect(draft.getByRole('button', { name: 'Withdraw draft backing' })).toHaveCount(0)
  await draft.getByText('Draft offer history', { exact: true }).click()
  await expect(draft.getByRole('listitem')).toHaveCount(4)
  await expect(draft.getByRole('listitem').first()).toContainText('Backing reduced on loss · Version 4')
  await expect(draft.getByRole('listitem').first()).toContainText(secondOffer)

  const summary = draft.getByText('Draft offer history', { exact: true })
  await summary.focus()
  const refreshed = page.waitForResponse(r => new URL(r.url()).pathname === '/api/v1/finished-drafts/' + positionId)
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
  expect((await refreshed).status()).toBe(200)
  await expect(draft.getByRole('button', { name: 'Create draft offer' })).toBeEnabled()
  await expect(summary).toBeFocused()
  await expect(draft.getByRole('listitem')).toHaveCount(4)
  const original = await page.request.get('/api/v1/inventory/positions?itemType=set&q=' + body.offerId, { headers: currentHeaders })
  expect(original.status(), await original.text()).toBe(200)
  const register = await original.json()
  expect(register.finished.rows).toEqual([expect.objectContaining({ positionId,
    draft: expect.objectContaining({ action: 'loss', offerId: secondOffer }) })])
})
