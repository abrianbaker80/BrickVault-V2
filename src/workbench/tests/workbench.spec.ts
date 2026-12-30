import { expect, firefox, type Page } from '@playwright/test'
import { test, prepareProfile } from './trusted'
import AxeBuilder from '@axe-core/playwright'
import { randomUUID } from 'node:crypto'
import { mkdtempDisposable } from 'node:fs/promises'
import { DatabaseSync } from 'node:sqlite'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import type { Workspace } from '../src/api'

const password = process.env.BV_OWNER_PASSWORD!
const prefix = () => randomUUID().slice(0, 8)
async function signIn(page: Page, value = password) {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Operator sign-in' })).toBeVisible()
  const field = page.getByLabel('Password')
  await expect(field).toBeVisible()
  await field.fill(value).catch(() => { throw new Error('Could not fill the operator password field.') })
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
}
async function connected(page: Page) {
  await expect(page.getByText('Connected', { exact: true })).toBeVisible()
}
async function snapshot(page: Page): Promise<Workspace> {
  const response = await page.request.get('/api/v1/workspace')
  expect(response.status()).toBe(200)
  return response.json()
}
async function openLocation(page: Page, code: string, name: string) {
  await page.getByRole('link', { name: 'Locations' }).click()
  await fillLocation(page, code, name)
}
async function fillLocation(page: Page, code: string, name: string) {
  await page.getByRole('button', { name: 'New location' }).click()
  await page.getByLabel('Location code').fill(code)
  await page.getByLabel('Name', { exact: true }).fill(name)
}
async function noOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
}
async function accessibility(page: Page) {
  const issues = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21aa']).analyze()
  expect(issues.violations.map(v => ({ id: v.id, nodes: v.nodes.map(n => n.target) }))).toEqual([])
}

test('private sign-in denies wrong credentials and anonymous reference writes', async ({ page, baseURL }) => {
  const code = 'DENIED-' + prefix()
  await signIn(page, 'invalid-' + randomUUID())
  await expect(page.getByRole('alert')).toContainText('Sign-in failed')
  await expect(page.getByRole('button', { name: 'New catalog item' })).toHaveCount(0)
  expect((await page.request.get('/api/v1/workspace')).status()).toBe(401)
  const write = await page.request.post('/api/v1/locations', {
    headers: { Origin: baseURL! },
    data: { commandId: randomUUID(), expectedRevision: 0, code, name: 'Denied reference' }
  })
  expect(write.status()).toBe(401)
  await signIn(page)
  await connected(page)
  expect((await snapshot(page)).locations.some(row => row.code === code)).toBe(false)
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByLabel('Password')).toBeVisible()
  expect((await page.request.get('/api/v1/workspace')).status()).toBe(401)
})

