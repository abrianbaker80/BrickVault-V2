import { expect, type Page } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { audit, fixture, purchases } from './bin-fixture'
import { test } from './trusted'

const path = '/api/v1/build-projects'
const details = (page: Page) => page.getByRole('region', { name: 'Project details' })
const required = (page: Page) => page.getByRole('spinbutton', { name: 'Required quantity' })
const save = (page: Page) => page.getByRole('button', { name: 'Save project', exact: true })
const refresh = (page: Page) => page.getByRole('button', { name: 'Refresh', exact: true }).click()
const posted = (page: Page) => page.waitForResponse(response =>
  new URL(response.url()).pathname === path && response.request().method() === 'POST')

async function draft(page: Page, f: Awaited<ReturnType<typeof fixture>>) {
  const name = 'Bridge ' + f.a.code
  const notes = 'Fictional bridge deck'
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  await expect(page).toHaveURL(/#projects$/)
  await page.getByRole('button', { name: 'New project', exact: true }).click()
  await page.getByRole('textbox', { name: 'Project name' }).fill(name)
  const priority = page.getByRole('spinbutton', { name: 'Priority' })
  await expect(priority).toHaveValue('5')
  await priority.fill('2')
  await page.getByRole('textbox', { name: 'Notes' }).fill(notes)
  await page.getByRole('searchbox', { name: 'Find catalog item' }).fill(f.item)
  await page.getByRole('button', { name: new RegExp('^Add .*' + f.item) }).click()
  await required(page).fill('10')
  return { name, notes }
}

async function saveProject(page: Page) {
  const response = posted(page)
  await save(page).click()
  const reply = await response
  expect(reply.status()).toBe(200)
  const receipt = await reply.json()
  const command = reply.request().postDataJSON()
  expect(receipt).toMatchObject({ commandId: command.commandId, entityId: expect.any(String) })
  return { receipt, command }
}

async function projectRecord(page: Page, f: Awaited<ReturnType<typeof fixture>>, id: string) {
  const response = await page.request.get(path, { headers: { 'X-Workspace-Id': f.headers['X-Workspace-Id'], 'X-BrickVault-Project-Holds': '1', 'X-BrickVault-Project-Workflow': '1' } })
  expect(response.status()).toBe(200)
  const snapshot = await response.json()
  expect(snapshot).toMatchObject({ scope: 'build-projects', complete: true, asOf: expect.any(String) })
  const matches = snapshot.projects.filter((project: { id: string }) => project.id === id)
  expect(matches).toHaveLength(1)
  return matches[0]
}

test('a saved project reopens with exact bin availability and responds to edits and new offer backing', async ({ page }) => {
  const f = await fixture(page)
  const ids = [f.paid.purchaseId, f.unknown.purchaseId]
  const before = await purchases(page, ids)
  expect(before).toHaveLength(2)
  const project = await draft(page, f)
  const priority = page.getByRole('spinbutton', { name: 'Priority' })
  await priority.fill('11')
  await expect(save(page)).toBeDisabled()
  await expect(page.getByText('Choose a priority from 1 to 10.')).toBeVisible()
  await priority.fill('1')
  await expect(save(page)).toBeEnabled()
  await priority.fill('2')
  const { command, receipt } = await saveProject(page)
  expect(command).toMatchObject({ ...project, priority: 2, archived: false, expectedRevision: 0,
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 10 }] })
  const view = details(page)
  await expect(view.getByRole('heading', { name: project.name, exact: true })).toBeVisible()
  for (const text of ['10 required', '8 available', '2 missing', f.a.code, f.b.code]) {
    await expect(view).toContainText(text)
  }
  const record = await projectRecord(page, f, receipt.entityId)
  expect(record).toMatchObject({ ...project, revision: 1, priority: 2, commandId: command.commandId,
    lines: [{ catalog: { id: f.catalogId, revision: 1 }, currentRevision: 1, quantity: 10,
      availableQuantity: 8, missingQuantity: 2 }] })
  expect(record.lines[0].bins).toHaveLength(2)
  expect(record.lines[0].bins).toEqual(expect.arrayContaining([
    expect.objectContaining({ locationId: f.a.id, code: f.a.code, availableQuantity: 6 }),
    expect.objectContaining({ locationId: f.b.id, code: f.b.code, availableQuantity: 2 })
  ]))

  await page.reload()
  await page.getByRole('button', { name: 'Open ' + project.name, exact: true }).click()
  await expect(view.getByRole('heading', { name: project.name, exact: true })).toBeVisible()
  await view.getByRole('button', { name: 'Edit project' }).click()
  await required(page).fill('9')
  const updated = await saveProject(page)
  expect(updated.command).toMatchObject({ id: receipt.entityId, expectedRevision: 1,
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 9 }] })
  expect(updated.receipt).toMatchObject({ entityId: receipt.entityId, revision: 2 })
  await expect(view).toContainText('9 required')
  await expect(view).toContainText('8 of 9 pieces covered (88%)')
  await expect(view).toContainText('1 missing')
  expect(await purchases(page, ids)).toEqual(before)

  await f.secondOffer()
  const afterOffer = await purchases(page, ids)
  await refresh(page)
  await expect(view).toContainText('6 available')
  await expect(view).toContainText('3 missing')
  expect(await purchases(page, ids)).toEqual(afterOffer)
})

