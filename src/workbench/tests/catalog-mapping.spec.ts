import { expect, type Page } from '@playwright/test'
import type { CatalogInput, StockPage, Workspace } from '../src/api'
import { fixture, purchases } from './bin-fixture'
import { test } from './trusted'

const catalogPath = '/api/v1/catalog'
const inspector = (page: Page) => page.locator('[aria-labelledby="item-title"]')
const review = (page: Page) => inspector(page).getByRole('button', { name: 'Review catalog mapping', exact: true })
const confirmation = (page: Page) => page.getByRole('dialog', { name: 'Confirm catalog mapping', exact: true })
const witness = (page: Page) => confirmation(page).getByRole('checkbox', { name: /I verified/ })
const save = (page: Page) => confirmation(page).getByRole('button', { name: 'Confirm mapping', exact: true })
const nextCatalogReply = (page: Page) => page.waitForResponse(response => response.request().method() === 'POST' &&
  new URL(response.url()).pathname === catalogPath)

async function record(page: Page, itemNumber: string) {
  const response = await page.request.get('/api/v1/workspace')
  expect(response.status()).toBe(200)
  const snapshot: Workspace = await response.json()
  expect(snapshot.complete).toBe(true)
  const sameNumber = snapshot.catalog.filter(row => row.itemNumber === itemNumber)
  expect(sameNumber).toHaveLength(1)
  return sameNumber[0]
}

async function sample(page: Page, license: CatalogInput['license']) {
  const f = await fixture(page)
  const fields: CatalogInput = { itemType: 'part', itemNumber: 'MAP-' + f.a.code, name: 'Fictional mapping plate ' + f.a.code,
    variant: 'a', colorId: 0, colorState: 'known', condition: 'new', completeness: 'complete', source: 'Fictional mapping source',
    license, mapping: 'ambiguous' }
  const id = await f.write('catalog', 0, fields)
  const original = await record(page, fields.itemNumber)
  expect(original).toEqual({ ...fields, id, revision: 1, integrationEligible: false })
  const writes: string[] = []
  page.on('request', request => {
    const path = new URL(request.url()).pathname
    if (request.method() === 'POST' && path.startsWith('/api/v1/')) writes.push(path)
  })
  await page.goto('/#catalog')
  await page.getByRole('searchbox', { name: 'Search catalog' }).fill(fields.itemNumber)
  await page.getByRole('button', { name: 'Inspect ' + fields.name, exact: true }).click()
  await expect(inspector(page).getByRole('heading', { name: fields.name, exact: true })).toBeVisible()
  return { ...f, fields, id, original, writes }
}

function verifyCommand(body: Record<string, unknown>, fields: CatalogInput, id: string, revision: number) {
  expect(body).toEqual({ ...fields, id, expectedRevision: revision, mapping: 'confirmed', commandId: expect.any(String) })
}

test('confirming mapping keeps the exact known color zero identity and makes it selectable in Add Part', async ({ page }) => {
  const f = await sample(page, 'permitted')
  const purchaseIds = [f.paid.purchaseId, f.unknown.purchaseId]
  const before = await purchases(page, purchaseIds)
  await review(page).click()
  await expect(confirmation(page)).toBeVisible()
  await expect(witness(page)).not.toBeChecked()
  await expect(save(page)).toBeDisabled()
  await witness(page).check()
  const posted = nextCatalogReply(page)
  await save(page).click()
  const result = await posted
  expect(result.status()).toBe(200)
  verifyCommand(result.request().postDataJSON(), f.fields, f.id, 1)
  expect(await result.json()).toMatchObject({ entityId: f.id, revision: 2, kind: 'catalog' })
  await expect(confirmation(page)).toHaveCount(0)
  expect(await record(page, f.fields.itemNumber)).toEqual({ ...f.original, revision: 2, mapping: 'confirmed', integrationEligible: true })

  await page.goto('/#add-part')
  await page.getByRole('region', { name: 'Intake session' }).getByRole('combobox', { name: 'Condition', exact: true }).selectOption('new')
  const identity = page.getByRole('region', { name: 'Item identity' })
  await identity.getByRole('textbox', { name: 'Search catalog' }).fill(f.fields.itemNumber)
  const match = identity.getByRole('list', { name: 'Catalog matches' }).getByRole('button', { name: new RegExp(f.fields.itemNumber + '.*Color ID 0\\b') })
  await match.click()
  await expect(identity.locator('.identity')).toContainText(f.fields.name)
  await expect(identity.locator('.identity')).toContainText('Color ID 0')
  expect(f.writes).toEqual([catalogPath])
  expect(await purchases(page, purchaseIds)).toEqual(before)
  const stock = await page.request.get('/api/v1/inventory/positions', { params: { q: f.fields.itemNumber } })
  expect(stock.status()).toBe(200)
  const stockPage: StockPage = await stock.json()
  expect(stockPage).toMatchObject({ complete: true, matchingPositions: 0, rows: [] })
})

test('a restricted source cannot open a mapping-only review', async ({ page }) => {
  const f = await sample(page, 'restricted')
  await expect(review(page)).toHaveCount(0)
  await expect(confirmation(page)).toHaveCount(0)
  expect(await record(page, f.fields.itemNumber)).toEqual(f.original)
  expect(f.writes).toEqual([])
})