test('two independent sessions see reference values, source rights, audit and a worker diagnostic', async ({ page, browser, baseURL }, info) => {
  const other = await browser.newContext({ baseURL })
  try {
    const reader = await other.newPage()
    await signIn(page)
    await connected(page)
    await reader.goto('/')
    await expect(reader.getByLabel('Password')).toBeVisible()
    await signIn(reader)
    await connected(reader)
    const key = prefix()
    const number = '0007-' + key
    const name = 'Test tile ' + key
    await page.getByRole('button', { name: 'New catalog item' }).click()
    await page.getByLabel('Item number').fill(number)
    await page.getByLabel('Name', { exact: true }).fill(name)
    await page.getByLabel('Variant (optional)').fill('A')
    await page.getByLabel('Color state').selectOption('known')
    await page.getByLabel('Color ID').fill('0')
    await page.getByLabel('Condition').selectOption('used')
    await page.getByLabel('Catalog source').fill('Fictional operator observation')
    await page.getByLabel('Catalog mapping').selectOption('ambiguous')
    await page.getByRole('button', { name: 'Save catalog item' }).click()
    await expect(page.getByText('Saved ' + name + ' · revision 1.')).toBeVisible()
    await reader.getByRole('button', { name: 'Refresh' }).click()
    await reader.getByRole('searchbox').fill(number)
    const item = reader.getByRole('button', { name: 'Inspect ' + name, exact: true })
    await item.click()
    const details = reader.getByRole('complementary', { name })
    for (const value of [number, 'ID 0', 'Ambiguous', 'Blocked', 'Fictional operator observation'])
      await expect(details.getByText(value, { exact: true })).toBeVisible()
    await reader.screenshot({ path: info.outputPath('catalog-inspector.png') })
    await reader.keyboard.press('Escape')
    await expect(item).toBeFocused()
    const locationName = 'Fictional shelf ' + key
    await openLocation(page, 'TEST-' + key, locationName)
    await page.getByRole('button', { name: 'Save location' }).click()
    await expect(page.getByText('Saved ' + locationName + ' · revision 1.')).toBeVisible()
    await reader.reload()
    await reader.getByRole('link', { name: 'Locations' }).click()
    await reader.getByRole('button', { name: 'Inspect ' + locationName, exact: true }).click()
    await expect(reader.getByRole('complementary', { name: locationName })).toContainText(('test-' + key).toUpperCase())
    await reader.keyboard.press('Escape')
    await reader.getByRole('link', { name: 'Activity' }).click()
    await reader.getByRole('button', { name: 'Inspect command for ' + locationName + ' revision 1', exact: true }).click()
    await expect(reader.getByText('Command ID', { exact: true })).toBeVisible()
    await expect(reader.getByRole('region', { name: 'Worker' })).toContainText('Last heartbeat')
    const stored = await snapshot(reader)
    const location = stored.locations.find(r => r.name === locationName)!
    const audit = stored.audit.filter(row => row.entityId === location.id)
    expect(audit).toHaveLength(1)
    await expect(page.getByRole('status').filter({ hasText: 'Saved ' + locationName })).toContainText(audit[0].correlationId)
    await expect(reader.getByLabel('Correlation ID')).toHaveValue(audit[0].correlationId)
    await expect(reader.getByRole('region', { name: 'Command diagnostic' })).toContainText(audit[0].commandId)
    await reader.getByLabel('Correlation ID').fill(randomUUID())
    await reader.getByRole('button', { name: 'Look up command' }).click()
    await expect(reader.getByRole('alert')).toContainText('Reference')
    await page.getByRole('button', { name: 'Sign out' }).click()
    await expect(page.getByLabel('Password')).toBeVisible()
    await reader.getByRole('button', { name: 'Refresh' }).click()
    await connected(reader)
  } finally { await other.close() }
})

test('a committed command with a lost response survives reload and replays exactly once', async ({ page, context }) => {
  await signIn(page)
  await connected(page)
  const key = prefix()
  const name = 'Recovery shelf ' + key
  await openLocation(page, 'RETRY-' + key, name)
  let firstBody = ''
  await page.route('**/api/v1/locations', async route => {
    firstBody = route.request().postData()!
    const committed = await route.fetch()
    expect(committed.ok()).toBe(true)
    await committed.dispose()
    await route.abort('connectionreset')
  }, { times: 1 })
  await page.getByRole('button', { name: 'Save location' }).click()
  const id: string = JSON.parse(firstBody || '{}').commandId ||
    await page.getByRole('region', { name: 'Pending confirmations' }).locator('small').innerText()
  const recovery = page.getByRole('region', { name: 'Pending confirmations' })
  await expect(recovery).toContainText(id)
  await expect(page.getByText('Disconnected', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'New location' })).toBeDisabled()
  expect(await page.evaluate(() => Object.entries(localStorage).filter(([k]) => k.startsWith('brickvault.')).every(([,v]) =>
    !/csrf|password|authorization|cookie/i.test(v)))).toBe(true)
  await page.reload()
  await expect(recovery).toContainText(id)
  await connected(page)
  await expect(page.getByRole('button', { name: 'New location' })).toBeDisabled()
  const replay = page.waitForRequest(req => req.url().endsWith('/api/v1/locations') && req.method() === 'POST')
  await recovery.getByRole('button', { name: 'Retry command' }).click()
  expect((await replay).postData()).toBe(firstBody)
  await expect(page.getByText('Saved ' + name + ' · revision 1.')).toBeVisible()
  await expect(recovery).toHaveCount(0)
  const result = await snapshot(page)
  expect(result.locations.filter(row => row.name === name)).toHaveLength(1)
  expect(result.audit.filter(row => row.commandId === id)).toHaveLength(1)
  expect(await page.evaluate(() => Object.keys(localStorage).filter(k => k.startsWith('brickvault.')))).toHaveLength(0)
  await context.setOffline(true)
  await expect(page.getByText('Disconnected', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'New location' })).toBeDisabled()
  const origin = new URL(page.url()).origin
  const reconnectRead = page.waitForRequest(request => {
    const url = new URL(request.url())
    return request.method() === 'GET' && url.origin === origin && url.pathname === '/api/v1/workspace'
  })
  await context.setOffline(false)
  const response = await (await reconnectRead).response()
  expect(response?.status()).toBe(200)
  await expect(page.locator('.read-state')).toHaveText('Connected')
  await expect(page.getByRole('button', { name: 'New location' })).toBeEnabled()
})

