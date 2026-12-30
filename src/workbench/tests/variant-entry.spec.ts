import { expect, type Page } from '@playwright/test'
import type { Catalog, Workspace } from '../src/api'
import type { AddPartReceipt } from '../src/addPart'
import { randomUUID } from 'node:crypto'
import { audit, fixture, purchases } from './bin-fixture'
import { test } from './trusted'

const catalogPath = '/api/v1/catalog'
const addPartPath = '/api/v1/receiving/intake/add-part'
const variantDialog = (page: Page) => page.getByRole('dialog', { name: 'Part color and condition', exact: true })

async function catalog(page: Page) {
  const response = await page.request.get('/api/v1/workspace')
  expect(response.status()).toBe(200)
  const snapshot: Workspace = await response.json()
  expect(snapshot.complete).toBe(true)
  return snapshot.catalog
}

function identityFields(row: Catalog) {
  const { itemType, itemNumber, name, variant, colorState, colorId, condition, completeness, source, license, mapping } = row
  return { itemType, itemNumber, name, variant, colorState, colorId, condition, completeness, source, license, mapping }
}

async function setup(page: Page) {
  const f = await fixture(page)
  const original = (await catalog(page)).find(row => row.id === f.catalogId)!
  expect(original).toMatchObject({ name: f.item, itemType: 'part', variant: 'a', colorId: 7, condition: 'new', integrationEligible: true })
  const purchaseId = await f.write('receiving/purchases', 0, {
    reference: 'VARIANT-' + f.a.code, source: 'Fictional variant entry supplier', orderedQuantity: 10,
    currency: 'USD', pendingChargeMinor: null
  })
  return { ...f, original, purchaseId }
}

async function countedDraft(page: Page, f: Awaited<ReturnType<typeof setup>>) {
  await page.goto('/#add-part')
  const session = page.getByRole('region', { name: 'Intake session' })
  const batch = session.getByRole('combobox', { name: 'Purchase or batch' })
  const condition = session.getByRole('combobox', { name: 'Condition', exact: true })
  await batch.selectOption(f.purchaseId)
  await condition.selectOption('new')
  const identity = page.getByRole('region', { name: 'Item identity' })
  const matches = identity.getByRole('list', { name: 'Catalog matches' })
  const search = identity.getByRole('textbox', { name: 'Search catalog' })
  await search.fill(f.original.itemNumber)
  await matches.getByRole('button', { name: /Slate plate.*Color ID 7\b/ }).click()
  const quantity = page.getByRole('spinbutton', { name: 'Quantity', exact: true })
  const destination = page.getByRole('region', { name: 'Destination bin' })
  const scan = destination.getByRole('textbox', { name: 'Scan or type bin code' })
  const save = page.getByRole('group', { name: 'Add Part actions' }).getByRole('button', { name: /^Save\b/ })
  await quantity.fill('3')
  await scan.fill(f.a.code)
  await scan.press('Enter')
  await expect(save).toHaveText('Save 3 to ' + f.a.code)
  await expect(save).toBeEnabled()
  const addVariant = identity.getByRole('button', { name: 'Add another color or condition', exact: true })
  return { addVariant, batch, condition, identity, matches, search, quantity, scan, save }
}

function observeWrites(page: Page) {
  const posts: string[] = []
  page.on('request', request => {
    const path = new URL(request.url()).pathname
    if (request.method() === 'POST' && path.startsWith('/api/v1/')) posts.push(path)
  })
  return posts
}