test('a committed project survives a lost reply and replays the same command after reload', async ({ page }) => {
  const f = await fixture(page)
  const project = await draft(page, f)
  let committed = false
  let originalId = ''
  await page.route(url => url.pathname === path, async route => {
    if (committed || route.request().method() !== 'POST') return route.continue()
    const response = await route.fetch()
    try {
      expect(response.status()).toBe(200)
      originalId = (await response.json()).entityId
      committed = true
    } finally { await response.dispose() }
    await route.abort('connectionreset')
  })
  const sent = page.waitForRequest(request => new URL(request.url()).pathname === path && request.method() === 'POST')
  await save(page).click()
  const original = (await sent).postDataJSON()
  const pending = page.getByRole('region', { name: 'Pending confirmations' })
  await expect(pending.getByRole('button', { name: 'Retry command' })).toBeVisible()
  expect(committed).toBe(true)
  await page.reload()
  for (const [status, code] of [[413, 'request_too_large'], [409, 'command_mismatch']] as const) {
    await expect(page.getByRole('button', { name: 'Open ' + project.name, exact: true })).toBeVisible()
    await page.route('**' + path, async route => {
      expect(route.request().postDataJSON()).toEqual(original)
      await route.fulfill({ status, json: { code, message: 'Project replay check', correlationId: randomUUID() } })
    }, { times: 1 })
    const rejected = posted(page)
    await pending.getByRole('button', { name: 'Retry command' }).click()
    expect((await rejected).status()).toBe(status)
    await expect(pending).toContainText(original.commandId)
    await expect(pending.getByRole('button', { name: 'Retry command' })).toBeDisabled()
    await page.reload()
  }
  const reply = posted(page)
  await pending.getByRole('button', { name: 'Retry command' }).click()
  const replay = await reply
  expect(replay.status()).toBe(200)
  expect(replay.request().postDataJSON()).toEqual(original)
  expect(await replay.json()).toMatchObject({ commandId: original.commandId, entityId: originalId, revision: 1 })
  await expect(pending).toHaveCount(0)
  expect(await projectRecord(page, f, originalId)).toMatchObject({ name: project.name, revision: 1, commandId: original.commandId })
  await expect(page.getByRole('button', { name: 'Open ' + project.name, exact: true })).toHaveCount(1)
})

test('refresh flags the recorded catalog revision and excludes its stock after reidentification', async ({ page }) => {
  const f = await fixture(page)
  await draft(page, f)
  const { receipt } = await saveProject(page)
  await expect(details(page)).toContainText('8 available')
  await f.revise()
  await refresh(page)
  for (const text of ['Review catalog change', '10 required', '0 available', '10 missing']) {
    await expect(details(page)).toContainText(text)
  }
  expect(await projectRecord(page, f, receipt.entityId)).toMatchObject({ revision: 1,
    lines: [{ catalog: { id: f.catalogId, revision: 1 }, currentRevision: 2, availableQuantity: 0, missingQuantity: 10 }] })
  await details(page).getByRole('button', { name: 'Edit project' }).click()
  await expect(save(page)).toBeDisabled()
  await page.getByRole('checkbox', { name: 'Archive this plan' }).check()
  await required(page).fill('20')
  await expect(save(page)).toBeDisabled()
  await required(page).fill('10')
  await saveProject(page)
  await expect(details(page)).toContainText('Archived')
  expect(await projectRecord(page, f, receipt.entityId)).toMatchObject({ archived: true, revision: 2,
    lines: [{ catalog: { id: f.catalogId, revision: 1 }, currentRevision: 2, quantity: 10 }] })
  await details(page).getByRole('button', { name: 'Edit project' }).click()
  await page.getByRole('checkbox', { name: 'Archive this plan' }).uncheck()
  await expect(save(page)).toBeDisabled()
  await page.getByRole('button', { name: 'Use current revision' }).click()
  expect((await saveProject(page)).command).toMatchObject({ archived: false, expectedRevision: 2,
    lines: [{ catalogId: f.catalogId, catalogRevision: 2, quantity: 10 }] })
})