test('320px register and dialogs support keyboard navigation and accessible controls', async ({ page }, info) => {
  await page.setViewportSize({ width: 320, height: 680 })
  await signIn(page)
  await connected(page)
  await test.step('Check the catalog and focus its search box', async () => {
    await noOverflow(page)
    await accessibility(page)
    await page.keyboard.press('/')
    await expect(page.getByRole('searchbox')).toBeFocused()
  })
  await test.step('Open, audit and dismiss the catalog form with the keyboard', async () => {
    const add = page.getByRole('button', { name: 'New catalog item' })
    await add.focus()
    await page.keyboard.press('Enter')
    await expect(page.getByLabel('Item number')).toBeFocused()
    await noOverflow(page)
    await accessibility(page)
    await page.screenshot({ path: info.outputPath('catalog-mobile-form.png') })
    await page.keyboard.press('Escape')
    await expect(add).toBeFocused()
  })
  await test.step('Audit the loaded Activity view', async () => {
    const auditRead = page.waitForResponse(response => {
      const url = new URL(response.url())
      return url.pathname === '/api/v1/workspace' && url.searchParams.get('audit') === 'all'
    })
    await page.getByRole('link', { name: 'Activity' }).click()
    const response = await auditRead
    expect(response.status()).toBe(200)
    const snapshot: Workspace = await response.json()
    await expect(page.locator('#audit-title + .count')).toHaveText(snapshot.audit.length+' events')
    await expect(page.getByRole('listitem')).toHaveCount(Math.min(snapshot.audit.length,25))
    await connected(page)
    await noOverflow(page)
    await accessibility(page)
  })
})

