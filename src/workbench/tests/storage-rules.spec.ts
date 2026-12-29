import { expect as configured, type Page } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { audit, fixture, open, purchases, stock } from './bin-fixture'
import { test } from './trusted'

const expect = configured.configure({ timeout: 12000 })
const navigate = (page: Page, title: string) =>
  page.getByRole('navigation', { name: 'Workspace' }).getByRole('link', { name: title, exact: true }).click()

test('measured settings persist, and Add Part, putaway and transfers show current destination fit', async ({ page }) => {
  test.setTimeout(120000)
  const f = await fixture(page)
  const rulesPath = '/api/v1/storage-rules'
  const readRules = async () => {
    const response = await page.request.get(rulesPath, { headers: f.headers })
    expect(response.status(), await response.text()).toBe(200)
    return await response.json()
  }
  const starting = (await readRules()).policy
  try {
    await navigate(page, 'Settings')
    const policy = page.getByRole('region', { name: 'Placement recommendations' })
    const maximum = policy.getByLabel('Maximum suggestions')
    const maxFill = policy.getByLabel('Maximum measured fill (%)')
    await expect(maximum).toBeEnabled()
    await maximum.fill('10')
    await maxFill.fill(starting.maxFillPercent === 92 ? '90' : '92')
    await policy.getByLabel('Packing method').selectOption('loose')
    await policy.getByRole('checkbox', { name: /Prefer bins with/ }).check()
    const savePolicy = policy.getByRole('button', { name: 'Save placement policy' })
    let original: string | null = null
    await page.route('**/api/v1/storage-rules/policy', async route => {
      original = route.request().postData()
      const response = await route.fetch()
      expect(response.status(), await response.text()).toBe(200)
      await response.dispose()
      await route.abort('connectionreset')
    }, { times: 1 })
    const readPath = (url: URL) => url.pathname === rulesPath
    await page.route(readPath, route => original ? route.abort('connectionreset') : route.continue())
    await savePolicy.click()
    const retry = policy.getByRole('button', { name: 'Retry same change' })
    await expect(retry).toBeEnabled()
    await page.reload()
    await expect(retry).toBeEnabled()
    await page.unroute(readPath)
    const replay = page.waitForRequest(request => request.url().endsWith(rulesPath + '/policy') && request.method() === 'POST')
    await retry.click()
    expect((await replay).postData()).toBe(original)
    await expect(policy).toContainText('Storage settings saved.')
    await expect(maximum).toHaveValue('10')
    await expect(savePolicy).toBeDisabled()

    await page.setViewportSize({ width: 390, height: 844 })
    await expect(policy.getByRole('heading')).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    await audit(page)
    await page.setViewportSize({ width: 1440, height: 900 })

    await navigate(page, 'Catalog')
    await open(page, { name: f.item })
    await page.getByText('Item measurements', { exact: true }).click()
    const item = page.getByRole('form', { name: 'Catalog item measurements' })
    await item.getByLabel('Item length (mm)').fill('20.01')
    await item.getByRole('button', { name: 'Save item measurements' }).click()
    await expect(item).toContainText('Enter all three dimensions')
    await item.getByLabel('Item width (mm)').fill('20')
    await item.getByLabel('Item height (mm)').fill('20')
    await expect(item.getByLabel('Loose packing efficiency (%)')).toHaveValue('65')
    await expect(item.getByLabel('Keep upright')).toBeChecked()
    await item.getByLabel('Keep upright').uncheck()
    await item.getByRole('button', { name: 'Save item measurements' }).click()
    await expect(item).toContainText('Storage settings saved.')

    await navigate(page, 'Locations')
    await open(page, f.b)
    await page.getByText('Storage settings', { exact: true }).click()
    const bin = page.getByRole('form', { name: 'Bin storage settings' })
    await bin.getByRole('textbox', { name: 'Cabinet', exact: true }).fill('Training')
    await bin.getByLabel('Drawer').fill('2')
    const saveBin = bin.getByRole('button', { name: 'Save bin settings' })
    await saveBin.click()
    await expect(bin).toContainText('Enter a cabinet before assigning both drawer and slot.')
    await bin.getByLabel('Slot').fill('3')
    await bin.getByLabel('Usable length (mm)').fill('30')
    await bin.getByLabel('Usable width (mm)').fill('40')
    await bin.getByLabel('Usable height (mm)').fill('40')
    await bin.getByLabel('Allowed item type').selectOption('part')
    await bin.getByLabel('Mix items').selectOption('false')
    await bin.getByLabel('Reserve separate space for each piece').check()
    await saveBin.click()
    await expect(bin).toContainText('Storage settings saved.')
    const saved = await readRules()
    expect(saved.items.find((row: { catalogId: string }) => row.catalogId === f.catalogId)).toMatchObject({
      catalogRevision: 1, lengthMm: 20.01, widthMm: 20, heightMm: 20, loosePercent: 65, stackedPercent: 65, keepUpright: false
    })
    expect(saved.bins.find((row: { locationId: string }) => row.locationId === f.b.id)).toMatchObject({
      locationRevision: 1, cabinet: 'Training', drawer: 2, slot: 3, storageType: 'part', mixParts: false, separateSpace: true,
      lengthMm: 30, widthMm: 40, heightMm: 40
    })

    const types = bin.getByLabel('Allowed item type')
    await types.selectOption({ label: 'Parts and minifigures' })
    await expect(saveBin).toBeEnabled()
    await saveBin.click()
    await expect(saveBin).toBeDisabled()
    await expect(bin).toContainText('Storage settings saved.')
    const mixed = (await readRules()).bins.find((row: { locationId: string }) => row.locationId === f.b.id)
    expect(mixed).toMatchObject({ storageType: 'part+minifigure', mixParts: false, separateSpace: true })
    const reference = 'FIT-' + f.b.code
    const batch = await f.write('receiving/purchases', 0, {
      reference, source: 'Fictional supplier', currency: 'USD', orderedQuantity: 4, pendingChargeMinor: null
    })
    // Both fixture operations precede the operator session under test.
    await f.write('receiving/deliveries', 1, { purchaseId: batch, reference: 'Fit test delivery', quantity: 2, catalogId: f.catalogId, itemCostMinor: null })
    await page.reload()
    await navigate(page, 'Add Part')
    await page.getByRole('combobox', { name: 'Purchase or batch' }).selectOption(batch)
    const identity = page.getByRole('region', { name: 'Item identity' })
    await page.getByRole('region', { name: 'Intake session' }).getByLabel('Condition').selectOption('new')
    const search = identity.getByRole('textbox', { name: 'Search catalog' })
    await search.fill(f.item)
    await identity.getByRole('button', { name: new RegExp(f.item) }).click()
    const quantity = page.getByRole('spinbutton', { name: 'Quantity', exact: true })
    await quantity.fill('1')
    const destination = page.getByRole('region', { name: 'Destination bin' })
    const ranks = destination.getByRole('group', { name: 'Ranked bins' })
    const rankedBin = ranks.getByRole('button', { name: new RegExp('^' + f.b.code) })
    const alternative = ranks.getByRole('button', { name: new RegExp('^' + f.a.code) })
    const fillLabel = /Current fill \d+[.,]\d%\. Projected fill \d+[.,]\d%/
    await expect(rankedBin).toContainText(/Current fill \d+[.,]\d%/)
    await expect(rankedBin).toContainText(/Projected fill \d+[.,]\d%/)
    await expect(rankedBin).toContainText(/Score -?\d+/)
    await expect(alternative).toContainText('Current fill unmeasured')
    await expect(alternative.getByRole('img')).toHaveCount(0)
    await expect(rankedBin).toContainText('Projected fill')
    await page.setViewportSize({ width: 390, height: 844 })
    await expect(rankedBin).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    await page.setViewportSize({ width: 1440, height: 900 })
    const refresh = destination.getByRole('button', { name: 'Refresh suggestions' })
    const rankedResponse = page.waitForResponse(response =>
      new URL(response.url()).pathname === '/api/v1/receiving/intake/add-part/bins')
    await refresh.click()
    expect(new URL((await rankedResponse).url()).searchParams.get('includeFit')).toBe('true')
    await expect(quantity).toHaveValue('1')
    await rankedBin.click()
    const save = page.getByRole('group', { name: 'Add Part actions' }).getByRole('button', { name: /^Save / })
    await expect(save).toBeEnabled()
    await expect(destination).toContainText('Placement allowed')
    const chosen = ranks.getByRole('button', { name: f.b.code + ' · Selected bin', exact: true })
    await expect(chosen).toBeFocused()
    await expect(chosen).toHaveAttribute('aria-expanded', 'true')
    await expect(ranks.getByRole('img', { name: fillLabel })).toBeVisible()
    const showAlternatives = ranks.getByRole('button', { name: /Show alternatives/ })
    await expect(showAlternatives).toHaveAttribute('aria-expanded', 'false')
    await expect(alternative).toHaveCount(0)
    await chosen.click()
    await expect(chosen).toHaveAttribute('aria-expanded', 'false')
    await expect(ranks.getByRole('img', { name: fillLabel })).toHaveCount(0)
    await showAlternatives.click()
    await expect(alternative).toBeVisible()
    await alternative.click()
    await expect(ranks.getByRole('button', { name: f.a.code + ' · Selected bin', exact: true })).toBeFocused()
    await expect(save).toHaveText('Save 1 to ' + f.a.code)
    await showAlternatives.click()
    await rankedBin.click()
    await expect(save).toHaveText('Save 1 to ' + f.b.code)
    // An early keyboard save is valid only for the exact draft behind its
    // pending placement check. Neither cancellation can write on a late reply.
    const saves: string[] = []
    page.on('request', request => {
      if (request.method() === 'POST' && request.url().endsWith('/receiving/intake/add-part')) saves.push(request.url())
    })
    for (const cancel of ['escape', 'edit']) {
      await quantity.fill('2')
      await expect(destination).toContainText('Choose a different destination')
      let release!: () => void
      const delayed = new Promise<void>(resolve => { release = resolve })
      let arrived!: () => void
      const pending = new Promise<void>(resolve => { arrived = resolve })
      await page.route('**/api/v1/storage-rules/check?*', async route => {
        arrived()
        await delayed
        await route.continue()
      }, { times: 1 })
      await quantity.fill('1')
      await pending
      try {
        await page.keyboard.press('Control+Enter')
        await expect(page.getByText(/Checking bin before saving/)).toBeVisible()
        if (cancel === 'escape') await page.keyboard.press('Escape')
        else await page.getByRole('textbox', { name: /Cost per piece/ }).fill('0.004')
        await expect(page.getByText(/Checking bin before saving/)).toHaveCount(0)
      } finally {
        release()
      }
      await expect(save).toBeEnabled()
      expect(saves).toEqual([])
    }


    await quantity.fill('2')
    await expect(rankedBin).toHaveCount(0)
    await expect(alternative).toBeVisible()
    await expect(destination).toContainText('Choose a different destination')
    await expect(save).toBeDisabled()
    // First move to an allowed alternative. Selecting the blocked bin by
    // path must check its own ID and cannot inherit the successful check.
    await alternative.click()
    await expect(save).toHaveText('Save 2 to ' + f.a.code)
    await expect(save).toBeEnabled()
    const browse = destination.getByText('Choose by cabinet or drawer', { exact: true })
    await browse.click()
    const explorer = destination.getByRole('region', { name: 'Storage capacity browser' })
    await explorer.getByLabel('Storage type').selectOption('part')
    await explorer.getByRole('button', { name: 'Training', exact: true }).click()
    await explorer.getByRole('button', { name: 'Drawer 2', exact: true }).click()
    const pathBin = explorer.getByRole('button', { name: new RegExp('^' + f.b.code) })
    await expect(pathBin).toBeVisible()
    await explorer.getByLabel('Storage type').selectOption('set')
    await expect(pathBin).toHaveCount(0)
    await explorer.getByLabel('Storage type').selectOption('minifigure')
    await expect(pathBin).toBeVisible()
    await explorer.getByLabel('Storage type').selectOption('part+minifigure')
    await expect(pathBin).toBeVisible()
    const checkedDestination = page.waitForRequest(request => {
      const url = new URL(request.url())
      return url.pathname === '/api/v1/storage-rules/check' &&
        url.searchParams.get('locationId') === f.b.id && url.searchParams.get('quantity') === '2'
    })
    await pathBin.click()
    await checkedDestination
    await expect(browse).toBeFocused()
    await expect(explorer).toBeHidden()
    await expect(destination).toContainText('Choose a different destination')
    await expect(save).toBeDisabled()
    const binSearch = destination.getByLabel('Search active bins')
    await binSearch.fill(f.b.code)
    await destination.getByRole('list', { name: 'Active bins' }).getByRole('button', { name: new RegExp('^' + f.b.code) }).click()
    await expect(destination).toContainText('Choose a different destination')
    const scan = destination.getByLabel('Scan or type bin code')
    await scan.fill(f.b.code)
    await scan.press('Enter')
    await expect(destination).toContainText('Choose a different destination')
    await expect(save).toBeDisabled()

    // Use a fresh server result before accepting a placement. A failed check must keep the attempted quantity.
    await page.route('**/api/v1/storage-rules/check?*', route => route.abort('connectionreset'), { times: 1 })
    await quantity.fill('1')
    await expect(destination).toContainText('Could not check storage fit.')
    await expect(save).toBeDisabled()
    await destination.getByRole('button', { name: 'Retry placement check' }).click()
    await expect(save).toBeEnabled()
    await expect(quantity).toHaveValue('1')

    await page.goto('/#receiving/' + batch)
    const task = page.getByRole('region', { name: 'Purchase workflow' })
    await task.getByRole('button', { name: 'Put away', exact: true }).click()
    await expect(task.getByRole('combobox', { name: 'Destination bin' })).toBeEnabled()
    await task.getByRole('combobox', { name: 'Destination bin' }).selectOption(f.b.id)
    await task.getByLabel('Confirm bin code').fill(f.b.code)
    await task.getByLabel('Count placed').fill('2')
    const putaway = task.getByRole('button', { name: 'Confirm putaway' })
    await expect(task).toContainText('Choose a different destination')
    await expect(putaway).toBeDisabled()
    const countPlaced = task.getByLabel('Count placed')
    const confirmLabel = task.getByLabel('Confirm bin code')
    const destinationSelect = task.getByRole('combobox', { name: 'Destination bin' })
    await countPlaced.fill('1')
    const putawayRanks = task.getByRole('group', { name: 'Ranked bins' })
    await putawayRanks.getByRole('button', { name: new RegExp('^' + f.a.code) }).click()
    await expect(destinationSelect).toHaveValue(f.a.id)
    await expect(confirmLabel).toHaveValue('')
    await expect(countPlaced).toHaveValue('1')
    await expect(putaway).toBeDisabled()
    await putawayRanks.getByRole('button', { name: /Show alternatives/ }).click()
    await putawayRanks.getByRole('button', { name: new RegExp('^' + f.b.code) }).click()
    await expect(destinationSelect).toHaveValue(f.b.id)
    await expect(confirmLabel).toHaveValue('')
    await expect(putaway).toBeDisabled()
    await confirmLabel.fill(f.b.code)
    await expect(putaway).toBeEnabled()

    // A competing operator uses the last measured space after the check, before the transaction.
    await page.route('**/api/v1/receiving/putaway', async route => {
      const other = await f.write('receiving/purchases', 0, {
        reference: reference + '-OTHER', source: 'Fictional supplier', currency: 'USD', orderedQuantity: 1, pendingChargeMinor: null
      })
      const received = await f.write('receiving/deliveries', 1, {
        purchaseId: other, reference: 'Last space', quantity: 1, catalogId: f.catalogId, itemCostMinor: null
      })
      await f.write('receiving/putaway', 2, { purchaseId: other, deliveryId: received, catalogId: f.catalogId,
        locationId: f.b.id, confirmedLocationCode: f.b.code, quantity: 1 })
      expect(route.request().headers()['x-bv-storage-rules']).toBe('1')
      const response = await route.fetch()
      expect(response.status()).toBe(409)
      expect((await response.json()).code).toBe('storage_fit_conflict')
      await route.fulfill({ response })
      await response.dispose()
    }, { times: 1 })
    const rejected = page.waitForResponse(response => response.url().endsWith('/receiving/putaway'))
    await putaway.click()
    expect((await rejected).status()).toBe(409)
    await expect(task).toContainText('Choose a different destination')
    await expect(page.getByRole('region', { name: 'Pending confirmations' })).toHaveCount(0)
    expect((await purchases(page, [batch]))[0].deliveries[0].placements).toHaveLength(0)

    await navigate(page, 'Locations')
    await open(page, f.a)
    await stock(page).getByRole('button', { name: /Transfer stock/ }).first().click()
    const transfer = page.getByRole('dialog', { name: 'Transfer stock' })
    await transfer.getByRole('combobox', { name: 'Destination bin' }).selectOption(f.b.id)
    await transfer.getByLabel('Confirm source bin code').fill(f.a.code)
    await transfer.getByLabel('Confirm destination bin code').fill(f.b.code)
    await transfer.getByLabel('Count moved').fill('1')
    await transfer.getByLabel('Reason', { exact: true }).fill('Fictional transfer')
    await expect(transfer).toContainText('Choose a different destination')
    await expect(transfer.getByRole('button', { name: 'Confirm transfer' })).toBeDisabled()
  } finally {
    const latest = (await readRules()).policy
    if (latest.version !== starting.version) {
      const { commandId, version, ...fields } = starting
      const restored = await page.request.post(rulesPath + '/policy', { headers: f.headers,
        data: { ...fields, commandId: randomUUID(), expectedVersion: latest.version } })
      expect(restored.status(), await restored.text()).toBe(200)
    }
  }
})