test('a conflicting catalog revision requires a new mapping review and preserves the newer name', async ({ page }) => {
  const f = await sample(page, 'operator-owned')
  await review(page).click()
  await expect(confirmation(page)).toBeVisible()
  const updatedName = f.fields.name + ' revised'
  await f.write('catalog', 1, { ...f.fields, id: f.id, name: updatedName })

  await witness(page).check()
  const attempt = nextCatalogReply(page)
  await save(page).click()
  const rejected = await attempt
  expect(rejected.status()).toBe(409)
  expect(await rejected.json()).toMatchObject({ code: 'revision_conflict' })
  verifyCommand(rejected.request().postDataJSON(), f.fields, f.id, 1)

  await expect.poll(async () => !(await confirmation(page).isVisible()) || await save(page).count() === 0 ||
    !(await save(page).isEnabled())).toBe(true)
  if (await confirmation(page).isVisible()) await confirmation(page).getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(confirmation(page)).toHaveCount(0)
  await expect(page.getByRole('region', { name: 'Pending confirmations' })).toHaveCount(0)
  expect(f.writes).toEqual([catalogPath])
  expect(await record(page, f.fields.itemNumber)).toEqual({ ...f.original, name: updatedName, revision: 2 })

  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(inspector(page).getByRole('heading', { name: updatedName, exact: true })).toBeVisible()
  await review(page).click()
  await expect(witness(page)).not.toBeChecked()
  await expect(save(page)).toBeDisabled()
  await witness(page).check()
  const fresh = nextCatalogReply(page)
  await save(page).click()
  const accepted = await fresh
  expect(accepted.status()).toBe(200)
  verifyCommand(accepted.request().postDataJSON(), { ...f.fields, name: updatedName }, f.id, 2)
  expect(await accepted.json()).toMatchObject({ entityId: f.id, revision: 3, kind: 'catalog' })
  expect(await record(page, f.fields.itemNumber)).toEqual({
    ...f.original, name: updatedName, revision: 3, mapping: 'confirmed', integrationEligible: true
  })
  expect(f.writes).toEqual([catalogPath, catalogPath])
})

test('mapping queue excludes incomplete identities and restricted sources and clears with search', async ({ page }) => {
  const f = await sample(page, 'operator-owned')
  await inspector(page).getByRole('button', { name: 'Close details' }).click()
  const prefix = f.fields.itemNumber
  for (const [index, extra] of [{ colorState: 'unknown', colorId: null }, { condition: 'unknown' },
    { completeness: 'unknown' }, { license: 'restricted' }, { license: 'unknown' }, { mapping: 'confirmed' }].entries()) {
    await f.write('catalog', 0, { ...f.fields, ...extra, itemNumber: prefix + '-' + index })
  }
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  const status = page.getByRole('combobox', { name: 'Catalog status' })
  const results = page.getByRole('button', { name: 'Inspect ' + f.fields.name, exact: true })
  await expect(results).toHaveCount(7)
  await status.selectOption('blocked')
  await expect(results).toHaveCount(6)
  await status.selectOption('mapping')
  await expect(results).toHaveCount(1)
  await expect(results).toHaveAccessibleDescription(new RegExp(prefix + ' .*ID 0'))
  await page.getByRole('searchbox', { name: 'Search catalog' }).fill(prefix + '-0')
  await expect(results).toHaveCount(0)
  await page.getByRole('button', { name: 'Clear search' }).click()
  await expect(status).toHaveValue('all')
  await expect(results).toHaveCount(7)
  expect(f.writes).toEqual([])
})

test('entering either register refreshes the shared snapshot before a write', async ({ page }) => {
  const f = await fixture(page)
  const number = 'FRESH-' + f.a.code
  await f.write('catalog', 0, { itemType: 'part', itemNumber: number, name: number, variant: null, colorId: 0,
    colorState: 'known', condition: 'new', completeness: 'complete', source: 'Practice', license: 'permitted', mapping: 'confirmed' })
  async function enter(view: 'Catalog' | 'Locations', label: string, create: string) {
    let release!: () => void
    const gate = new Promise<void>(resolve => { release = resolve })
    const path = '**/api/v1/workspace'
    await page.route(path, async route => {
      await gate
      await route.continue()
    }, { times: 1 })
    const get = page.waitForRequest(path, { timeout: 5000 })
    try {
      await page.getByRole('link', { name: view, exact: true }).click()
      await get
      await expect(page.getByRole('button', { name: create, exact: true })).toBeDisabled()
    } finally { release() }
    await expect(page.getByRole('button', { name: create, exact: true })).toBeEnabled()
    await page.getByRole('searchbox', { name: 'Search ' + view.toLowerCase() }).fill(label)
    await expect(page.getByRole('button', { name: 'Inspect ' + label, exact: true })).toBeVisible()
  }
  await enter('Catalog', number, 'New catalog item')
  await f.write('locations', 0, { name: number, code: number })
  await enter('Locations', number, 'New location')
})