test('Activity history pages retain their command after a newer write and open the original diagnostic', async ({page}) => {
  await page.setViewportSize({width:320,height:680})
  await signIn(page)
  await connected(page)
  const {workspaceId,csrfToken}=await (await page.request.get('/api/v1/session')).json()
  const headers={Origin:new URL(page.url()).origin,'X-Workspace-Id':workspaceId,'X-CSRF-Token':csrfToken}
  const code='AUDIT-'+prefix()
  let locationId: string|undefined
  async function save(revision:number){
    const commandId=randomUUID()
    const response=await page.request.post('/api/v1/locations',{headers,data:{id:locationId,commandId,
      expectedRevision:revision-1,code,name:code+' revision '+revision}})
    expect(response.status()).toBe(200)
    locationId=(await response.json()).entityId
    return commandId
  }
  const purchaseCommand=randomUUID()
  const purchase=await page.request.post('/api/v1/receiving/purchases',{headers,data:{
    commandId:purchaseCommand,expectedRevision:0,reference:code,source:'Fictional audit fixture',
    currency:'USD',orderedQuantity:1,pendingChargeMinor:null
  }})
  expect(purchase.status()).toBe(200)
  const first=await save(1)
  for(let rev=2;rev<=28;rev++)await save(rev)
  const referenceRead=page.waitForResponse(r=>r.url().endsWith('/api/v1/workspace'))
  await page.getByRole('button',{name:'Refresh',exact:true}).click()
  const references=((await (await referenceRead).json()) as Workspace).audit
  expect(references.length).toBeGreaterThan(25)
  expect(references.some(row=>row.commandId===purchaseCommand)).toBe(false)
  await connected(page)
  const history=page.getByRole('region',{name:'Audit history',exact:true})
  const nav=history.getByRole('navigation',{name:'Audit history pages'})
  async function duringHistoryRead(open:()=>Promise<void>, inspect:()=>Promise<void>){
    let arrived!:()=>void, release!:()=>void
    const held=new Promise<void>(resolve=>{arrived=resolve})
    const resume=new Promise<void>(resolve=>{release=resolve})
    const path='**/api/v1/workspace?audit=all'
    await page.route(path,async route=>{
      const response=await route.fetch()
      arrived()
      try {await resume;await route.fulfill({response})} finally {await response.dispose()}
    },{times:1})
    const completed=page.waitForResponse(r=>r.url().endsWith('/api/v1/workspace?audit=all'))
    try {await open();await held;await inspect()} finally {release();await completed}
    await connected(page)
  }
  await duringHistoryRead(()=>page.getByRole('link',{name:'Activity'}).click(),async()=>{
    await expect(page.locator('.read-state')).toHaveText('Loading')
    expect(await nav.count()).toBe(0)
    await expect(page.getByText('Loading audit history…',{exact:true})).toBeVisible()
  })
  await expect(history.getByRole('listitem')).toHaveCount(25)
  expect(await history.locator('.count').innerText()).not.toBe(references.length+' events')
  // Paging a verified read is local, even while its replacement is in flight.
  await duringHistoryRead(()=>page.getByRole('button',{name:'Refresh',exact:true}).click(),async()=>{
    const older=nav.getByRole('button',{name:'Older commands'})
    await expect(older).toBeEnabled()
    await older.press('Enter')
    await expect(history.getByRole('heading')).toBeFocused()
  })
  await expect(history.getByRole('heading')).toBeFocused()
  const inspect=(revision:number)=>history.getByRole('button',{name:'Inspect command for '+code+' revision '+revision+' revision 1',exact:true})
  await inspect(28).press('Enter')
  const diagnostic=page.getByRole('region',{name:'Command diagnostic',exact:true})
  await expect(diagnostic.getByText('Command ID',{exact:true}).locator('+ dd')).toHaveText(first)
  const top=history.getByRole('listitem').first().getByRole('button')
  const originalLabel=await top.getAttribute('aria-label')
  async function refreshInBackground(){
    const refreshed=page.waitForResponse(r=>r.url().includes('/api/v1/workspace?audit=all'))
    await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')))
    await refreshed
  }
  await save(29)
  await refreshInBackground()
  await expect(inspect(29)).toBeFocused()
  await expect(top).toHaveAttribute('aria-label',originalLabel!.replace(code+' revision 28',code+' revision 29'))
  await expect(diagnostic.getByText('Command ID',{exact:true}).locator('+ dd')).toHaveText(first)
  async function turn(direction:'Older'|'Newer'){
    await nav.getByRole('button',{name:direction+' commands'}).press('Enter')
    await expect(history.getByRole('heading')).toBeFocused()
  }
  async function expectRange(latest:number,high:number,low:number){
    const buttons=page.locator('.audit > li > button')
    await expect(buttons).toHaveCount(high-low+1)
    const labels=await buttons.evaluateAll(nodes=>nodes.map(node=>node.getAttribute('aria-label')))
    expect(labels).toEqual(Array.from({length:high-low+1},(_,index)=>'Inspect command for '+code+' revision '+latest+' revision '+(high-index)))
  }
  await turn('Newer');await expectRange(29,28,4)
  await turn('Older');await expect(top).toHaveAttribute('aria-label','Inspect command for '+code+' revision 29 revision 3')
  for(let revision=30;revision<=55;revision++)await save(revision)
  await refreshInBackground()
  await expect(top).toHaveAttribute('aria-label','Inspect command for '+code+' revision 55 revision 3')
  await turn('Newer');await expectRange(55,28,4)
  await turn('Newer');await expectRange(55,53,29)
  await turn('Newer');await expectRange(55,55,54)
  await expect(nav.getByRole('button',{name:'Newer commands'})).toBeDisabled()
  await turn('Older');await expectRange(55,53,29)
  await turn('Older');await expectRange(55,28,4)
  await turn('Older');await expect(inspect(55)).toBeVisible()
  await expect(diagnostic.getByText('Command ID',{exact:true}).locator('+ dd')).toHaveText(first)
  await noOverflow(page)
})

