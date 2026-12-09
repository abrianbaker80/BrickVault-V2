import { expect, type Page } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { audit, fixture, signIn } from './bin-fixture'
import { test } from './trusted'

async function prepareListing(page: Page) {
  const f = await fixture(page)
  const catalogId = await f.write('catalog', 0, {itemType:'set',itemNumber:'TRAIN-' + f.a.code,variant:null,
    name:'Fictional train',colorState:'not-applicable',colorId:null,condition:'used',completeness:'complete',
    source:'Publication qualification',license:'operator-owned',mapping:'confirmed'})
  const setContents = {includesBox:true,includesInstructions:true}
  const purchaseId = await f.write('receiving/purchases',0,{reference:'TRAIN-' + f.a.code,source:'Fictional supplier',
    currency:'USD',orderedQuantity:2,pendingChargeMinor:null})
  const deliveryId = await f.write('receiving/deliveries',1,{purchaseId,catalogId,quantity:2,itemCostMinor:1500,
    reference:'Inspected trains',setContents})
  const placementId = await f.write('receiving/putaway',2,{purchaseId,catalogId,deliveryId,locationId:f.a.id,
    confirmedLocationCode:f.a.code,quantity:2,setContents})
  const offer = await f.write('receiving/offers',3,{purchaseId,catalogId,currency:'USD',unitPriceMinor:1950,setContents,
    backing:[{placementId,quantity:2}]})
  await page.goto('/#receiving/' + purchaseId)
  await page.getByRole('link', {name:'Manage simulator listing'}).first().click()
  await expect(page.getByRole('heading', {name:'Manage simulator listing',exact:true})).toBeVisible()
  const editor = page.getByRole('region', {name:'Prepare a listing change'})
  await editor.getByLabel('Listing action').selectOption('create')
  await editor.getByLabel('Starting quantity').fill('1')
  await editor.getByLabel('Buyer-visible description').fill('Original box and printed instructions included')
  await editor.getByLabel('Reason', {exact:true}).fill('List one inspected training set')
  await editor.getByRole('button', {name:'Review listing request'}).click()
  await expect(editor.getByRole('button', {name:'Confirm listing request'})).toBeEnabled()
  return { editor, offer }
}

