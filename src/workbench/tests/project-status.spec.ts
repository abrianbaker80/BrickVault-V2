import { randomUUID } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { expect, type Locator, type Page } from '@playwright/test'
import { fixture, purchases } from './bin-fixture'
import { test } from './trusted'

const details = (page: Page) => page.getByRole('region', { name: 'Project details', exact: true })
const editor = (page: Page) => page.getByRole('region', { name: 'Project editor', exact: true })
const history = (page: Page) => page.getByRole('region', { name: 'Build history', exact: true })
const wanted = (page: Page) => page.getByRole('region', { name: 'Wanted list', exact: true })
const status = (page: Page) => editor(page).getByRole('combobox', { name: 'Build status', exact: true })
const permanentUse = (page: Page) => editor(page).getByRole('combobox', { name: 'Permanent use', exact: true })
const button = (scope: Page | Locator, name: string) => scope.getByRole('button', { name, exact: true })

async function save(page: Page, name: string, revision: number) {
  const saved = page.waitForResponse(response => response.request().method() === 'POST' &&
    new URL(response.url()).pathname === '/api/v1/build-projects')
  await button(editor(page), 'Save project').click()
  const response = await saved
  expect(response.status()).toBe(200)
  const receipt: { entityId: string; revision: number } = await response.json()
  expect(receipt.revision).toBe(revision)
  await expect(details(page).getByRole('heading', { name, exact: true })).toBeVisible()
  return receipt
}

async function createPlan(page: Page, f: Awaited<ReturnType<typeof fixture>>, name: string, units: number, use: 'personal' | 'resale') {
  await button(page, 'New project').click()
  await expect(status(page)).toHaveValue('planned')
  await expect(permanentUse(page)).toHaveValue('')
  await editor(page).getByRole('textbox', { name: 'Project name', exact: true }).fill(name)
  await permanentUse(page).selectOption(use)
  await editor(page).getByRole('searchbox', { name: 'Find catalog item', exact: true }).fill(f.item)
  await editor(page).getByRole('button', { name: new RegExp('^Add .*' + f.item) }).click()
  await editor(page).getByRole('spinbutton', { name: 'Required quantity', exact: true }).fill(String(units))
  return save(page, name, 1)
}