test('project priorities, missing items and archive state survive reopening at phone width', async ({ page }, info) => {
  const f = await fixture(page)
  const project = await draft(page, f)
  const { receipt } = await saveProject(page)
  const view = details(page)
  await expect(view).toContainText('2 missing')
  const alternate = project.name + ' north'
  const second = await page.request.post(path, { headers: f.headers, data: {
    commandId: randomUUID(), id: randomUUID(), expectedRevision: 0, name: alternate, priority: 10, notes: '', archived: false,
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 2 }]
  } })
  expect(second.status()).toBe(200)
  await refresh(page)
  await page.getByRole('searchbox', { name: 'Find project' }).fill(project.name)
  const queue = page.getByRole('region', { name: 'Project queue' })
  const open = queue.getByRole('button', { name: 'Open ' + project.name })
  await expect(open).toHaveCount(2)
  await expect(open.first()).toHaveAccessibleName('Open ' + alternate)
  await open.first().click()
  await expect(view).toContainText('8 available')
  await view.getByRole('checkbox', { name: 'Missing items only' }).check()
  await expect(view).toContainText('All requirements are covered')
  await open.last().click()
  await expect(view).toContainText('2 missing')
  await expect(view).toContainText('8 available')
  await audit(page)
  await page.screenshot({ path: info.outputPath('projects.png'), fullPage: true })
  await page.setViewportSize({ width: 320, height: 700 })
  await view.getByRole('button', { name: 'Edit project' }).click()
  await page.getByRole('checkbox', { name: 'Archive this plan' }).check()
  await expect(required(page)).toHaveValue('10')
  await audit(page)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({ path: info.outputPath('project-editor.png'), fullPage: true })
  const archived = await saveProject(page)
  expect(archived.command).toMatchObject({ id: receipt.entityId, archived: true, expectedRevision: 1 })
  await expect(view).toContainText('Archived')
  await page.reload()
  await page.getByRole('combobox', { name: 'Project status' }).selectOption({ label: 'Archived' })
  await queue.getByRole('button', { name: 'Open ' + project.name, exact: true }).click()
  await expect(view).toContainText('Archived')
})

test('a later project edit cannot be silently overwritten by an old draft', async ({ page }) => {
  const f = await fixture(page)
  await draft(page, f)
  const { command } = await saveProject(page)
  const view = details(page)
  await view.getByRole('button', { name: 'Edit project' }).click()
  await required(page).fill('11')
  const newer = await page.request.post(path, { headers: f.headers, data: {
    ...command, expectedRevision: 1, commandId: randomUUID(), notes: 'Inspect the deck'
  } })
  expect(newer.status()).toBe(200)
  const response = posted(page)
  await save(page).click()
  expect((await response).status()).toBe(409)
  await expect(page.getByText(/Another save changed this project/)).toBeVisible()
  await expect(save(page)).toBeDisabled()
  await expect(required(page)).toHaveValue('11')
  await page.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(view).toContainText('Inspect the deck')
  await expect(view).toContainText('10 required')
})

test('a missing catalog record keeps its project visible without contributing stock', async ({ page }) => {
  const f = await fixture(page)
  const project = await draft(page, f)
  const { receipt } = await saveProject(page)
  await expect(details(page)).toContainText('8 available')
  await page.route('**' + path, async route => {
    const response = await route.fetch()
    try {
      const snapshot = await response.json()
      const plan = snapshot.projects.find((row: { id: string }) => row.id === receipt.entityId)
      Object.assign(plan.lines[0], { currentRevision: 0, availableQuantity: 0, missingQuantity: 10, bins: [], positions: [], awaitingPutaway: [] })
      await route.fulfill({ response, json: snapshot })
    } finally { await response.dispose() }
  })
  await refresh(page)
  await expect(details(page)).toContainText('Current catalog entry unavailable')
  await expect(details(page).getByRole('link', { name: /^Put away / })).toHaveCount(0)
  await expect(details(page)).toContainText('0 available')
  await expect(details(page)).toContainText('10 missing')
  await expect(page.getByRole('button', { name: 'Open ' + project.name, exact: true })).toBeEnabled()
})