test('a delayed initial read and a lost service connection cannot appear as a confirmed zero', async ({ page }) => {
  let release: () => void = () => {}
  const gate = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/v1/workspace', async route => {
    await gate
    await route.continue()
  }, { times: 1 })
  await signIn(page)
  await expect(page.getByText('Loading workspace…')).toBeVisible()
  await expect(page.getByRole('region', { name: 'Catalog register' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'New catalog item' })).toBeDisabled()
  release()
  await connected(page)
  await page.route('**/api/v1/workspace', route => route.abort('connectionrefused'), { times: 1 })
  // The browser still reports online when only the private service goes away.
  await expect(page.getByText('Disconnected', { exact: true })).toBeVisible({ timeout: 22000 })
  await expect(page.getByRole('alert')).toContainText('could not be reached')
  await expect(page.getByRole('button', { name: 'New catalog item' })).toBeDisabled()
  await expect(page.getByText(/Last read /)).toBeVisible()
  await page.getByRole('button', { name: 'Refresh' }).click()
  await connected(page)
})

test('the Workbench reflows at native 150 percent Firefox zoom', async ({ baseURL }, info) => {
  await using scratch = await mkdtempDisposable(join(tmpdir(), 'brickvault-workbench-zoom-'))
  const profile = join(scratch.path, 'profile')
  prepareProfile(profile)
  const options = { baseURL, viewport: null, args: ['--width=1280', '--height=720'] }
  const regular = await firefox.launchPersistentContext(profile, options)
  let initialWidth: number
  try {
    const page = regular.pages()[0]
    await signIn(page)
    await connected(page)
    initialWidth = await page.evaluate(() => innerWidth * devicePixelRatio)
    await page.screenshot({ path: info.outputPath('catalog-desktop.png') })
  } finally { await regular.close() }

  // Set Firefox's persisted default full-page zoom in this disposable, closed profile.
  // Firefox creates the preference database and applies its normal renderer zoom on restart.
  const prefs = new DatabaseSync(join(profile, 'content-prefs.sqlite'))
  try {
    const id = prefs.prepare('INSERT INTO settings(name) VALUES(?)').run('browser.content.full-zoom').lastInsertRowid
    prefs.prepare('INSERT INTO prefs(groupID,settingID,value,timestamp) VALUES(NULL,?,1.5,unixepoch())').run(id)
  } finally { prefs.close() }
  const zoomed = await firefox.launchPersistentContext(profile, options)
  try {
    const page = zoomed.pages()[0]
    await page.goto('/')
    await connected(page)
    await page.waitForFunction(() => devicePixelRatio >= 1.49 && innerWidth < 930)
    await noOverflow(page)
    const geometry = await page.evaluate(() => ({ cssWidth: innerWidth, ratio: devicePixelRatio }))
    expect(Math.abs(geometry.cssWidth * geometry.ratio - initialWidth)).toBeLessThan(4)
    const image = await page.screenshot({ path: info.outputPath('catalog-150pct.png'), scale: 'css' })
    expect(image.readUInt32BE(16)).toBe(geometry.cssWidth)
    const add = page.getByRole('button', { name: 'New catalog item' })
    expect(await add.evaluate(el => {
      const box = el.getBoundingClientRect()
      return el.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2))
    })).toBe(true)
    await add.focus()
    await page.keyboard.press('Enter')
    await expect(page.getByLabel('Item number')).toBeFocused()
    await page.keyboard.press('Escape')
    await expect(page.getByRole('button', { name: 'New catalog item' })).toBeFocused()
  } finally { await zoomed.close() }
})