test('pausing protects a personal build hold and removes only that plan from combined demand until it resumes', async ({ page }) => {
  page.setDefaultTimeout(12_000)
  const f = await fixture(page)
  const originalName = 'Fictional bridge design ' + f.a.code
  const personalName = 'Fictional bridge build ' + f.a.code
  const resaleName = 'Fictional resale tower ' + f.a.code
  const view = details(page)
  const queueStatus = page.getByRole('combobox', { name: 'Project status', exact: true })
  const shared = view.getByRole('region', { name: 'Shared requirements', exact: true })
  const edit = () => button(view, 'Edit project').click()
  const open = (name: string) => button(page, 'Open ' + name)
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  const personal = await createPlan(page, f, originalName, 10, 'personal')
  await expect(view).toContainText('Personal use')
  const resale = await createPlan(page, f, resaleName, 7, 'resale')
  await expect(view).toContainText('Finished item for resale')

  await open(originalName).click()
  await edit()
  await expect(permanentUse(page)).toHaveValue('personal')
  await status(page).selectOption('in-progress')
  await editor(page).getByRole('textbox', { name: 'Project name', exact: true }).fill(personalName)
  const activated = await save(page, personalName, 2)
  expect(activated.entityId).toBe(personal.entityId)

  const expectedLink = { id: personal.entityId, revision: activated.revision }
  const holdId = await f.write('receiving/holds', 5, { purchaseId: f.paid.purchaseId, positionId: f.position,
    locationId: f.a.id, confirmedLocationCode: f.a.code, quantity: 2, purpose: personalName,
    reason: 'Protect two fictional bridge pieces', project: expectedLink })
  await button(page, 'Refresh').click()
  await expect(view).toContainText('2 held for this project')
  const purchaseIds = [f.paid.purchaseId, f.unknown.purchaseId]
  const stockWithHold = await purchases(page, purchaseIds)
  const positionPath = '/api/v1/receiving/bins/' + f.a.id + '/positions/' + f.position +
    '/holds?buyerDemand=true&quarantine=true&projectHolds=true'
  async function readPosition() {
    const result = await page.request.get(positionPath, { headers: f.headers })
    expect(result.status()).toBe(200)
    return result.json()
  }
  const positionWithHold = await readPosition()
  expect(positionWithHold).toMatchObject({ positionId: f.position, ledgerQuantity: 6, reservedQuantity: 2,
    holds: [{ id: holdId, purpose: personalName, remainingQuantity: 2, project: expectedLink }] })
  async function expectStockUnchanged() {
    expect(await purchases(page, purchaseIds)).toEqual(stockWithHold)
    const position = await readPosition()
    expect(position).toMatchObject({ ledgerQuantity: positionWithHold.ledgerQuantity,
      reservedQuantity: positionWithHold.reservedQuantity, purchaseRevision: positionWithHold.purchaseRevision })
    expect(position.holds).toEqual(positionWithHold.holds)
  }

  async function combined(paused: boolean) {
    await button(page, 'All active projects · Wanted list').click()
    const item = wanted(page).getByRole('article').filter({ hasText: f.item })
    await expect(item).toHaveCount(1)
    await expect(item).toContainText(resaleName + ' × 7')
    if (paused) {
      await expect(item).not.toContainText(personalName)
      await expect(item).toContainText('7 required · 6 available · 1 missing')
    } else {
      await expect(item).toContainText(personalName + ' × 10')
      await expect(item).toContainText('17 required · 8 available · 9 missing')
      await expect(item).toContainText('2 held for these plans included in availability.')
    }
    await button(wanted(page), 'Close list').click()
  }
  async function sharedWithBoth() {
    await expect(shared).toContainText('17 required across 2 projects')
    await expect(shared).toContainText('Includes 2 held for these projects')
    await expect(shared).toContainText('9 short across projects')
  }

  await sharedWithBoth()
  await combined(false)
  await edit()
  await expect(status(page)).toHaveValue('in-progress')
  await status(page).selectOption('paused')
  expect((await save(page, personalName, 3)).entityId).toBe(personal.entityId)
  await expect(view).toContainText('Paused')
  const legacy = await page.request.get('/api/v1/build-projects', { headers: { ...f.headers, 'X-BrickVault-Project-Holds': '1' } })
  expect(legacy.status()).toBe(426)
  expect(await legacy.text()).toContain('project_workflow_upgrade_required')
  await page.reload()
  await expect(queueStatus).toHaveValue('false')
  await expect(open(personalName)).toBeVisible()
  await open(personalName).click()
  await expect(view).toContainText('Paused')
  await expect(view).toContainText('Personal use')
  await expect(view).toContainText('2 held for this project')
  await expect(history(page)).toContainText(originalName)
  await expect(history(page)).toContainText(personalName)
  await expect(history(page)).toContainText('Planned')
  await expect(history(page)).toContainText(/In[- ]progress/i)
  await expect(history(page)).toContainText('Paused')
  await expect(history(page)).toContainText('Personal use')
  await expect(shared).toHaveCount(0)
  await button(view, 'Review wanted list').click()
  const own = wanted(page).getByRole('article').filter({ hasText: f.item })
  await expect(own).toContainText('10 required · 8 available · 2 missing')
  await expect(own).toContainText('2 held for these plans included in availability.')
  await own.getByRole('checkbox', { name: /Confirm BrickLink match/ }).check()
  const downloaded = page.waitForEvent('download')
  await button(wanted(page), 'Download wanted list').click()
  const xml = await readFile(await (await downloaded).path(), 'utf8')
  expect(xml).toContain('<MINQTY>2</MINQTY>')
  expect(xml.match(/<ITEM>/g)).toHaveLength(1)
  await button(wanted(page), 'Close list').click()
  await expectStockUnchanged()

  await open(resaleName).click()
  await expect(shared).toHaveCount(0)
  await combined(true)
  await open(personalName).click()
  await edit()
  await expect(status(page)).toHaveValue('paused')
  await status(page).selectOption('completed')
  await expect(button(editor(page), 'Save project')).toBeDisabled()
  await button(editor(page), 'Cancel').click()
  await expect(view).toContainText('Paused')
  await edit()
  await status(page).selectOption('in-progress')
  expect((await save(page, personalName, 4)).entityId).toBe(personal.entityId)
  await expect(history(page)).toContainText('Paused')
  await expect(history(page)).toContainText(originalName)
  await sharedWithBoth()
  await combined(false)
  await expectStockUnchanged()

  await open(resaleName).click()
  await edit()
  await expect(permanentUse(page)).toHaveValue('resale')
  await status(page).selectOption('completed')
  expect((await save(page, resaleName, 2)).entityId).toBe(resale.entityId)
  await queueStatus.selectOption('false')
  await expect(open(resaleName)).toHaveCount(0)
  await expect(open(personalName)).toBeVisible()
  await queueStatus.selectOption('completed')
  await expect(open(personalName)).toHaveCount(0)
  await open(resaleName).click()
  await expect(view).toContainText('Finished item for resale')
  await expect(history(page)).toContainText('Completed')
  await expect(history(page)).toContainText('Finished item for resale')
  await expectStockUnchanged()

  await edit()
  await editor(page).getByRole('checkbox', { name: 'Archive this plan', exact: true }).check()
  await save(page, resaleName, 3)
  await expect(view).toContainText('Archived')
  await expectStockUnchanged()
})