test('cancel restores the counted draft and registering a new color waits for a separate stock save', async ({ page }) => {
  const f = await setup(page)
  const before = await purchases(page, [f.purchaseId])
  const posts = observeWrites(page)
  const draft = await countedDraft(page, f)
  const dialog = variantDialog(page)
  const color = dialog.getByRole('spinbutton', { name: 'Color ID', exact: true })
  const condition = dialog.getByRole('combobox', { name: 'Condition', exact: true })
  await draft.addVariant.focus()
  await page.keyboard.press('Enter')
  await expect(dialog).toBeVisible()
  await expect(color).toHaveValue('7')
  await expect(condition).toHaveValue('new')
  await color.fill('12')
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await expect(draft.addVariant).toBeFocused()
  await expect(draft.batch).toHaveValue(f.purchaseId)
  await expect(draft.condition).toHaveValue('new')
  await expect(draft.search).toHaveValue(f.original.itemNumber)
  await expect(draft.quantity).toHaveValue('3')
  await expect(draft.scan).toHaveValue(f.a.code)
  await expect(draft.save).toBeEnabled()
  expect(posts).toEqual([])

  await draft.addVariant.click()
  await expect(color).toHaveValue('7')
  await color.fill('12')
  await dialog.getByRole('combobox', { name: 'Source license', exact: true }).selectOption('permitted')
  await dialog.getByRole('combobox', { name: 'Catalog mapping', exact: true }).selectOption('confirmed')
  const catalogSave = page.waitForResponse(response => response.request().method() === 'POST' &&
    new URL(response.url()).pathname === catalogPath)
  await dialog.getByRole('button', { name: 'Save and select variant', exact: true }).click()
  const saved = await catalogSave
  expect(saved.status()).toBe(200)
  const { entityId } = await saved.json()
  const expected = { ...identityFields(f.original), colorId: 12, license: 'permitted' }
  expect(saved.request().postDataJSON()).toMatchObject({ ...expected, expectedRevision: 0 })
  const related = (await catalog(page)).filter(row => row.itemNumber === f.original.itemNumber)
  expect(related).toHaveLength(2)
  expect(related.find(row => row.id === f.catalogId)).toEqual(f.original)
  expect(related.find(row => row.id === entityId)).toMatchObject({ ...expected, revision: 1, integrationEligible: true })
  expect(entityId).not.toBe(f.catalogId)
  await expect(dialog).toHaveCount(0)
  await expect(draft.batch).toHaveValue(f.purchaseId)
  await expect(draft.quantity).toHaveValue('')
  await expect(draft.scan).toHaveValue('')
  await expect(draft.scan).toHaveAttribute('placeholder', 'Scan bin')
  await expect(draft.save).toBeDisabled()
  expect(posts).toEqual([catalogPath])
  expect(await purchases(page, [f.purchaseId])).toEqual(before)

  await draft.quantity.fill('2')
  await expect(draft.save).toBeDisabled()
  await draft.scan.fill(f.b.code)
  await draft.scan.press('Enter')
  await expect(draft.save).toHaveText('Save 2 to ' + f.b.code)
  await expect(draft.save).toBeEnabled()
  expect(posts).toEqual([catalogPath])
  const stockSave = page.waitForResponse(response => response.request().method() === 'POST' &&
    new URL(response.url()).pathname === addPartPath)
  await draft.save.click()
  const placed = await stockSave
  expect(placed.status()).toBe(200)
  expect(placed.request().postDataJSON()).toMatchObject({ purchaseId: f.purchaseId, catalogId: entityId,
    catalogRevision: 1, quantity: 2, locationId: f.b.id, confirmedLocationCode: f.b.code })
  const receipt: AddPartReceipt = await placed.json()
  expect(receipt.purchaseId).toBe(f.purchaseId)
  const [after] = await purchases(page, [f.purchaseId])
  expect(after.deliveries).toMatchObject([{ id: receipt.deliveryId, catalogId: entityId, quantity: 2, intakeQuantity: 0,
    placements: [{ id: receipt.placementId, locationId: f.b.id, quantity: 2 }] }])
  expect(posts).toEqual([catalogPath, addPartPath])
})