test('queues one listing from its offer, then follows its confirmed wire receipt', async ({ page }, testInfo) => {
  const { editor, offer } = await prepareListing(page)
  const attempts: { command: string; workspace: string }[] = []
  const opaqueFailures = [400, 403, 404, 409, 422]
  await page.route(url => url.pathname === '/api/v1/marketplace/publication/intents', async route => {
    const request = route.request()
    const workspace = request.headers()['x-workspace-id']
    attempts.push({ command: request.postDataJSON().commandId, workspace })
    if (attempts.length === 1) {
      const accepted = await route.fetch()
      try { expect(accepted.ok()).toBeTruthy() } finally { await accepted.dispose() }
      await route.abort()
    } else if (attempts.length === 2) {
      const wrong = await route.fetch({ headers: { ...request.headers(), 'x-workspace-id': randomUUID() } })
      try {
        expect(wrong.status()).toBe(409)
        expect((await wrong.json()).code).toBe('workspace_mismatch')
        await route.fulfill({ response: wrong })
      } finally { await wrong.dispose() }
    } else if (attempts.length === 3) {
      const invalid = await route.fetch({ headers: { ...request.headers(), 'x-csrf-token': randomUUID() } })
      try {
        expect(invalid.status()).toBe(403)
        expect((await invalid.json()).code).toBe('csrf_denied')
        await route.fulfill({ response: invalid })
      } finally { await invalid.dispose() }
    } else if (attempts.length <= 3 + opaqueFailures.length) {
      await route.fulfill({ status: opaqueFailures[attempts.length - 4], json: {} })
    } else {
      await route.continue()
    }
  })
  await editor.getByRole('button', {name:'Confirm listing request'}).click()
  const retry = page.getByRole('button', { name: 'Retry the saved request' })
  await expect(retry).toBeEnabled()
  for (let i = 0; i < 2 + opaqueFailures.length; i++) {
    const reply = page.waitForResponse(r => r.url().endsWith('/publication/intents'))
    await retry.click()
    await reply
    await expect(retry).toBeEnabled()
  }
  await retry.click()
  await expect(retry).toHaveCount(0)
  expect(attempts).toHaveLength(4 + opaqueFailures.length)
  expect(attempts.every(item => item.command === attempts[0].command && item.workspace === attempts[0].workspace)).toBeTruthy()
  const journal = page.getByRole('region', {name:'Publication journal'})
  await expect(journal.locator('article')).toHaveCount(1)
  await expect(async () => {
    await page.getByRole('button', {name:'Refresh', exact:true}).click()
    await expect(journal.locator('article').getByText('Confirmed', {exact:true})).toBeVisible({timeout:2000})
  }).toPass({timeout:35000,intervals:[1000,1500]})
  await journal.locator('summary').click()
  await expect(journal).toContainText('Store attempt')
  await expect(journal).toContainText('Affected lots')
  await expect(journal).toContainText('Original box and printed instructions included')
  await audit(page)
  await page.screenshot({path:testInfo.outputPath('listing-request-desktop.png'),fullPage:true})
  await page.setViewportSize({width:320,height:760})
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
  await page.screenshot({path:testInfo.outputPath('listing-request-mobile.png'),fullPage:true})
  await journal.getByRole('link', { name: 'Open request ' + attempts[0].command }).click()
  const selected = page.getByRole('region', { name: 'Selected listing request' })
  await expect(selected.getByText('Confirmed', { exact: true })).toBeVisible()
  await page.reload()
  await expect(selected.locator('article')).toHaveCount(1)
  await selected.locator('summary').click()
  await expect(selected).toContainText('Store attempt')
  const scopedPaths = ['/api/v1/marketplace/publication', '/api/v1/marketplace/publication/preview?offerId=' + offer,
    '/api/v1/marketplace/publication/' + attempts[0].command]
  for (const path of scopedPaths) {
    const legacy = await page.request.get(path)
    expect(legacy.status()).toBe(200)
    const matching = await page.request.get(path, { headers: { 'X-Workspace-Id': attempts[0].workspace } })
    expect(matching.status()).toBe(200)
    const wrong = await page.request.get(path, { headers: { 'X-Workspace-Id': randomUUID() } })
    expect(wrong.status()).toBe(409)
    expect((await wrong.json()).code).toBe('workspace_mismatch')
  }
})