test('a clean Firefox profile rejects the private certificate', async ({ baseURL }) => {
  const clean = await firefox.launch()
  try {
    const page = await clean.newPage()
    await expect(page.goto(baseURL!)).rejects.toThrow(/SEC_ERROR_UNKNOWN_ISSUER|MOZILLA_PKIX_ERROR_SELF_SIGNED_CERT/)
  } finally { await clean.close() }
})

test('another workspace and unbound legacy commands remain held without dispatch', async ({ page }) => {
  await signIn(page)
  await connected(page)
  const foreign = randomUUID()
  const oldId = randomUUID()
  const foreignId = randomUUID()
  await page.evaluate(({ foreign, oldId, foreignId }) => {
    const body = { commandId: foreignId, expectedRevision: 0, code: 'FOREIGN', name: 'Other workspace record' }
    localStorage.setItem('brickvault.v2.pending.' + foreign + '.' + foreignId,
      JSON.stringify({ workspaceId: foreign, kind: 'location', body }))
    localStorage.setItem('brickvault.v1.pending.' + oldId,
      JSON.stringify({ kind: 'location', body: { ...body, commandId: oldId } }))
  }, { foreign, oldId, foreignId })
  let writes = 0
  page.on('request', req => { if (req.method() === 'POST') ++writes })
  await page.reload()
  await connected(page)
  const held = page.getByRole('region', { name: 'Held commands' })
  for (const id of [foreign, oldId, foreignId]) await expect(held).toContainText(id)
  await expect(page.getByRole('button', { name: 'Retry command' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'New catalog item' })).toBeEnabled()
  expect(writes).toBe(0)
})

test('a lineage change after session read fences the pending command at the server', async ({ page }) => {
  await signIn(page)
  await connected(page)
  const prior = randomUUID()
  const key = prefix()
  const name = 'Fenced shelf ' + key
  // Enter the register before simulating the switch. Navigation now refreshes the session.
  await page.getByRole('link', { name: 'Locations' }).click()
  await expect(page.getByRole('button', { name: 'New location' })).toBeEnabled()
  // A session from the previous lineage is still on screen as the endpoint switches databases.
  await page.route('**/api/v1/session', async route => {
    const response = await route.fetch()
    await route.fulfill({ response, json: { ...await response.json(), workspaceId: prior } })
  }, { times: 1 })
  await page.reload()
  await connected(page)
  await fillLocation(page, 'FENCE-' + key, name)
  const post = page.waitForResponse(response => response.url().endsWith('/api/v1/locations'))
  await page.getByRole('button', { name: 'Save location' }).click()
  const rejected = await post
  expect(rejected.status()).toBe(409)
  expect((await rejected.json()).code).toBe('workspace_mismatch')
  expect(await rejected.request().headerValue('X-Workspace-Id')).toBe(prior)
  await expect(page.getByRole('region', { name: 'Held commands' })).toContainText(prior)
  await expect(page.getByRole('button', { name: 'Retry command' })).toHaveCount(0)
  const current = await snapshot(page)
  expect(current.locations.some(row => row.name === name)).toBe(false)
  expect(current.audit.some(row => row.commandId === rejected.request().postDataJSON().commandId)).toBe(false)
})