test('active projects share demand for the exact part until a competing plan is archived', async ({ page }, info) => {
  const f = await fixture(page)
  const originalPurchases = [f.paid.purchaseId, f.unknown.purchaseId]
  const before = await purchases(page, originalPurchases)
  expect(before).toHaveLength(2)
  const first = await draft(page, f)
  await required(page).fill('5')
  const { receipt } = await saveProject(page)
  const view = details(page)
  await expect(view).toContainText('5 of 5 pieces covered')

  const record = await projectRecord(page, f, receipt.entityId)
  const original = record.lines[0].catalog
  const otherColor = await f.write('catalog', 0, {
    itemType: original.itemType, itemNumber: original.itemNumber, variant: original.variant, name: original.name,
    colorState: original.colorState, colorId: 4, condition: original.condition, completeness: original.completeness,
    source: original.source, license: original.license, mapping: original.mapping
  })
  expect(otherColor).not.toBe(f.catalogId)
  const purchaseId = await f.write('receiving/purchases', 0, { reference: 'COLOR-' + f.a.code,
    source: 'Fictional supplier', currency: 'USD', orderedQuantity: 4, pendingChargeMinor: null })
  const deliveryId = await f.write('receiving/deliveries', 1, { purchaseId, reference: 'Other color', quantity: 4,
    catalogId: otherColor, itemCostMinor: null })
  await f.write('receiving/putaway', 2, { purchaseId, deliveryId, catalogId: otherColor,
    locationId: f.empty.id, confirmedLocationCode: f.empty.code, quantity: 4 })
  const otherPurchase = await purchases(page, [purchaseId])
  expect(otherPurchase).toHaveLength(1)

  const competingName = 'Tower ' + f.a.code
  const colorName = 'Station ' + f.a.code
  for (const [name, catalogId, quantity] of [[competingName, f.catalogId, 6], [colorName, otherColor, 9]] as const) {
    await f.write('build-projects', 0, { id: randomUUID(), name, priority: 10, notes: '', archived: false,
      lines: [{ catalogId, catalogRevision: 1, quantity }] })
  }
  await refresh(page)
  const shared = view.getByRole('region', { name: 'Shared requirements' })
  await expect(view).toContainText('5 of 5 pieces covered (100%)')
  await expect(shared.getByRole('listitem').first()).toContainText('Priority 10')
  await expect(shared.getByRole('listitem').last()).toContainText('Priority 2')
  for (const text of ['11 required across 2 projects', '8 available', '3 short across projects']) {
    await expect(shared).toContainText(text)
  }
  const queue = page.getByRole('region', { name: 'Project queue' })
  const search = page.getByRole('searchbox', { name: 'Find project' })
  await search.fill(f.a.code)
  const plans = queue.getByRole('button', { name: /^Open / })
  await expect(plans).toHaveCount(3)
  await expect(plans.first()).toHaveAccessibleName('Open ' + colorName)
  await expect(plans.last()).toHaveAccessibleName('Open ' + first.name)
  await queue.getByRole('combobox', { name: 'Sort projects' }).selectOption('coverage')
  await expect(plans.first()).toHaveAccessibleName('Open ' + competingName)
  await expect(plans.last()).toHaveAccessibleName('Open ' + colorName)
  await expect(plans.last()).toContainText('4 of 9 covered (44%)')
  await expect(shared.getByRole('listitem').first()).toContainText('Priority 10')
  await search.fill(first.name)
  await view.getByRole('checkbox', { name: 'Missing items only' }).check()
  await expect(shared).toContainText('3 short across projects')
  await expect(shared.getByRole('button', { name: 'Review ' + colorName, exact: true })).toHaveCount(0)
  await page.setViewportSize({ width: 320, height: 700 })
  await audit(page)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({ path: info.outputPath('shared-requirements.png'), fullPage: true })
  await shared.getByRole('button', { name: 'Review ' + competingName, exact: true }).click()
  await expect(view.getByRole('heading', { name: competingName, exact: true })).toBeVisible()
  await expect(view).toContainText('6 of 6 pieces covered')
  await expect(shared.getByRole('button', { name: 'Review ' + first.name, exact: true })).toBeVisible()
  await view.getByRole('button', { name: 'Edit project' }).click()
  await required(page).fill('3')
  await saveProject(page)
  await expect(view).toContainText('3 of 3 pieces covered')
  await expect(shared).toHaveCount(0)
  await view.getByRole('button', { name: 'Edit project' }).click()
  await required(page).fill('6')
  await saveProject(page)
  await expect(shared).toContainText('3 short across projects')

  await view.getByRole('button', { name: 'Edit project' }).click()
  await page.getByRole('checkbox', { name: 'Archive this plan' }).check()
  await saveProject(page)
  await expect(view).toContainText('Archived')
  await page.getByRole('combobox', { name: 'Project status' }).selectOption({ label: 'Active' })
  await page.getByRole('button', { name: 'Open ' + first.name, exact: true }).click()
  await expect(view.getByRole('heading', { name: first.name, exact: true })).toBeVisible()
  await expect(view).toContainText('5 of 5 pieces covered')
  await expect(view).toContainText('8 available')
  await expect(view).not.toContainText(/[1-9]\d* short across projects/)
  await expect(shared.getByRole('button', { name: 'Review ' + competingName, exact: true })).toHaveCount(0)
  expect(await purchases(page, originalPurchases)).toEqual(before)
  expect(await purchases(page, [purchaseId])).toEqual(otherPurchase)
})
