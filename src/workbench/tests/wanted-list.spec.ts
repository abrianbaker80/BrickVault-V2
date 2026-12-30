import { readFile } from 'node:fs/promises'
import { randomUUID } from 'node:crypto'
import { expect, type Page } from '@playwright/test'
import { audit, fixture, purchases } from './bin-fixture'
import { test } from './trusted'

const projectsPath = '/api/v1/build-projects'
const details = (page: Page) => page.getByRole('region', { name: 'Project details' })
const list = (page: Page) => page.getByRole('region', { name: 'Wanted list', exact: true })
const importer = (page: Page) => page.getByRole('region', { name: 'Wanted list import', exact: true })
const download = (page: Page) => list(page).getByRole('button', { name: 'Download wanted list', exact: true })
const confirmation = (page: Page) => list(page).getByRole('checkbox', { name: /^Confirm BrickLink match/ })
const upload = (page: Page) => page.getByLabel('Import wanted list', { exact: true })

async function plan(page: Page, f: Awaited<ReturnType<typeof fixture>>) {
  const name = 'Wanted list ' + f.a.code
  const id = await f.write('build-projects', 0, { id: randomUUID(), name, priority: 5, notes: '', archived: false,
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 10 }] })
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  await page.getByRole('button', { name: 'Open ' + name, exact: true }).click()
  await expect(details(page)).toContainText('10 required')
  await expect(details(page)).toContainText('8 available')
  await details(page).getByRole('button', { name: 'Review wanted list', exact: true }).click()
  await expect(list(page)).toContainText('2 missing')
  return id
}

async function newDraft(page: Page, name: string) {
  await page.getByRole('button', { name: 'New project', exact: true }).click()
  const field = page.getByRole('textbox', { name: 'Project name', exact: true })
  await field.fill(name)
  return field
}

