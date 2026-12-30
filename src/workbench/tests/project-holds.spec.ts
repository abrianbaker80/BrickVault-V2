import { randomUUID } from 'node:crypto'
import { expect, type Page, type Request } from '@playwright/test'
import { audit, fixture } from './bin-fixture'
import { test } from './trusted'

const projectsPath = '/api/v1/build-projects'
const holdPath = '/api/v1/receiving/holds'
const details = (page: Page) => page.getByRole('region', { name: 'Project details' })
const holds = (page: Page) => page.getByRole('dialog', { name: 'Build holds', exact: true })
const isPost = (request: Request, path: string) => request.method() === 'POST' && new URL(request.url()).pathname === path
const posted = (page: Page, path: string) => page.waitForResponse(response => isPost(response.request(), path))

async function plan(page: Page) {
  const f = await fixture(page)
  const project = { id: randomUUID(), name: 'Fictional hold project ' + f.a.code, priority: 5, notes: '', archived: false,
    lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: 10 }] }
  const id = await f.write('build-projects', 0, project)
  expect(id).toBe(project.id)
  await page.getByRole('link', { name: 'Build projects', exact: true }).click()
  const open = page.getByRole('button', { name: 'Open ' + project.name, exact: true })
  await open.click()
  await expect(details(page)).toContainText('10 required')
  await expect(details(page)).toContainText('8 available')
  await expect(details(page)).toContainText('2 missing')
  const manage = details(page).getByRole('button', {
    name: 'Manage holds in ' + f.a.code + ' · ' + f.paid.purchase + ' · ' + f.paid.delivery, exact: true
  })
  return { ...f, project, open, manage }
}

type HoldFixture = Awaited<ReturnType<typeof plan>>

async function reserveDraft(page: Page, f: HoldFixture) {
  await f.manage.click()
  const dialog = holds(page)
  await expect(dialog.getByRole('region', { name: 'Selected receipt position' })).toContainText(f.paid.purchase + ' · ' + f.paid.delivery)
  await dialog.getByRole('button', { name: 'Create build hold', exact: true }).click()
  const purpose = dialog.getByLabel('Build or project', { exact: true })
  if (await purpose.count()) await expect(purpose).not.toBeEditable()
  await dialog.getByLabel('Confirm physical bin code', { exact: true }).fill(f.a.code)
  await dialog.getByLabel('Quantity to reserve', { exact: true }).fill('2')
  await dialog.getByLabel('Reason', { exact: true }).fill('Reserve the two witnessed project pieces')
  return dialog.getByRole('button', { name: 'Confirm hold', exact: true })
}

function expectProjectHold(f: HoldFixture, request: Request) {
  expect(request.postDataJSON()).toMatchObject({ project: { id: f.project.id, revision: 1 }, purpose: f.project.name,
    positionId: f.position, purchaseId: f.paid.purchaseId, locationId: f.a.id, confirmedLocationCode: f.a.code, quantity: 2 })
}

async function readProject(page: Page, f: HoldFixture) {
  const response = await page.request.get(projectsPath, { headers: { ...f.headers, 'X-BrickVault-Project-Holds': '1', 'X-BrickVault-Project-Workflow': '1' } })
  expect(response.status()).toBe(200)
  const workspace = await response.json()
  expect(workspace.complete).toBe(true)
  return workspace.projects.find((row: { id: string }) => row.id === f.project.id)
}