test('a bin for parts and figures accepts a figure but rejects a scanned or typed set', async ({ page }) => {
  test.setTimeout(90000)
  const f = await fixture(page)
  const bin = f.empty
  const rule = {
    commandId: randomUUID(), expectedVersion: 0, locationId: bin.id, locationRevision: 1,
    cabinet: null, drawer: null, slot: null, sortOrder: 0, storageType: 'part+minifigure',
    condition: 'any', mixParts: true, mixColors: true, mixConditions: true, separateSpace: false,
    skuLimit: null, lengthMm: 40, widthMm: 40, heightMm: 40,
  }
  const settings = async () => {
    const response = await page.request.post('/api/v1/storage-rules/bins', { headers: f.headers, data: rule })
    expect(response.status(), await response.text()).toBe(200)
    return response.json()
  }
  const first = await settings()
  expect(await settings()).toEqual(first)
  const catalog = async (kind: string) => {
    const itemNumber = kind.toUpperCase() + '-' + bin.code
    const id = await f.write('catalog', 0, {
      itemNumber, itemType: kind, name: 'Training ' + kind, variant: null, colorState: 'not-applicable',
      colorId: null, condition: 'new', completeness: 'complete', source: 'Fictional bin trial',
      license: 'operator-owned', mapping: 'confirmed',
    })
    return { id, itemNumber }
  }
  const figure = await catalog('minifigure')
  const set = await catalog('set')
  const dimensions = await page.request.post('/api/v1/storage-rules/items', { headers: f.headers, data: {
    commandId: randomUUID(), expectedVersion: 0, catalogId: figure.id, catalogRevision: 1,
    lengthMm: 20, widthMm: 20, heightMm: 20, loosePercent: 65, stackedPercent: 65, keepUpright: false,
  } })
  expect(dimensions.status(), await dimensions.text()).toBe(200)
  const batch = await f.write('receiving/purchases', 0, {
    reference: 'Type trial ' + bin.code, source: 'Fictional supplier', currency: 'USD', orderedQuantity: 3, pendingChargeMinor: null,
  })
  await f.write('receiving/deliveries', 1, {
    purchaseId: batch, reference: 'Figure trial', quantity: 1, catalogId: figure.id, itemCostMinor: null,
  })
  await page.goto('/#add-part')
  await page.reload()
  await page.getByRole('combobox', { name: 'Purchase or batch' }).selectOption(batch)
  await page.getByRole('region', { name: 'Intake session' }).getByLabel('Condition').selectOption('new')
  const identity = page.getByRole('region', { name: 'Item identity' })
  const destination = page.getByRole('region', { name: 'Destination bin' })
  async function select(kind: string, number: string) {
    await identity.getByLabel('Item type').selectOption(kind)
    await identity.getByLabel('Search catalog').fill(number)
    await identity.getByRole('list', { name: 'Catalog matches' }).getByRole('button', { name: new RegExp('^' + number) }).click()
    await page.getByRole('spinbutton', { name: 'Quantity', exact: true }).fill('1')
  }
  const button = { name: new RegExp('^' + bin.code) }
  const ranked = destination.getByRole('group', { name: 'Ranked bins' }).getByRole('button', button)
  await select('minifigure', figure.itemNumber)
  await expect(ranked).toBeVisible()
  await select('set', set.itemNumber)
  const scan = destination.getByLabel('Scan or type bin code')
  await scan.fill(bin.code)
  await scan.press('Enter')
  await expect(destination).toContainText('The storage type excludes this item.')
  await expect(ranked).toHaveCount(0)
  const save = page.getByRole('group', { name: 'Add Part actions' }).getByRole('button', { name: /^Save / })
  await expect(save).toBeDisabled()
  await destination.getByLabel('Search active bins').fill(bin.code)
  await destination.getByRole('list', { name: 'Active bins' }).getByRole('button', button).click()
  await expect(scan).toHaveValue('')
  await expect(destination).toContainText('The storage type excludes this item.')
  await expect(save).toBeDisabled()
  await page.goto('/#receiving/' + batch)
  const task = page.getByRole('region', { name: 'Purchase workflow' })
  await task.getByRole('button', { name: 'Put away', exact: true }).click()
  await task.getByLabel('Count placed').fill('1')
  await task.getByRole('group', { name: 'Ranked bins' }).getByRole('button', button).click()
  await task.getByLabel('Confirm bin code').fill(bin.code)
  const post = page.waitForResponse(r => r.url().endsWith('/receiving/putaway') && r.request().method() === 'POST')
  await task.getByRole('button', { name: 'Confirm putaway' }).click()
  expect((await post).status()).toBe(200)
  const saved = (await purchases(page, [batch]))[0]
  expect(saved.deliveries).toMatchObject([{ catalogId: figure.id, placements: [{ locationId: bin.id, quantity: 1 }] }])
})