test('retains an earlier ambiguous command when its authority is stale and the journal lacks its receipt', async ({ page }) => {
  const { editor } = await prepareListing(page)
  const posted: string[] = []
  await page.route(url => url.pathname === '/api/v1/marketplace/publication/intents', async route => {
    const input = route.request().postDataJSON()
    posted.push(input.commandId)
    if (posted.length === 1) { await route.abort(); return }
    // Exercise the actual API rejection and scoped receipt query for an authority from an earlier generation.
    const rejected = await route.fetch({ postData: { ...input, token: 'obsolete-publication-authority' } })
    try {
      expect(rejected.status()).toBe(409)
      expect((await rejected.json()).code).toBe('publication_stale')
      await route.fulfill({ response: rejected })
    } finally { await rejected.dispose() }
  })
  await editor.getByRole('button', { name: 'Confirm listing request' }).click()
  const retry = page.getByRole('button', { name: 'Retry the saved request' })
  await expect(retry).toBeEnabled()
  await retry.click()
  const guidance = page.getByText('The current journal has no receipt for this saved request.', { exact: false })
  await expect(guidance).toBeVisible()
  await page.getByText('Saved request details', { exact: true }).click()
  await expect(page.getByText('Original box and printed instructions included', { exact: true })).toBeVisible()
  expect(posted).toEqual([posted[0], posted[0]])
  await expect(page.getByRole('link', { name: 'Open simulator inventory reconciliation' })).toHaveAttribute('href', '#observations/reconciliation')
  await expect(retry).toHaveCount(0)
  await page.reload()
  await expect(guidance).toBeVisible()
  await expect(page.getByText('Confirmation is pending for command ' + posted[0] + '.')).toBeVisible()
  await page.getByRole('button', { name: 'Check the journal again' }).click()
  await expect(retry).toHaveCount(0)
  await editor.getByLabel('Listing action').selectOption('create')
  await expect(editor.getByRole('button', { name: 'Review listing request' })).toBeDisabled()
  expect(posted).toHaveLength(2)

  const pendingText = (command: string) => 'Confirmation is pending for command ' + command + '.'
  const url = page.url()
  const context = page.context()
  const legacyTab = await context.newPage()
  await legacyTab.goto('/#catalog')
  const { workspaceId } = await (await legacyTab.request.get('/api/v1/session')).json()
  const profileKey = 'brickvault.v2.publication.pending.' + workspaceId + '.' + posted[0]
  const oldCommand = randomUUID()
  const savedScope = await legacyTab.evaluate(({ profileKey, oldCommand, workspaceId }) => {
    const retained = JSON.parse(localStorage.getItem(profileKey)!)
    const scope = retained.scope
    sessionStorage.setItem('brickvault.v2.publication.' + workspaceId + '.' + scope,
      JSON.stringify({ body: { ...retained.body, commandId: oldCommand, reason: 'Independent legacy tab request' } }))
    return scope as string
  }, { profileKey, oldCommand, workspaceId })
  // Reload outside Publication to prove the tab record migrates at authenticated startup.
  await legacyTab.reload()
  const inheritedKey = 'brickvault.v2.publication.pending.' + workspaceId + '.' + oldCommand
  await expect.poll(() => legacyTab.evaluate(key => localStorage.getItem(key) !== null, inheritedKey)).toBeTruthy()
  expect(await legacyTab.evaluate(key => sessionStorage.getItem(key),
    'brickvault.v2.publication.' + workspaceId + '.' + savedScope)).toBeNull()
  await expect(page.getByText(pendingText(oldCommand))).toBeVisible()

  const freshTab = await context.newPage()
  await page.close()
  await legacyTab.close()
  await freshTab.goto(url)
  await expect(freshTab.getByText(pendingText(posted[0]))).toBeVisible()
  await expect(freshTab.getByText(pendingText(oldCommand))).toBeVisible()
  await expect(freshTab.getByText('The current journal has no receipt for this saved request.', { exact: false })).toBeVisible()
  await expect(freshTab.getByRole('button', { name: 'Retry the saved request' })).toHaveCount(1)
  expect(await freshTab.evaluate(() => Object.keys(sessionStorage).filter(key => key.startsWith('brickvault.v2.publication.')))).toEqual([])
})

