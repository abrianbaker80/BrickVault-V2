import { expect } from '@playwright/test'
import { duringBackgroundRead, signIn } from './bin-fixture'
import { test } from './trusted'

test('finish a mixed-origin resale set, replay a lost reply and trace its declared basis', async ({ page }) => {
  const feature = 'x-brickvault-project-opening-finished'
  const snapshot = (url: URL) => url.pathname === '/api/v1/build-projects'
  await page.route(snapshot, async route => {
    const response = await route.fetch()
    const headers = { ...response.headers() }
    delete headers[feature]
    await route.fulfill({ response, headers })
    await response.dispose()
  })
  await page.goto('/#projects')
  await signIn(page)
  await page.getByRole('button', { name: 'Open Training tower', exact: true }).click()
  const details = page.getByRole('region', { name: 'Project details', exact: true })
  await expect(details).toContainText('Recording a finished resale item with opening stock is unavailable.')
  const review = details.getByRole('button', { name: 'Review finished item' })
  await expect(review).toHaveCount(0)
  await page.unroute(snapshot)
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(review).toBeEnabled()

  await details.getByRole('button', { name: 'Review material costs' }).click()
  const sale = details.getByRole('region', { name: 'Sale by purchase' })
  // A disputed purchase hold takes precedence even in a plan using opening pieces.
  await page.route(url => url.pathname.endsWith('/material-costs') && url.searchParams.get('saleMinor') === '900',
    async route => {
      const response = await route.fetch()
      const json = await response.json()
      json.resale.reason = 'review-holds'
      await route.fulfill({ response, json })
      await response.dispose()
    }, { times: 1 })
  await sale.getByLabel('Expected sale amount (USD)').fill('9')
  await sale.getByRole('button', { name: 'Calculate shares' }).click()
  await expect(sale).toContainText('Review the protected pieces before using their costs.')
  await sale.getByLabel('Expected sale amount (USD)').fill('10')
  await sale.getByRole('button', { name: 'Calculate shares' }).click()
  await expect(sale).toContainText(/Unallocated sale · USD\s*10\.00/)
  await expect(sale.getByText(/Sale share ·/)).toHaveCount(0)
  await expect(sale).toContainText('Opening materials cannot be assigned to a purchase.')
  await review.click()
  const dialog = page.getByRole('dialog', { name: 'Record finished item' })
  await expect(dialog).toContainText('3 checked-out pieces')
  await expect(dialog.getByRole('region', { name: 'Opening material costs' })).toContainText(/USD\s*0\.002/)
  await expect(dialog.getByRole('list', { name: 'Material receipt costs' })).toContainText('Training receipt')
  await dialog.getByLabel('Confirm bin label for P-01').fill('P-01')
  await dialog.getByRole('spinbutton', { name: /Count used from P-01 · Opening listing 999/ }).fill('2')
  await dialog.getByRole('spinbutton', { name: /Count used from P-01 · Training receipt/ }).fill('1')
  await dialog.getByLabel('Find finished item').fill('TRAIN-100')
  await dialog.getByRole('button', { name: 'Select finished item TRAIN-100 · Training hall' }).click()
  await expect(dialog.getByRole('region', { name: 'Selected finished item' })).toContainText('Training hall')
  const destination = dialog.getByRole('combobox', { name: 'Finished item bin', exact: true })
  await expect(destination).toBeVisible()
  const bin = await destination.getByRole('option', { name: /^OUT-01 ·/ }).getAttribute('value')
  expect(bin).toBeTruthy()
  await destination.selectOption(bin!)
  await dialog.getByLabel('Original box').selectOption('yes')
  const confirm = dialog.getByRole('checkbox', { name: /I confirm one finished/ })
  await dialog.getByLabel('Confirm finished item bin label').fill('OUT-01')
  await expect(confirm).toBeDisabled()
  await dialog.getByLabel('Printed instructions').selectOption('no')
  await expect(confirm).toBeEnabled()
  await duringBackgroundRead(page, url => url.pathname.endsWith('/locations/registry'), async () => {
    await expect(confirm).toBeDisabled()
    await expect(destination).toHaveValue(bin!)
    await expect(dialog.getByLabel('Printed instructions')).toHaveValue('no')
    await expect(dialog.getByLabel('Confirm finished item bin label')).toHaveValue('OUT-01')
  })
  await expect(destination).toHaveValue(bin!)
  await confirm.check()

  const post = (url: URL) => url.pathname === '/api/v1/build-projects/use'
  let receipt: unknown
  await page.route(post, async route => {
    const response = await route.fetch()
    expect(response.status(), await response.text()).toBe(200)
    receipt = await response.json()
    await response.dispose()
    await route.abort('connectionreset')
  }, { times: 1 })
  const issuing = page.waitForRequest(request => post(new URL(request.url())))
  await dialog.getByRole('button', { name: 'Confirm finished item' }).click()
  const issued = await issuing
  expect(issued.headers()[feature]).toBe('1')
  const body = issued.postDataJSON()
  expect(body).toMatchObject({ inputs: [{ quantity: 1, confirmedLocationCode: 'P-01' }],
    openingInputs: [{ quantity: 2, confirmedLocationCode: 'P-01' }],
    output: { locationId: bin, confirmedLocationCode: 'OUT-01', setContents: { includesBox: true, includesInstructions: false } } })
  const pending = page.getByRole('region', { name: 'Pending confirmations' })
  await expect(pending).toContainText(body.commandId)
  await page.reload()
  await expect(pending).toContainText('one finished item from 3 project pieces')
  const replayed = page.waitForResponse(response => post(new URL(response.url())))
  await pending.getByRole('button', { name: 'Retry command' }).click()
  const replay = await replayed
  expect(replay.status()).toBe(200)
  expect(replay.request().postData()).toBe(issued.postData())
  expect(await replay.json()).toEqual(receipt)
  await page.getByRole('link', { name: 'Review recorded finished item', exact: true }).click()
  const record = page.getByRole('region', { name: 'Recorded finished item', exact: true })
  await expect(record).toContainText('One unlisted unit was recorded in OUT-01')
  await expect(record).toContainText('Box included · No instructions')
  await expect(record).toContainText('3 pieces used')
  await expect(record.getByRole('region', { name: 'Recorded opening materials' })).toContainText(/USD\s*0\.002/)
  await expect(record.getByRole('list', { name: 'Material receipt costs' })).toContainText('Training receipt')
  await expect(record.getByRole('link', { name: 'Inspect finished item' })).toHaveAttribute('href', '#inventory/finished/' + body.commandId)

  await details.getByRole('button', { name: 'Project movements', exact: true }).click()
  await details.getByRole('button', { name: 'View all materials used' }).click()
  await expect(record.getByRole('heading', { name: 'Recorded finished item', exact: true })).toBeFocused()

  await page.goto('/#financials')
  await page.getByRole('button', { name: 'Inventory', exact: true }).click()
  const values = page.getByRole('region', { name: 'Finished resale inventory' })
  const set = values.getByRole('row').filter({ hasText: 'TRAIN-100' })
  await expect(set).toContainText(/Known item cost · USD\s*1\.002/)
  await expect(set).toContainText(/Includes owner-declared opening basis · USD\s*0\.002/)
  await expect(set.getByRole('link', { name: 'Training tower' })).toHaveAttribute('href', '#projects/' + body.projectId)
  await page.getByRole('button', { name: 'Evidence', exact: true }).click()
  const basis = page.getByRole('row').filter({ has: page.getByRole('link', { name: 'View resale build' }) })
  await expect(basis).toContainText('Owner-declared opening basis')
  await expect(basis.getByRole('link', { name: 'View finished item' })).toHaveAttribute('href', '#inventory/finished/' + body.commandId)
  await expect(basis.getByRole('link', { name: 'Inspect original opening position' })).toHaveAttribute(
    'href', '#inventory/opening-count/' + body.openingInputs[0].positionId)

  await basis.getByRole('link', { name: 'View finished item' }).click()
  const draft = page.getByRole('region', { name: 'Finished item draft' })
  await draft.getByRole('button', { name: 'Create draft offer' }).click()
  await draft.getByLabel('Confirm draft bin label').fill('OUT-01')
  await draft.getByLabel('Unit price (USD)').fill('25.00')
  await draft.getByLabel('Draft reason').fill('Estimate the boxed training set')
  await draft.getByLabel('I confirm the item').check()
  await draft.getByRole('button', { name: 'Confirm draft offer' }).click()
  const panel = draft.getByRole('region', { name: 'Draft price estimate' })
  const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/v1/finished-drafts/' + body.commandId + '/estimate')
  await panel.getByRole('button', { name: 'Estimate purchase shares' }).click()
  expect(await (await response).json()).toMatchObject({
    projectId: body.projectId, positionId: body.commandId, openingMaterials: true,
    allocation: { saleMinor: 2500, currency: 'USD', unallocatedMinor: 2500, reason: 'unverified-source', purchases: [] }
  })
  await expect(panel).toContainText(/Unallocated draft price · USD\s*25\.00/)
  await expect(panel).toContainText('Opening materials cannot be assigned to a purchase.')
  await expect(panel.getByRole('listitem')).toHaveCount(0)
  await draft.getByRole('button', { name: 'Withdraw draft backing' }).click()
  await draft.getByLabel('Confirm draft bin label').fill('OUT-01')
  await draft.getByLabel('Draft reason').fill('Training estimate complete')
  await draft.getByLabel('I confirm the item').check()
  await draft.getByRole('button', { name: 'Confirm withdrawal' }).click()
  await expect(draft.getByRole('button', { name: 'Create draft offer' })).toBeEnabled()
  await expect(panel).toHaveCount(0)
})
