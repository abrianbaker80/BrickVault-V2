import { expect, type Page, type Request } from '@playwright/test'
import type { Workspace } from '../src/api'
import { fixture } from './bin-fixture'
import { test } from './trusted'

const catalogPath = '/api/v1/catalog'
const isCatalogWrite = (request: Request) => request.method() === 'POST' && new URL(request.url()).pathname === catalogPath

async function readCatalog(page: Page) {
  const response = await page.request.get('/api/v1/workspace')
  expect(response.status()).toBe(200)
  const workspace: Workspace = await response.json()
  expect(workspace.complete).toBe(true)
  return workspace.catalog
}

test('a Catalog sibling needs a fresh review when its source changes before commit', async ({ page }) => {
  const f = await fixture(page)
  const original = (await readCatalog(page)).find(row => row.id === f.catalogId)!
  expect(original).toMatchObject({ id: f.catalogId, revision: 1, name: f.item, colorId: 7, condition: 'new', integrationEligible: true })
  const { itemNumber } = original
  const writes: string[] = []
  page.on('request', request => {
    if (isCatalogWrite(request)) writes.push(request.postData()!)
  })
  await page.goto('/#catalog')
  await page.getByRole('searchbox', { name: 'Search catalog' }).fill(itemNumber)
  await page.getByRole('button', { name: 'Inspect ' + f.item, exact: true }).click()
  const inspector = page.locator('[aria-labelledby="item-title"]')
  const add = inspector.getByRole('button', { name: 'Add another color or condition', exact: true })
  const dialog = page.getByRole('dialog', { name: 'Part color and condition', exact: true })
  const color = dialog.getByRole('spinbutton', { name: 'Color ID', exact: true })
  const save = dialog.getByRole('button', { name: 'Save and select variant', exact: true })
  async function prepareSibling() {
    await add.click()
    await expect(color).toHaveValue('7')
    await expect(dialog.getByRole('combobox', { name: 'Condition', exact: true })).toHaveValue('new')
    await color.fill('12')
    await dialog.getByRole('combobox', { name: 'Source license', exact: true }).selectOption('permitted')
    await dialog.getByRole('combobox', { name: 'Catalog mapping', exact: true }).selectOption('confirmed')
  }
  await prepareSibling()

  let release!: () => void
  const keepPending = new Promise<void>(resolve => { release = resolve })
  await page.route('**' + catalogPath, async route => {
    await keepPending
    const response = await route.fetch()
    try { await route.fulfill({ response }) }
    finally { await response.dispose() }
  }, { times: 1 })
  const sent = page.waitForRequest(isCatalogWrite)
  const failed = page.waitForResponse(response => isCatalogWrite(response.request()))
  try {
    await save.click()
    const request = await sent
    expect(request.postDataJSON()).toMatchObject({ expectedRevision: 0, colorId: 12, name: original.name,
      variantOf: { catalogId: f.catalogId, revision: 1 } })
    await f.revise()
  } finally { release() }
  const conflict = await failed
  expect(conflict.status()).toBe(409)
  expect(await conflict.json()).toMatchObject({ code: 'revision_conflict' })
  await expect(dialog).toBeVisible()
  expect(writes).toHaveLength(1)
  const afterConflict = (await readCatalog(page)).filter(row => row.itemNumber === itemNumber)
  expect(afterConflict).toHaveLength(1)
  const [edited] = afterConflict
  expect(edited.name).not.toBe(original.name)
  expect(edited).toEqual({ ...original, revision: 2, name: edited.name })

  const cancel = dialog.getByRole('button', { name: 'Cancel', exact: true })
  await expect(cancel).toBeEnabled()
  await expect.poll(async () => await save.count() === 0 || !(await save.isEnabled())).toBe(true)
  await cancel.click()
  await expect(dialog).toHaveCount(0)
  await expect(page.getByRole('region', { name: 'Pending confirmations' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(inspector.getByRole('heading', { name: edited.name, exact: true })).toBeVisible()
  await prepareSibling()
  const succeeded = page.waitForResponse(response => isCatalogWrite(response.request()))
  await save.click()
  const saved = await succeeded
  expect(saved.status()).toBe(200)
  expect(saved.request().postDataJSON()).toMatchObject({ expectedRevision: 0, colorId: 12, name: edited.name,
    variantOf: { catalogId: f.catalogId, revision: 2 } })
  const receipt = await saved.json()
  expect(receipt).toMatchObject({ kind: 'catalog', revision: 1 })
  expect(receipt.entityId).not.toBe(f.catalogId)
  const final = (await readCatalog(page)).filter(row => row.itemNumber === itemNumber)
  expect(final).toHaveLength(2)
  expect(final.find(row => row.id === f.catalogId)).toEqual(edited)
  expect(final.find(row => row.id === receipt.entityId)).toEqual({ ...edited, id: receipt.entityId, revision: 1,
    colorId: 12, mapping: 'confirmed', license: 'permitted' })
  expect(writes).toHaveLength(2)
})