test('reserving and releasing project pieces preserves the wanted-list shortage and protects archiving', async ({ page }) => {
  const f = await plan(page)
  const confirm = await reserveDraft(page, f)
  const original = posted(page, holdPath)
  await confirm.click()
  const held = await original
  expect(held.status()).toBe(200)
  expectProjectHold(f, held.request())
  const { entityId: holdId } = await held.json()
  const close = holds(page).getByRole('button', { name: 'Close build holds', exact: true })
  const row = holds(page).getByRole('list', { name: 'Project holds' }).getByRole('listitem').filter({ hasText: holdId })
  await expect(row).toContainText('2 held · 0 released of 2')
  const position = '/api/v1/receiving/bins/' + f.a.id + '/positions/' + f.position + '/holds?buyerDemand=true&quarantine=true'
  const oldReader = await page.request.get(position, { headers: f.headers })
  expect(oldReader.status()).toBe(200)
  expect((await oldReader.json()).holds.find((hold: { id: string }) => hold.id === holdId)).not.toHaveProperty('project')
  const currentReader = await page.request.get(position + '&projectHolds=true', { headers: f.headers })
  expect((await currentReader.json()).holds[0].project).toEqual({ id: f.project.id, revision: 1 })
  expect((await page.request.get(projectsPath, { headers: f.headers })).status()).toBe(426)
  await close.click()
  const view = details(page)
  await expect(view).toContainText('2 held for this project')
  await expect(view).toContainText('6 available')
  await expect(view).toContainText('2 missing')
  await view.getByRole('button', { name: 'Review wanted list', exact: true }).click()
  const wanted = page.getByRole('region', { name: 'Wanted list', exact: true })
  await expect(wanted).toContainText('2 missing')
  await wanted.getByRole('button', { name: 'Close list', exact: true }).click()

  const blocked = await page.request.post(projectsPath, { headers: f.headers, data: {
    ...f.project, commandId: randomUUID(), expectedRevision: 1, archived: true
  } })
  expect(blocked.status()).toBe(409)
  expect(await readProject(page, f)).toMatchObject({ revision: 1, archived: false,
    lines: [{ availableQuantity: 6, missingQuantity: 2, holds: [{ holdId, remainingQuantity: 2, credited: true }] }] })

  async function releaseOne(remaining: number) {
    await f.manage.click()
    await row.getByRole('button', { name: /^Release pieces from/ }).click()
    const quantity = holds(page).getByLabel('Quantity to release', { exact: true })
    await expect(quantity).toHaveAttribute('max', String(remaining))
    await quantity.fill('1')
    await holds(page).getByLabel('Reason', { exact: true }).fill('Return one project piece to free stock')
    if (remaining === 2) {
      expect(await holds(page).evaluate(dialog => dialog.scrollWidth <= dialog.clientWidth)).toBe(true)
      await audit(page)
    }
    const recorded = posted(page, holdPath + '/release')
    await holds(page).getByRole('button', { name: /^Confirm release/ }).click()
    const release = await recorded
    expect(release.status()).toBe(200)
    expect(release.request().postDataJSON()).toMatchObject({ purchaseId: f.paid.purchaseId, holdId, quantity: 1 })
    await close.click()
  }

  await page.setViewportSize({ width: 320, height: 800 })
  await releaseOne(2)
  await expect(view).toContainText('1 held for this project')
  await expect(view).toContainText('7 available')
  await expect(view).toContainText('2 missing')
  await releaseOne(1)
  await expect(view).toContainText('8 available')
  await expect(view).toContainText('2 missing')
  expect(await readProject(page, f)).toMatchObject({ revision: 1, archived: false,
    lines: [{ availableQuantity: 8, missingQuantity: 2, holds: [] }] })

  await view.getByRole('button', { name: 'Edit project', exact: true }).click()
  await page.getByRole('checkbox', { name: 'Archive this plan', exact: true }).check()
  const archived = posted(page, projectsPath)
  await page.getByRole('button', { name: 'Save project', exact: true }).click()
  expect((await archived).status()).toBe(200)
  await expect(view).toContainText('Archived')
  expect(await readProject(page, f)).toMatchObject({ revision: 2, archived: true })
})