test('settles an absent issuer command after reviewing fresh inventory and recovers a lost closure reply', async ({ page }) => {
  const previewRoute = (url: URL) => url.pathname === '/api/v1/marketplace/publication/preview'
  await page.route(previewRoute, async route => {
    const response = await route.fetch()
    try {
      const preview = await response.json()
      await route.fulfill({ response, json: { ...preview, token: 'a'.repeat(64) } })
    } finally { await response.dispose() }
  })
  const { editor } = await prepareListing(page)
  const offerUrl = page.url()
  const publisher = (url: URL) => url.pathname === '/api/v1/marketplace/publication/intents'
  const issued: string[] = []
  await page.route(publisher, async route => {
    issued.push(route.request().postDataJSON().commandId)
    if (issued.length === 1) await route.abort()
    else await route.continue()
  })
  await editor.getByRole('button', { name: 'Confirm listing request' }).click()
  await page.getByRole('button', { name: 'Retry the saved request' }).click()
  await expect(page.getByText('The current journal has no receipt for this saved request.', { exact: false })).toBeVisible()
  expect(issued).toEqual([issued[0], issued[0]])

  await page.getByRole('link', { name: 'Open simulator inventory reconciliation' }).click()
  await page.getByRole('button', { name: 'Request all scopes' }).click()
  await expect(page).toHaveURL(/#observations\/reconciliation\/[a-f0-9-]{36}$/)
  const read = page.getByRole('region', { name: 'Selected request' })
  await expect(read.getByText('All scopes · Complete', { exact: true })).toBeVisible({ timeout: 15_000 })
  const reconciliationId = new URL(page.url()).hash.split('/').at(-1)
  await page.goto(offerUrl)
  const link = page.getByRole('link', { name: 'Review the qualifying inventory evidence' })
  await expect(link).toHaveAttribute('href', '#observations/reconciliation/' + reconciliationId)

  const path = '/api/v1/marketplace/publication/issuer-closures/' + issued[0]
  await page.route(url => url.pathname === path, async route => {
    if (route.request().method() !== 'POST') { await route.continue(); return }
    const response = await route.fetch()
    try {
      expect(response.status()).toBe(200)
      expect((await response.json()).externalOutcome).toBe('unknown')
    } finally { await response.dispose() }
    await route.abort()
  })
  await page.getByRole('textbox', { name: 'Reason for closing after inventory review' }).fill('Reviewed available and reserved simulator inventory after restore')
  await page.getByRole('button', { name: 'Close saved command without attributing a store change' }).click()
  await expect(page.getByText('Confirmation is pending for command ' + issued[0] + '.')).toBeVisible()
  await expect(page.getByRole('alert')).toBeVisible()

  await page.unroute(previewRoute)
  await page.getByRole('button', { name: 'Check the journal again' }).click()
  await expect(page.getByText('Issuer command ' + issued[0] + ' was closed. Its store outcome remains unknown.')).toBeVisible()
  await expect(page.getByText('Confirmation is pending for command ' + issued[0] + '.')).toHaveCount(0)
  await editor.getByLabel('Listing action').selectOption('create')
  await editor.getByLabel('Starting quantity').fill('1')
  await editor.getByLabel('Buyer-visible description').fill('Independently prepared after inventory review')
  await editor.getByLabel('Reason', { exact: true }).fill('Review a separately authorized listing request')
  await editor.getByRole('button', { name: 'Review listing request' }).click()
  await expect(editor.getByRole('button', { name: 'Confirm listing request' })).toBeEnabled()
  expect(issued).toHaveLength(2)

  await page.goto('/#observations/publication')
  await page.getByRole('region', { name: 'Recent issuer closures' })
    .getByRole('link', { name: 'Open issuer closure ' + issued[0] }).click()
  const recorded = page.getByRole('region', { name: 'Issuer closure receipt' })
  await expect(recorded).toContainText('List one inspected training set')
  await expect(recorded).toContainText('Its store outcome remains unknown.')
  await page.reload()
  await expect(recorded).toContainText('Reviewed available and reserved simulator inventory after restore')
  await expect(recorded.getByRole('link', { name: 'View the reviewed inventory evidence' }))
    .toHaveAttribute('href', '#observations/reconciliation/' + reconciliationId)
})

test('opens issuer closure when a restored offer or review target itself is absent', async ({ page }) => {
  await page.goto('/#catalog')
  await signIn(page)
  const { workspaceId } = await (await page.request.get('/api/v1/session')).json()
  const missingOffer = randomUUID()
  const missingIntent = randomUUID()
  const cases = [
    {
      scope: missingOffer, target: missingOffer, route: '/intents', code: 'unknown_publication_offer',
      body: { commandId: randomUUID(), offerId: missingOffer, token: 'a'.repeat(64), operation: 'create',
        targetQuantity: 1, terms: { description: 'Previously requested set' }, reason: 'List this set before the restore' }
    },
    {
      scope: 'request.' + missingIntent, target: 'requests/' + missingIntent, route: '/' + missingIntent + '/resolve',
      code: 'unknown_publication', intentId: missingIntent,
      body: { commandId: randomUUID(), reviewToken: 'a'.repeat(64), resolution: 'refresh',
        reason: 'Review this earlier request after reading simulator inventory' }
    }
  ]
  for (const entry of cases) {
    const key = 'brickvault.v2.publication.pending.' + workspaceId + '.' + entry.body.commandId
    const record = { body: entry.body, scope: entry.scope, intentId: entry.intentId }
    await page.evaluate(({ key, record }) => localStorage.setItem(key, JSON.stringify(record)), { key, record })
    await page.goto('/#observations/publication/' + entry.target)
    const request = page.waitForResponse(response => response.request().method() === 'POST' &&
      new URL(response.url()).pathname === '/api/v1/marketplace/publication' + entry.route)
    await page.getByRole('button', { name: 'Retry the saved request' }).click()
    const denied = await request
    expect(denied.status()).toBe(404)
    expect((await denied.json()).code).toBe(entry.code)
    await expect(page.getByText('The current journal has no receipt for this saved request.', { exact: false })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Retry the saved request' })).toHaveCount(0)
    await expect(page.getByRole('link', { name: 'Review the qualifying inventory evidence' })).toBeVisible()
    expect(await page.evaluate(key => localStorage.getItem(key) !== null, key)).toBeTruthy()
  }
})