test('a second operator pausing a build during the export check requires fresh confirmation', async ({ page }) => {
  const f = await fixture(page)
  const name = 'Fictional cabin ' + f.a.code
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  const plan = await createPlan(page, f, name, 10, 'resale')
  await button(details(page), 'Review wanted list').click()
  const match = wanted(page).getByRole('checkbox', { name: /Confirm BrickLink match/ })
  const download = button(wanted(page), 'Download wanted list')
  await match.check()
  await expect(download).toBeEnabled()
  const files: string[] = []
  page.on('download', file => files.push(file.suggestedFilename()))
  await page.route(url => url.pathname === '/api/v1/build-projects', async route => {
    await f.write('build-projects', 1, { id: plan.entityId, name, priority: 5, notes: '', archived: false,
      workflow: { status: 'paused', permanentUse: 'resale' },
      lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 10 }] })
    await route.continue()
  }, { times: 1 })
  await download.click()
  await expect(wanted(page)).toContainText('This paused build has its own list')
  await expect(wanted(page)).toContainText('Review the updated list.')
  await expect(match).not.toBeChecked()
  await expect(download).toBeDisabled()
  expect(files).toEqual([])
})

test('pausing a stale catalog requirement keeps the original reservation and unblocks shared sourcing for that item', async ({ page }) => {
  const f = await fixture(page)
  const name = 'Fictional lock ' + f.a.code
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  const plan = await createPlan(page, f, name, 10, 'personal')
  await f.write('receiving/holds', 5, { purchaseId: f.paid.purchaseId, positionId: f.position,
    locationId: f.a.id, confirmedLocationCode: f.a.code, quantity: 2, purpose: name, reason: 'Fictional frame',
    project: { id: plan.entityId, revision: 1 } })
  await f.revise()
  const currentName = 'Fictional current lock ' + f.a.code
  await f.write('build-projects', 0, { id: randomUUID(), name: currentName, priority: 5, notes: '', archived: false,
    lines: [{ catalogId: f.catalogId, catalogRevision: 2, quantity: 3 }] })
  await page.reload()
  await button(page, 'Open ' + name).click()
  const catalogIssue = 'Review catalog change for BIN-' + f.a.code.slice(2)
  await button(page, 'All active projects · Wanted list').click()
  await expect(wanted(page)).toContainText(catalogIssue)
  await button(wanted(page), 'Close list').click()
  await button(details(page), 'Edit project').click()
  await status(page).selectOption('paused')
  await permanentUse(page).selectOption('resale')
  await expect(button(editor(page), 'Save project')).toBeDisabled()
  await permanentUse(page).selectOption('personal')
  await save(page, name, 2)
  await expect(details(page)).toContainText('2 held · Project revision 1 · Review required')
  await button(page, 'All active projects · Wanted list').click()
  await expect(wanted(page)).toContainText('Paused builds are excluded.')
  await expect(wanted(page)).not.toContainText(catalogIssue)
  const current = wanted(page).getByRole('article').filter({ hasText: currentName })
  await expect(current).toContainText('3 required · 0 available · 3 missing')
})