test('exports verified missing pieces and imports them as an explicitly matched project requirement', async ({ page }, info) => {
  const f = await fixture(page)
  const before = await purchases(page, [f.paid.purchaseId, f.unknown.purchaseId])
  const itemNumber = 'BIN-' + f.a.code.slice(2)
  const alternate = await f.write('catalog', 0, {
    itemType: 'part', itemNumber, name: 'Alternate wanted-list plate ' + f.a.code, variant: 'b',
    colorState: 'known', colorId: 7, condition: 'new', completeness: 'complete',
    source: 'Operator bin qualification', license: 'operator-owned', mapping: 'confirmed'
  })
  expect(alternate).not.toBe(f.catalogId)
  const sourceProject = await plan(page, f)
  await expect(confirmation(page)).not.toBeChecked()
  await expect(download(page)).toBeDisabled()
  await page.setViewportSize({ width: 320, height: 800 })
  await expect(confirmation(page)).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await audit(page)

  await confirmation(page).check()
  await expect(download(page)).toBeEnabled()
  const started = page.waitForEvent('download')
  await download(page).click()
  const file = await started
  const bytes = await readFile(await file.path())
  const exported = await page.evaluate(xml => {
    const doc = new DOMParser().parseFromString(xml, 'application/xml')
    return { root: doc.documentElement.tagName,
      items: Array.from(doc.querySelectorAll('INVENTORY > ITEM'), item => Object.fromEntries(
        Array.from(item.children, field => [field.tagName, field.textContent]))) }
  }, bytes.toString('utf8'))
  expect(exported).toEqual({ root: 'INVENTORY', items: [{ ITEMTYPE: 'P', ITEMID: itemNumber, COLOR: '7', MINQTY: '2', CONDITION: 'N' }] })

  const importedName = 'Imported wanted list ' + f.a.code
  await newDraft(page, importedName)
  await upload(page).setInputFiles({ name: file.suggestedFilename(), mimeType: 'application/xml', buffer: bytes })
  const matched = importer(page).getByRole('combobox', { name: 'Match row 1', exact: true })
  await expect(matched).toHaveValue('')
  await expect(matched.getByRole('option', { name: /Slate plate/ })).toHaveCount(1)
  const choice = matched.getByRole('option', { name: /Alternate wanted-list plate/ })
  await expect(choice).toHaveCount(1)
  await expect(importer(page).getByRole('button', { name: 'Add to draft', exact: true })).toBeDisabled()
  await matched.selectOption((await choice.getAttribute('value'))!)
  const queue = page.getByRole('list', { name: 'Saved projects' })
  await expect(importer(page).getByRole('combobox', { name: 'Match row 1' })).toHaveValue(alternate)
  await expect(importer(page).locator('small')).toContainText('Alternate wanted-list plate ' + f.a.code)
  expect(await upload(page).evaluate(input => (input as HTMLInputElement).files?.[0]?.name)).toBe(file.suggestedFilename())
  await page.getByRole('combobox', { name: 'Sort projects' }).focus()
  await page.keyboard.press('Tab')
  await expect(queue).toBeFocused()
  await matched.focus()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await audit(page)
  await page.screenshot({ path: info.outputPath('wanted-import.png'), fullPage: true })
  await importer(page).getByRole('button', { name: 'Add to draft', exact: true }).click()
  await expect(page.getByRole('spinbutton', { name: 'Required quantity', exact: true })).toHaveValue('2')
  const submitted = page.waitForResponse(response => response.request().method() === 'POST' &&
    new URL(response.url()).pathname === projectsPath)
  await page.getByRole('button', { name: 'Save project', exact: true }).click()
  const saved = await submitted
  expect(saved.status()).toBe(200)
  const command = saved.request().postDataJSON()
  const receipt = await saved.json()
  expect(receipt).toMatchObject({ entityId: command.id, revision: 1, kind: 'build-project' })
  expect(command).toMatchObject({ name: importedName, expectedRevision: 0,
    lines: [{ catalogId: alternate, catalogRevision: 1, quantity: 2 }] })
  expect(receipt.entityId).not.toBe(sourceProject)
  const readback = await page.request.get(projectsPath, { headers: { ...f.headers, 'X-BrickVault-Project-Holds': '1', 'X-BrickVault-Project-Workflow': '1' } })
  expect(readback.status()).toBe(200)
  const { projects } = await readback.json()
  expect(projects.find((row: { id: string }) => row.id === receipt.entityId)).toMatchObject({
    name: importedName, revision: 1, lines: [{ catalog: { id: alternate }, quantity: 2 }] })
  expect(projects.find((row: { id: string }) => row.id === sourceProject)).toMatchObject({
    revision: 1, lines: [{ catalog: { id: f.catalogId }, quantity: 10 }] })
  expect(await purchases(page, [f.paid.purchaseId, f.unknown.purchaseId])).toEqual(before)
})

test('rejects unsupported fields, DTDs, invalid quantities and duplicate wanted-list rows without replacing the draft', async ({ page }) => {
  const f = await fixture(page)
  const number = 'BIN-' + f.a.code.slice(2)
  const row = `<ITEM><ITEMTYPE>P</ITEMTYPE><ITEMID>${number}</ITEMID><COLOR>7</COLOR><MINQTY>2</MINQTY><CONDITION>N</CONDITION></ITEM>`
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  const cases = [
    ['unsupported', `<INVENTORY>${row.replace('</ITEM>', '<DESCRIPTION>Fictional text</DESCRIPTION></ITEM>')}</INVENTORY>`],
    ['dtd', `<!DOCTYPE INVENTORY [<!ELEMENT INVENTORY ANY>]><INVENTORY>${row}</INVENTORY>`],
    ['quantity', `<INVENTORY>${row.replace('<MINQTY>2</MINQTY>', '<MINQTY>0</MINQTY>')}</INVENTORY>`],
    ['duplicate', `<INVENTORY>${row}${row}</INVENTORY>`]
  ] as const

  for (const [kind, xml] of cases) {
    const name = 'Unchanged draft ' + kind + ' ' + f.a.code
    const field = await newDraft(page, name)
    await upload(page).setInputFiles({ name: kind + '.xml', mimeType: 'application/xml', buffer: Buffer.from(xml) })
    await expect(importer(page).getByRole('alert')).toBeVisible()
    await expect(field).toHaveValue(name)
    await expect(page.getByRole('spinbutton', { name: 'Required quantity', exact: true })).toHaveCount(0)
    await expect(page.getByRole('button', { name: 'Save project', exact: true })).toBeDisabled()
    await page.getByRole('button', { name: 'Cancel', exact: true }).click()
  }
})