test('a lost project hold reply replays exactly once after reloading Build projects', async ({ page }) => {
  const f = await plan(page)
  const confirm = await reserveDraft(page, f)
  let receipt: { commandId: string; entityId: string; correlationId: string } | undefined
  await page.route('**' + holdPath, async route => {
    const result = await route.fetch()
    try {
      expect(result.status()).toBe(200)
      receipt = await result.json()
    } finally { await result.dispose() }
    await route.abort('connectionreset')
  }, { times: 1 })
  const issued = page.waitForRequest(request => isPost(request, holdPath))
  await confirm.click()
  const sent = await issued
  expectProjectHold(f, sent)
  const pending = page.getByRole('region', { name: 'Pending confirmations' })
  await expect(pending).toContainText(sent.postDataJSON().commandId)
  expect(receipt).toBeDefined()

  await page.reload()
  await expect(pending).toContainText(receipt!.commandId)
  const replayed = posted(page, holdPath)
  await pending.getByRole('button', { name: 'Retry command', exact: true }).click()
  const replay = await replayed
  expect(replay.request().postData()).toBe(sent.postData())
  expect(replay.status()).toBe(200)
  expect(await replay.json()).toEqual(receipt)
  await expect(pending).toHaveCount(0)
  await f.open.click()
  await expect(details(page)).toContainText('2 held for this project')
  await expect(details(page)).toContainText('6 available')
  expect(await readProject(page, f)).toMatchObject({ revision: 1, lines: [{ availableQuantity: 6, missingQuantity: 2,
    holds: [{ holdId: receipt!.entityId, remainingQuantity: 2, credited: true }] }] })
})

for (const releasing of [false, true]) {
  test('an absent receipt on a size-limited retry keeps a delayed ' + (releasing ? 'release' : 'hold') + ' pending', async ({ page }) => {
    const f = await plan(page)
    const path = holdPath + (releasing ? '/release' : '')
    let confirm = await reserveDraft(page, f)
    if (releasing) {
      const created = posted(page, holdPath)
      await confirm.click()
      expect((await created).status()).toBe(200)
      const dialog = holds(page)
      await dialog.getByRole('button', { name: /^Release pieces from/ }).click()
      await dialog.getByLabel('Quantity to release').fill('1')
      await dialog.getByLabel('Reason', { exact: true }).fill('One piece still in the original bin')
      confirm = dialog.getByRole('button', { name: /^Confirm release/ })
    }
    // Keep the original request outside the service until after the receipt lookup.
    await page.route('**' + path, route => route.abort('connectionreset'), { times: 1 })
    const sent = page.waitForRequest(request => isPost(request, path))
    await confirm.click()
    const original = (await sent).postDataJSON()
    const pending = page.getByRole('region', { name: 'Pending confirmations' })
    const retry = pending.getByRole('button', { name: 'Retry command' })
    await expect(pending).toContainText(original.commandId)
    await expect(retry).toBeDisabled()
    await page.getByRole('button', { name: 'Refresh', exact: true }).click()
    await expect(retry).toBeEnabled()
    await page.route('**' + path, route => route.fulfill({ status: 413, json: {
      code: 'request_too_large', message: 'Retry rejected', correlationId: randomUUID()
    } }), { times: 1 })
    const read = page.waitForResponse(reply => reply.request().method() === 'GET' &&
      new URL(reply.url()).searchParams.get('commandId') === original.commandId)
    await retry.click()
    const missing = await read
    expect(missing.status()).toBe(404)
    expect(await missing.json()).toMatchObject({ code: 'unknown_hold_command' })
    await expect(page.getByRole('alert')).toContainText('verify the original command')
    await expect(pending).toContainText(original.commandId)
    await expect(retry).toBeDisabled()
    const late = await page.request.post(path, { headers: f.headers, data: original })
    expect(late.status()).toBe(200)
    await page.reload()
    await expect(pending).toContainText(original.commandId)
    const recovered = posted(page, path)
    await retry.click()
    expect(await (await recovered).json()).toEqual(await late.json())
    await expect(pending).toHaveCount(0)
    expect((await readProject(page, f)).lines[0]).toMatchObject({
      availableQuantity: releasing ? 7 : 6, missingQuantity: 2, holds: [{ remainingQuantity: releasing ? 1 : 2 }]
    })
  })
}