test('changing condition selects the exact existing sibling without registering or receiving anything', async ({ page }) => {
  const f = await setup(page)
  const fields = { ...identityFields(f.original), condition: 'used' }
  const sibling = 'Exact used sibling'
  const otherVariant = 'Used lookalike with another variant'
  const otherSource = 'Used lookalike from another source'
  await f.write('catalog', 0, { ...fields, name: otherVariant, variant: 'b' })
  await f.write('catalog', 0, { ...fields, name: otherSource, source: 'Fictional alternative source' })
  await f.write('catalog', 0, { ...fields, name: sibling })
  const before = await purchases(page, [f.purchaseId])
  const posts = observeWrites(page)
  const draft = await countedDraft(page, f)
  await draft.addVariant.click()
  const dialog = variantDialog(page)
  await expect(dialog.getByRole('spinbutton', { name: 'Color ID', exact: true })).toHaveValue('7')
  await dialog.getByRole('combobox', { name: 'Condition', exact: true }).selectOption('used')
  await dialog.getByRole('button', { name: 'Use existing variant', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect(draft.condition).toHaveValue('used')
  await expect(draft.matches.getByRole('button', { name: new RegExp(sibling) })).toHaveAttribute('aria-pressed', 'true')
  for (const lookalike of [otherVariant, otherSource]) {
    await expect(draft.matches.getByRole('button', { name: new RegExp(lookalike) })).toHaveAttribute('aria-pressed', 'false')
  }
  await expect(draft.batch).toHaveValue(f.purchaseId)
  await expect(draft.quantity).toHaveValue('')
  await expect(draft.scan).toHaveValue('')
  await expect(draft.scan).toHaveAttribute('placeholder', 'Scan bin')
  await expect(draft.save).toBeDisabled()
  expect(posts).toEqual([])
  expect(await purchases(page, [f.purchaseId])).toEqual(before)
})

test('a blocked color zero cannot be selected or recreated and another color requires fresh rights', async ({ page }) => {
  const f = await setup(page)
  const blockedId = await f.write('catalog', 0, {
    ...identityFields(f.original), name: 'Fictional color zero', colorId: 0, mapping: 'ambiguous'
  })
  const before = await purchases(page, [f.purchaseId])
  const posts = observeWrites(page)
  const draft = await countedDraft(page, f)
  await draft.addVariant.click()
  const dialog = variantDialog(page)
  const color = dialog.getByRole('spinbutton', { name: 'Color ID', exact: true })
  await color.fill('0')
  await expect(dialog.getByText(/blocked/i)).toBeVisible()
  for (const name of ['Use existing variant', 'Save and select variant']) {
    const action = dialog.getByRole('button', { name, exact: true })
    if (await action.count()) await expect(action).toBeDisabled()
  }
  await color.press('Enter')
  await expect(dialog).toBeVisible()
  expect(posts).toEqual([])

  const license = dialog.getByRole('combobox', { name: 'Source license', exact: true })
  const mapping = dialog.getByRole('combobox', { name: 'Catalog mapping', exact: true })
  const save = dialog.getByRole('button', { name: 'Save and select variant', exact: true })
  await color.fill('12')
  await license.selectOption('permitted')
  await mapping.selectOption('confirmed')
  await expect(save).toBeEnabled()
  await color.fill('13')
  await expect(license).not.toHaveValue(/^(operator-owned|permitted)$/)
  await expect(mapping).not.toHaveValue('confirmed')
  await expect(save).toBeDisabled()
  await dialog.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(draft.quantity).toHaveValue('3')
  await expect(draft.scan).toHaveValue(f.a.code)
  await expect(draft.save).toBeEnabled()
  const related = (await catalog(page)).filter(row => row.itemNumber === f.original.itemNumber)
  expect(related).toHaveLength(2)
  expect(related.find(row => row.id === blockedId)).toMatchObject({ colorId: 0, mapping: 'ambiguous', integrationEligible: false })
  expect(posts).toEqual([])
  expect(await purchases(page, [f.purchaseId])).toEqual(before)
})

test('recovering a committed variant with a lost reply leaves the original intake draft until an explicit switch', async ({ page }) => {
  const f = await setup(page)
  const before = await purchases(page, [f.purchaseId])
  const posts = observeWrites(page)
  const draft = await countedDraft(page, f)
  await draft.addVariant.click()
  const dialog = variantDialog(page)
  const color = dialog.getByRole('spinbutton', { name: 'Color ID', exact: true })
  await color.fill('12')
  await dialog.getByRole('combobox', { name: 'Source license', exact: true }).selectOption('operator-owned')
  await dialog.getByRole('combobox', { name: 'Catalog mapping', exact: true }).selectOption('confirmed')

  let originalBody = ''
  let receipt: { entityId: string; correlationId: string; commandId: string } | undefined
  await page.route('**' + catalogPath, async route => {
    originalBody = route.request().postData()!
    const result = await route.fetch()
    try {
      expect(result.status()).toBe(200)
      receipt = await result.json()
    } finally { await result.dispose() }
    await route.abort('connectionreset')
  }, { times: 1 })
  await dialog.getByRole('button', { name: 'Save and select variant', exact: true }).click()
  await expect(dialog).toContainText('Pending confirmations')
  expect(receipt).toBeDefined()
  expect(JSON.parse(originalBody)).toMatchObject({ commandId: receipt!.commandId, colorId: 12, expectedRevision: 0 })
  await dialog.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect(draft.quantity).toHaveValue('3')
  await expect(draft.scan).toHaveValue(f.a.code)
  await expect(draft.save).toBeDisabled()

  const pending = page.getByRole('region', { name: 'Pending confirmations' })
  await expect(pending).toContainText(receipt!.commandId)
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  const replay = page.waitForResponse(response => response.request().method() === 'POST' &&
    new URL(response.url()).pathname === catalogPath)
  await pending.getByRole('button', { name: 'Retry command' }).click()
  const result = await replay
  expect(result.request().postData()).toBe(originalBody)
  expect(result.status()).toBe(200)
  expect(await result.json()).toEqual(receipt)
  await expect(pending).toHaveCount(0)

  const match = (id: number) => draft.matches.getByRole('button', { name: new RegExp(`Slate plate.*Color ID ${id}\\b`) })
  await expect(match(7)).toHaveAttribute('aria-pressed', 'true')
  await expect(match(12)).toHaveAttribute('aria-pressed', 'false')
  await expect(draft.quantity).toHaveValue('3')
  await expect(draft.scan).toHaveValue(f.a.code)
  await expect(draft.batch).toHaveValue(f.purchaseId)
  await expect(draft.save).toHaveText('Save 3 to ' + f.a.code)
  await expect(draft.save).toBeEnabled()
  const related = (await catalog(page)).filter(row => row.itemNumber === f.original.itemNumber)
  expect(related).toHaveLength(2)
  expect(related.find(row => row.id === receipt!.entityId)).toMatchObject({ colorId: 12, revision: 1 })

  await draft.addVariant.click()
  await expect(color).toHaveValue('7')
  await color.fill('12')
  await dialog.getByRole('button', { name: 'Use existing variant', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect(match(12)).toHaveAttribute('aria-pressed', 'true')
  await expect(match(7)).toHaveAttribute('aria-pressed', 'false')
  await expect(draft.batch).toHaveValue(f.purchaseId)
  await expect(draft.quantity).toHaveValue('')
  await expect(draft.scan).toHaveValue('')
  await expect(draft.save).toBeDisabled()
  expect(posts).toEqual([catalogPath, catalogPath])
  expect(await purchases(page, [f.purchaseId])).toEqual(before)
})

test('compact catalog uses only its own named colors and switches to the saved identity', async ({ page }) => {
  const f = await setup(page)
  const source = 'Workshop ' + f.a.code
  const name = 'Small plate ' + f.a.code
  const fields = { ...identityFields(f.original), itemNumber: 'Short-' + f.a.code, name, variant: null, source }
  await f.write('catalog', 0, fields)
  const target = 'Sea green ' + f.a.code
  const other = 'Blue gray ' + f.a.code
  for (const [index, colorName] of [target, other].entries()) {
    const catalogId = await f.write('catalog', 0, { ...fields, colorId: 0, itemNumber: 'Sample-' + f.a.code,
      source: index ? source + ' II' : source, name: 'Palette sample' })
    const response = await page.request.post(catalogPath + '/visuals/colors', { headers: f.headers, data: {
      commandId: randomUUID(), catalogId, catalogRevision: 1, expectedVersion: 0, name: colorName, rgb: null,
      source: 'Fictional training palette', license: 'operator-owned'
    } })
    expect(response.status()).toBe(200)
  }
  await page.setViewportSize({ width: 320, height: 640 })
  await page.goto('/#catalog')
  const search = page.getByRole('searchbox', { name: 'Search catalog' })
  await search.fill(fields.itemNumber)
  await page.getByRole('button', { name: 'Inspect ' + name, exact: true }).click()
  const details = page.getByRole('dialog', { name, exact: true })
  const pick = details.getByRole('button', { name: 'Add another color or condition' })
  await pick.click()
  const dialog = variantDialog(page)
  await page.keyboard.press('Escape')
  await expect(pick).toBeFocused()
  await pick.click()
  const choices = dialog.getByRole('combobox', { name: 'Saved color' })
  await expect(choices).toContainText(target)
  await expect(choices).not.toContainText(other)
  await choices.selectOption('0')
  await expect(dialog.getByRole('spinbutton', { name: 'Color ID' })).toHaveValue('0')
  await dialog.getByRole('combobox', { name: 'Source license' }).selectOption('operator-owned')
  await dialog.getByRole('combobox', { name: 'Catalog mapping' }).selectOption('confirmed')
  await audit(page)
  expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  await dialog.getByRole('button', { name: 'Save and select variant' }).click()
  await expect(dialog).toHaveCount(0)
  await expect(details.getByText('ID 0', { exact: true })).toBeVisible()
  const selected = (await catalog(page)).find(row => row.itemNumber === fields.itemNumber && row.colorId === 0)!
  expect(selected).toMatchObject({ ...fields, colorId: 0, revision: 1 })
  await expect(details).toContainText(selected.id)
  await details.getByRole('button', { name: 'Close details' }).click()
  await search.fill(target)
  await expect(page.getByRole('button', { name: 'Inspect ' + name, exact: true })).toHaveCount(1)
})

test('reviewing an exact mapping inside intake preserves the counted draft until selection', async ({ page }) => {
  const f = await setup(page)
  const fields = { ...identityFields(f.original), colorId: 0, mapping: 'unmapped' }
  const id = await f.write('catalog', 0, fields)
  const before = await purchases(page, [f.purchaseId])
  const draft = await countedDraft(page, f)
  const posts = observeWrites(page)
  await draft.addVariant.click()
  const picker = variantDialog(page)
  const color = picker.getByRole('spinbutton', { name: 'Color ID' })
  await color.fill('0')
  const review = picker.getByRole('button', { name: 'Review catalog mapping' })
  await review.click()
  const dialog = page.getByRole('dialog', { name: 'Confirm catalog mapping' })
  await expect(dialog).toContainText(f.original.itemNumber)
  await page.keyboard.press('Escape')
  await expect(review).toBeFocused()
  expect(posts).toEqual([])
  await review.click()
  await dialog.getByRole('checkbox', { name: /I verified/ }).check()
  await dialog.getByRole('button', { name: 'Confirm mapping' }).click()
  await expect(dialog).toHaveCount(0)
  await expect(color).toBeFocused()
  await expect(picker.getByRole('button', { name: 'Use existing variant' })).toBeEnabled()
  await picker.getByRole('button', { name: 'Cancel' }).click()
  await expect(draft.quantity).toHaveValue('3')
  await expect(draft.scan).toHaveValue(f.a.code)
  await expect(draft.save).toBeEnabled()
  await draft.addVariant.click()
  await color.fill('0')
  await picker.getByRole('button', { name: 'Use existing variant' }).click()
  await expect(draft.quantity).toHaveValue('')
  await expect(draft.scan).toHaveValue('')
  await expect(draft.quantity).toBeFocused()
  expect(posts).toEqual([catalogPath])
  expect((await catalog(page)).find(row => row.id === id)).toEqual({
    ...fields, id, revision: 2, mapping: 'confirmed', integrationEligible: true
  })
  expect(await purchases(page, [f.purchaseId])).toEqual(before)
})