test('a fresh wanted-list read clears verification when offer backing increases the missing quantity', async ({ page }) => {
  const f = await fixture(page)
  await plan(page, f)
  await confirmation(page).check()
  await expect(download(page)).toBeEnabled()

  const files: string[] = []
  page.on('download', file => files.push(file.suggestedFilename()))
  // Another operator adds backing after review and before the export read reaches the server.
  await page.route(url => url.pathname === projectsPath, async route => {
    expect(route.request().method()).toBe('GET')
    await f.secondOffer()
    await route.continue()
  }, { times: 1 })
  await download(page).click()
  await expect(list(page)).toContainText('4 missing')
  await expect(confirmation(page)).not.toBeChecked()
  await expect(download(page)).toBeDisabled()
  expect(files).toEqual([])
})

test('a combined list counts shared stock once even with a hidden plan and excludes archived demand', async ({ page }, info) => {
  const f = await fixture(page)
  const id = await plan(page, f)
  const scope = page.getByRole('button', { name: 'All active projects · Wanted list' })
  await f.write('build-projects', 1, { id, name: 'Bridge ' + f.a.code, priority: 2, notes: '', archived: false,
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 5 }] })
  for (const archived of [false, true]) {
    await f.write('build-projects', 0, { id: randomUUID(), name: 'Deck ' + f.a.code, priority: 10, notes: '', archived,
      lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: archived ? 12 : 6 }] })
  }
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(list(page)).toContainText('No pieces missing.')
  await page.getByRole('searchbox', { name: 'Find project' }).fill('Bridge ' + f.a.code)
  await scope.click()
  const row = list(page).getByRole('article').filter({ hasText: f.item })
  await expect(row).toHaveCount(1)
  await expect(row).toContainText('11 required · 8 available · 3 missing')
  await expect(row).toContainText('Deck ' + f.a.code + ' × 6')
  await expect(row).toContainText('Bridge ' + f.a.code + ' × 5')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({ path: info.outputPath('wanted-queue.png') })
  await f.revise()
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(list(page)).toContainText('Review catalog change for BIN-' + f.a.code.slice(2))
  await expect(download(page)).toBeDisabled()
})

test('export preserves the exact used part number and refuses indistinguishable local variants', async ({ page }) => {
  const f = await fixture(page)
  const name = 'Used build ' + f.a.code
  const number = '00&' + f.a.code
  const item = { itemType: 'part', itemNumber: number, name: 'Fictional clip', colorState: 'known', colorId: 8,
    condition: 'used', completeness: 'complete', source: 'Fictional catalog', license: 'operator-owned', mapping: 'confirmed' }
  const first = await f.write('catalog', 0, { ...item, variant: 'a' })
  const second = await f.write('catalog', 0, { ...item, variant: 'b' })
  const body = { id: randomUUID(), name, priority: 1, notes: '', archived: false }
  const line = { catalogId: first, catalogRevision: 1, quantity: 4 }
  await f.write('build-projects', 0, { ...body, lines: [line] })
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  await page.getByRole('button', { name: 'Open ' + name, exact: true }).click()
  await details(page).getByRole('button', { name: 'Review wanted list' }).click()
  await confirmation(page).check()
  const start = page.waitForEvent('download')
  await download(page).click()
  const file = await start
  const xml = await readFile(await file.path(), 'utf8')
  expect(xml).toContain('<ITEMID>00&amp;' + f.a.code + '</ITEMID>')
  expect(xml).toContain('<CONDITION>U</CONDITION>')
  await f.write('build-projects', 1, { ...body, lines: [line, { ...line, catalogId: second }] })
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(list(page)).toContainText('Different catalog records would become the same XML item')
  await expect(download(page)).toBeDisabled()
})
