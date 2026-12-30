import { randomUUID } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { expect, type Page, type Request } from '@playwright/test'
import type { Workspace } from '../src/api'
import type { Projects } from '../src/buildProjects'
import { audit, fixture, purchases } from './bin-fixture'
import { test } from './trusted'

const projectsPath = '/api/v1/build-projects'
const isProjectWrite = (request: Request) => request.method() === 'POST' && new URL(request.url()).pathname === projectsPath
const details = (page: Page) => page.getByRole('region', { name: 'Project details', exact: true })
const reason = 'Use the matching red pieces for the crossbeam'

async function setup(page: Page) {
  const f = await fixture(page)
  const response = await page.request.get('/api/v1/workspace')
  expect(response.status()).toBe(200)
  const workspace: Workspace = await response.json()
  const original = workspace.catalog.find(row => row.id === f.catalogId)!
  expect(original).toMatchObject({ revision: 1, itemType: 'part', variant: 'a', colorId: 7, integrationEligible: true })
  const { itemType, itemNumber, variant, name, colorState, condition, completeness, source, license, mapping } = original
  const fields = { itemType, itemNumber, variant, name, colorState, colorId: 5, condition, completeness, source, license, mapping }
  const otherVariant = await f.write('catalog', 0, { ...fields, variant: 'b', name: 'Wrong variant ' + f.a.code })
  const target = await f.write('catalog', 0, fields)
  const plan = { id: randomUUID(), name: 'Fictional color review ' + f.a.code, priority: 5, notes: '', archived: false,
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 5 }] }
  expect(await f.write('build-projects', 0, plan)).toBe(plan.id)
  const holdId = await f.write('receiving/holds', 5, { purchaseId: f.paid.purchaseId, positionId: f.position,
    locationId: f.a.id, confirmedLocationCode: f.a.code, quantity: 3, purpose: plan.name,
    reason: 'Protect the three in the recorded bin for this build', project: { id: plan.id, revision: 1 } })
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  await page.getByRole('button', { name: 'Open ' + plan.name, exact: true }).click()
  return { ...f, holdId, plan, otherVariant, target }
}

async function readProject(page: Page, f: Awaited<ReturnType<typeof setup>>) {
  const response = await page.request.get(projectsPath, { headers: { ...f.headers, 'X-BrickVault-Project-Holds': '1', 'X-BrickVault-Project-Workflow': '1' } })
  expect(response.status()).toBe(200)
  const workspace: Projects = await response.json()
  expect(workspace.complete).toBe(true)
  const project = workspace.projects.find(row => row.id === f.plan.id)
  if (!project) throw new Error('Expected the fixture project in the workspace snapshot')
  return project
}

test('only unheld pieces can change color and exact recovery preserves the original holds and wanted-list deficit', async ({ page }) => {
  const f = await setup(page)
  const purchaseIds = [f.paid.purchaseId, f.unknown.purchaseId]
  const originalStock = await purchases(page, purchaseIds)
  const before = await readProject(page, f)
  expect(before).toMatchObject({ revision: 1, lines: [{ catalog: { id: f.catalogId }, quantity: 5,
    holds: [{ holdId: f.holdId, remainingQuantity: 3, credited: true }] }] })
  const view = details(page)
  const originalLine = view.getByRole('article').filter({ hasText: 'Color ID 7' }).filter({ hasText: /\d+ required/ })
  await expect(originalLine).toContainText('5 required')
  await expect(originalLine).toContainText('3 held for this project')
  await originalLine.getByRole('button', { name: 'Substitute color', exact: true }).click()
  const substitution = page.getByRole('region', { name: 'Color substitution', exact: true })
  const replacement = substitution.getByRole('combobox', { name: 'Replacement color', exact: true })
  const option = replacement.getByRole('option', { name: /Color ID 5/ })
  await expect(option).toHaveCount(1)
  await expect(option).toHaveAttribute('value', f.target)
  await expect(replacement.locator(`option[value="${f.otherVariant}"]`)).toHaveCount(0)
  await replacement.selectOption(f.target)
  const quantity = substitution.getByRole('spinbutton', { name: 'Quantity to substitute', exact: true })
  const confirm = substitution.getByRole('button', { name: 'Confirm substitution', exact: true })
  await substitution.getByRole('textbox', { name: 'Reason for substitution', exact: true }).fill(reason)
  await quantity.fill('3')
  await expect(confirm).toBeDisabled()
  await quantity.fill('2')
  await expect(confirm).toBeEnabled()
  await page.setViewportSize({ width: 320, height: 800 })
  await expect(confirm).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
  await audit(page)
  await page.setViewportSize({ width: 1000, height: 800 })

  let receipt: { commandId: string; entityId: string; correlationId: string; revision: number } | undefined
  await page.route('**' + projectsPath, async route => {
    if (!isProjectWrite(route.request()) || receipt) return route.continue()
    const result = await route.fetch()
    try {
      expect(result.status()).toBe(200)
      receipt = await result.json()
    } finally { await result.dispose() }
    await route.abort('connectionreset')
  })
  const sent = page.waitForRequest(isProjectWrite)
  await confirm.click()
  const initial = await sent
  const body = initial.postDataJSON()
  expect(body).toMatchObject({ id: f.plan.id, expectedRevision: 1, substitution: {
    fromCatalogId: f.catalogId, fromRevision: 1, toCatalogId: f.target, toRevision: 1, quantity: 2, reason
  } })
  const pending = page.getByRole('region', { name: 'Pending confirmations' })
  await expect(pending).toContainText(body.commandId)
  expect(receipt).toMatchObject({ entityId: f.plan.id, revision: 2, commandId: body.commandId })

  await page.reload()
  await expect(pending).toContainText(body.commandId)
  const replay = page.waitForResponse(result => isProjectWrite(result.request()))
  await pending.getByRole('button', { name: 'Retry command', exact: true }).click()
  const recovered = await replay
  expect(recovered.status()).toBe(200)
  expect(recovered.request().postData()).toBe(initial.postData())
  expect(await recovered.json()).toEqual(receipt)
  await expect(pending).toHaveCount(0)

  async function confirmHistory() {
    await expect(view.getByRole('heading', { name: f.plan.name, exact: true })).toBeVisible()
    const changes = view.getByRole('region', { name: 'Color changes', exact: true })
    await expect(changes).toContainText(reason)
    await expect(changes).toContainText(/\b7\b/)
    await expect(changes).toContainText(/\b5\b/)
    await expect(originalLine).toContainText('3 required')
    await expect(originalLine).toContainText('3 held for this project')
    const substituted = view.getByRole('article').filter({ hasText: 'Color ID 5' }).filter({ hasText: '2 required' })
    await expect(substituted).toContainText('2 missing')
  }
  await confirmHistory()
  await page.reload()
  await page.getByRole('button', { name: 'Open ' + f.plan.name, exact: true }).click()
  await confirmHistory()

  const after = await readProject(page, f)
  expect(after.revision).toBe(2)
  expect(after.lines).toHaveLength(2)
  expect(after.lines.find(row => row.catalog.id === f.catalogId))
    .toMatchObject({ quantity: 3, missingQuantity: 0, holds: before.lines[0].holds })
  expect(after.lines.find(row => row.catalog.id === f.target))
    .toMatchObject({ quantity: 2, missingQuantity: 2, holds: [] })
  expect(await purchases(page, purchaseIds)).toEqual(originalStock)

  await view.getByRole('button', { name: 'Review wanted list', exact: true }).click()
  const wanted = page.getByRole('region', { name: 'Wanted list', exact: true })
  const missing = wanted.getByRole('article')
  await expect(missing).toHaveCount(1)
  await expect(missing).toContainText('Color ID 5')
  await expect(missing).toContainText('2 missing')
  await expect(wanted).not.toContainText('Color ID 7')
  await wanted.getByRole('checkbox', { name: /Confirm BrickLink match/ }).check()
  const download = page.waitForEvent('download')
  await wanted.getByRole('button', { name: 'Download wanted list' }).click()
  const xml = await readFile(await (await download).path(), 'utf8')
  const rows = await page.evaluate(text => {
    const document = new DOMParser().parseFromString(text, 'application/xml')
    return Array.from(document.querySelectorAll('INVENTORY > ITEM'), row =>
      Object.fromEntries(Array.from(row.children, field => [field.tagName, field.textContent])))
  }, xml)
  expect(rows).toEqual([{ ITEMTYPE: 'P', ITEMID: before.lines[0].catalog.itemNumber, COLOR: '5', MINQTY: '2', CONDITION: 'N' }])
})
