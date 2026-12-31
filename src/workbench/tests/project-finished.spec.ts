import { randomUUID } from 'node:crypto'
import { expect } from '@playwright/test'
import { audit, fixture, purchases } from './bin-fixture'
import { test } from './trusted'

for (const mixed of [false, true]) {
  test('finish one unlisted set and follow its ' + (mixed ? 'mixed costs' : 'original costs'), async ({ page }, info) => {
    const f = await fixture(page)
    const projectId = randomUUID(), name = 'Station museum ' + f.a.code
    const number = 'MUSEUM-' + f.a.code
    const catalogId = await f.write('catalog', 0, {
      itemType: 'set', itemNumber: number, variant: null, name: 'Fictional museum',
      colorState: 'not-applicable', colorId: null, condition: 'used', completeness: 'complete',
      source: 'Fictional inventory', license: 'operator-owned', mapping: 'confirmed'
    })
    await f.write('build-projects', 0, { id: projectId, name, priority: 5, notes: '', archived: false,
      workflow: { status: 'in-progress', permanentUse: 'resale' },
      lines: [{ catalogId: f.catalogId, catalogRevision: 1, quantity: mixed ? 3 : 2 }] })
    async function checkout(purchaseId: string, positionId: string, revision: number, where: typeof f.a, quantity: number) {
      const holdId = await f.write('receiving/holds', revision, { purchaseId, positionId, locationId: where.id,
        confirmedLocationCode: where.code, quantity, purpose: name, reason: 'Fictional model',
        project: { id: projectId, revision: 1 } })
      await f.write('build-projects/custody', revision + 1, {
        projectId, projectRevision: 1, purchaseId, holdId, sourcePlacementId: positionId,
        sourceLocationId: where.id, confirmedSourceLocationCode: where.code,
        destinationLocationId: f.empty.id, confirmedDestinationLocationCode: f.empty.code,
        quantity, action: 'checkout', inspected: false })
    }
    await checkout(f.paid.purchaseId, f.position, 5, f.a, 2)
    if (mixed) {
      const other = await f.write('receiving/putaway', 3, { purchaseId: f.unknown.purchaseId, deliveryId: f.unknown.deliveryId,
        catalogId: f.catalogId, locationId: f.b.id, confirmedLocationCode: f.b.code, quantity: 1 })
      await checkout(f.unknown.purchaseId, other, 4, f.b, 1)
    }
    const ids = [f.paid.purchaseId, f.unknown.purchaseId]
    const before = await purchases(page, ids)
    await page.getByRole('button', { name: 'Refresh', exact: true }).click()
    await page.getByRole('link', { name: 'Build projects', exact: true }).click()
    await page.getByRole('button', { name: 'Open ' + name, exact: true }).click()
    const dialog = page.getByRole('dialog', { name: 'Record finished item' })
    const confirm = dialog.getByRole('checkbox', { name: /I confirm one finished/ })
    const post = dialog.getByRole('button', { name: 'Confirm finished item' })
    const review = page.getByRole('button', { name: 'Review finished item', exact: true })
    async function reviewItem() {
      await review.press('Enter')
      await expect(dialog).toBeVisible()
      await dialog.getByLabel('Confirm bin label for ' + f.empty.code, { exact: true }).fill(f.empty.code)
      await dialog.getByRole('spinbutton', { name: new RegExp(f.paid.purchase) }).fill('2')
      if (mixed) await dialog.getByRole('spinbutton', { name: new RegExp(f.unknown.purchase) }).fill('1')
      await dialog.getByRole('searchbox', { name: 'Find finished item' }).fill(number)
      await dialog.getByRole('button', { name: 'Select finished item ' + number }).press('Enter')
    }
    await reviewItem()
    if (mixed) {
      await dialog.getByRole('combobox', { name: 'Finished item bin' }).selectOption(f.a.id)
      await dialog.getByLabel('Confirm finished item bin label').fill(f.a.code)
      await dialog.getByLabel('Original box').selectOption('yes')
      await dialog.getByLabel('Printed instructions').selectOption('no')
      await confirm.check()
      await f.write('locations/capacities', 1, { locationId: f.a.id, pieceLimit: 7, reason: 'Seven places' })
      // The conflict reloads the general workspace first and the project list
      // separately. Reopen by keyboard while that second read is still pending.
      const projects = (url: URL) => url.pathname === '/api/v1/build-projects'
      let resume!: () => void
      const paused = new Promise<void>(resolve => { resume = resolve })
      await page.route(projects, async route => {
        await paused
        await route.continue()
      }, { times: 1 })
      const reloading = page.waitForRequest(r => projects(new URL(r.url())))
      const rejected = page.waitForResponse(r => r.url().endsWith('/build-projects/use'))
      await post.click()
      expect((await rejected).status()).toBe(409)
      await expect(dialog).toContainText('has room for 0 more pieces')
      await dialog.getByRole('button', { name: 'Cancel', exact: true }).click()
      await expect(page.getByRole('region', { name: 'Pending confirmations' })).toHaveCount(0)
      try {
        await reloading
        await reviewItem()
        await expect(dialog).toContainText('Confirmation is paused')
        await dialog.getByRole('combobox', { name: 'Finished item bin' }).selectOption(f.b.id)
        await dialog.getByLabel('Confirm finished item bin label').fill(f.b.code)
        await dialog.getByLabel('Original box').selectOption('yes')
        await dialog.getByLabel('Printed instructions').selectOption('no')
        await expect(post).toBeDisabled()
        await expect(confirm).toBeDisabled()
      } finally { resume() }
      await expect(confirm).toBeEnabled()
      await expect(confirm).not.toBeChecked()
      await expect(dialog.getByLabel('Printed instructions')).toHaveValue('no')
    }
    if (!mixed) await dialog.getByRole('combobox', { name: 'Finished item bin' }).selectOption(f.b.id)
    await dialog.getByLabel('Confirm finished item bin label').fill(f.a.code)
    await dialog.getByLabel('Original box').selectOption('yes')
    await expect(confirm).toBeDisabled()
    await dialog.getByLabel('Printed instructions').selectOption('no')
    await expect(confirm).toBeDisabled()
    await dialog.getByLabel('Confirm finished item bin label').fill(f.b.code)
    await confirm.check()
    await dialog.getByLabel('Original box').selectOption('no')
    await expect(confirm).not.toBeChecked()
    await expect(post).toBeDisabled()
    await dialog.getByLabel('Original box').selectOption('yes')
    await confirm.check()
    await page.setViewportSize({ width: 320, height: 760 })
    expect(await dialog.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true)
    await audit(page)
    await page.setViewportSize({ width: 1440, height: 1024 })
    const posting = page.waitForResponse(r => r.url().endsWith('/build-projects/use'))
    await post.press('Enter')
    const response = await posting
    expect(response.status(), await response.text()).toBe(200)
    const { commandId } = await response.json()
    const record = page.getByRole('region', { name: 'Recorded finished item', exact: true })
    await expect(record).toContainText('One unlisted unit was recorded in ' + f.b.code)
    await expect(record).toContainText('Box included · No instructions')
    await expect(record).toContainText(/Recorded material cost · USD\s*3\.08/)
    if (mixed) await expect(record).toContainText('EUR · Incomplete cost')
    const headers = { ...f.headers, 'X-BrickVault-Finished-Stock': '1', 'X-BrickVault-Set-Contents': '1' }
    const path = '/api/v1/build-projects/' + projectId + '/use/' + commandId
    expect((await page.request.get(path, { headers: f.headers })).status()).toBe(426)
    const original = await page.request.get(path, { headers })
    const proof = await original.json()
    for (const url of ['/api/v1/inventory/positions/' + proof.command.inputs[0].positionId + '/timeline',
      '/api/v1/inventory/receipt-lots/' + proof.materials[0].deliveryId]) {
      const previous = await page.request.get(url, { headers: f.headers })
      expect(previous.status()).toBe(426)
      expect((await previous.json()).code).toBe('finished_stock_upgrade_required')
    }
    expect(proof).toMatchObject({ command: { output: { catalogId, catalogRevision: 1, locationId: f.b.id,
      setContents: { includesBox: true, includesInstructions: false } } } })
    const after = await purchases(page, ids)
    for (const p of before) {
      const current = after.find(row => row.id === p.id)!
      expect(current.offers).toEqual(p.offers)
      expect(current.balances.physicalOnHand).toBe(p.balances.physicalOnHand - (p.id === f.paid.purchaseId ? 2 : mixed ? 1 : 0))
    }
    await f.write('receiving/invoice-components', after.find(row => row.id === f.paid.purchaseId)!.revision,
      { purchaseId: f.paid.purchaseId, currency: 'USD', componentKind: 'freight', amountMinor: 40, source: 'Demo freight' })
    await record.getByRole('button', { name: 'Refresh recorded costs' }).click()
    await expect(record).toContainText(/Recorded material cost · USD\s*3\.18/)
    await record.screenshot({ path: info.outputPath('finished-set.png') })
    await page.getByRole('button', { name: 'Project movements', exact: true }).click()
    await expect(page.getByText(/^Finished item · /)).toHaveCount(mixed ? 2 : 1)
    await record.getByRole('link', { name: 'Inspect finished item' }).click()
    const inspector = page.getByRole('complementary', { name: 'Finished item inspector' })
    await expect(inspector).toContainText('1 unlisted unit · ' + f.b.code)
    await expect(inspector).toContainText('Box included · No instructions')
    await expect(inspector).not.toContainText('not-applicable')
    const select = page.getByRole('checkbox', { name: 'Select eligible positions on this page for recount' })
    await expect(select).toBeEnabled()
    await select.check()
    await expect(page.getByRole('button', { name: 'Preview recount' })).toBeEnabled()
    await select.uncheck()
    await expect(page.getByRole('button', { name: 'Preview recount' })).toBeDisabled()
    await expect(inspector.getByRole('link', { name: 'Posted costs for ' + name })).toHaveAttribute('href', '#projects/' + projectId)
    await audit(page)

    const legacyPath = '/api/v1/inventory/positions?quarantine=true&locationId=' + f.b.id
    const legacy = await page.request.get(legacyPath + '&itemType=part', { headers: f.headers })
    expect(legacy.status(), await legacy.text()).toBe(200)
    expect(await legacy.json()).toMatchObject({ matchingUnits: 2, matchingPositions: 1 })
    expect((await page.request.get(legacyPath + '&q=' + f.paid.purchase, { headers: f.headers })).status()).toBe(200)
    expect((await page.request.get(legacyPath, { headers: f.headers })).status()).toBe(426)
    const stockPath = '/api/v1/inventory/positions?opening=true&quarantine=true&locationId=' + f.b.id
    expect((await page.request.get(stockPath, { headers: f.headers })).status()).toBe(426)
    const seen: string[] = []
    let cursor = ''
    do {
      const result = await page.request.get(stockPath + '&limit=1' + (cursor ? '&after=' + cursor : ''), { headers })
      expect(result.status(), await result.text()).toBe(200)
      const stock = await result.json()
      expect(stock).toMatchObject({ matchingPositions: 2, matchingUnits: 3, finished: { matchingPositions: 1 } })
      seen.push(stock.finished.rows[0]?.positionId ?? stock.rows[0].layer.placementId)
      cursor = stock.nextAfter
    } while (cursor && seen.length < 3)
    expect(seen).toHaveLength(2)
    expect(seen).toContain(commandId)
    const bin = await page.request.get('/api/v1/receiving/bins/' + f.b.id + '/movements?opening=true&quarantine=true', { headers })
    expect(bin.status(), await bin.text()).toBe(200)
    expect(await bin.json()).toMatchObject({ physicalOnHand: 3, finishedInventory: [{ positionId: commandId }] })
    // Move the same physical set without creating a supplier position or rewriting its assembly evidence.
    const donorState = (await purchases(page, ids)).map(p => [p.id, p.revision, p.offers])
    const moves = inspector.getByRole('region', { name: 'Finished item transfer history' })
    await expect(moves).toContainText('No transfers recorded.')
    await inspector.getByRole('button', { name: 'Transfer finished item', exact: true }).click()
    const transfer = page.getByRole('dialog', { name: 'Transfer finished item', exact: true })
    const submit = transfer.getByRole('button', { name: 'Confirm transfer', exact: true })
    const destination = transfer.getByRole('combobox', { name: 'Destination bin' })
    if (!mixed) {
      // A concurrent capacity change is authoritative even though the form read spare space.
      await destination.selectOption(f.a.id)
      await transfer.getByLabel('Confirm source bin label').fill(f.b.code)
      await transfer.getByLabel('Confirm destination bin label').fill(f.a.code)
      await transfer.getByLabel('Reason for transfer').fill('Display case')
      await expect(submit).toBeEnabled()
      await f.write('locations/capacities', 1, { locationId: f.a.id, pieceLimit: 7, reason: 'Seven places' })
      const rejection = page.waitForResponse(r => r.url().endsWith('/finished-transfers'))
      await submit.click()
      expect((await rejection).status()).toBe(409)
      await expect(transfer).toContainText('has room for 0 more pieces')
      await transfer.getByRole('button', { name: 'Cancel', exact: true }).click()
      await expect(page.getByRole('region', { name: 'Pending confirmations' })).toHaveCount(0)
      await expect(moves).toContainText('No transfers recorded.')
      await inspector.getByRole('button', { name: 'Transfer finished item', exact: true }).click()
      await destination.selectOption(f.a.id)
      await expect(transfer).toContainText('0 spaces remaining')
    }
    await destination.selectOption(f.empty.id)
    await transfer.getByLabel('Confirm source bin label').fill(f.b.code)
    await transfer.getByLabel('Confirm destination bin label').fill(f.a.code)
    await transfer.getByLabel('Reason for transfer').fill('Museum display')
    await expect(submit).toBeDisabled()
    await transfer.getByLabel('Confirm destination bin label').fill(f.empty.code)
    await expect(submit).toBeEnabled()
    await page.setViewportSize({ width: 320, height: 760 })
    expect(await transfer.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true)
    await audit(page)
    await page.setViewportSize({ width: 1440, height: 1024 })
    const routePath = '/api/v1/finished-transfers'
    if (mixed) await page.route(routePath, async route => {
      const reply = await route.fetch()
      expect(reply.status(), await reply.text()).toBe(200)
      await reply.dispose()
      await route.abort('connectionreset')
    }, { times: 1 })
    const sending = page.waitForRequest(r => new URL(r.url()).pathname === routePath)
    await expect(transfer.getByLabel('Confirm destination bin label')).toHaveValue(f.empty.code)
    await expect(transfer.getByLabel('Reason for transfer')).toHaveValue('Museum display')
    await submit.press('Enter')
    const move = (await sending).postDataJSON()
    expect(move).toMatchObject({ positionId: commandId, expectedRevision: 1,
      sourceLocationId: f.b.id, destinationLocationId: f.empty.id })
    if (mixed) {
      const pending = page.getByRole('region', { name: 'Pending confirmations', exact: true })
      await expect(pending).toContainText(move.commandId)
      await page.reload()
      await expect(pending).toContainText(move.commandId)
      await page.route(routePath, route => route.fulfill({ status: 413, json: {
        code: 'request_too_large', message: 'Retry exceeds the limit', correlationId: randomUUID()
      } }), { times: 2 })
      // The first read can predate the committed move. Keep its exact command until the matching receipt is visible.
      const retry = pending.getByRole('button', { name: 'Retry command', exact: true })
      await page.route(routePath + '/' + commandId + '?before=3', route => route.fulfill({ json: {
        positionId: commandId, locationId: f.b.id, revision: 1, rows: []
      } }), { times: 1 })
      await retry.click()
      await expect(page.getByText(/The original finished item transfer is still pending/)).toBeVisible()
      await expect(pending).toContainText(move.commandId)
      await retry.click()
      await expect(pending).toHaveCount(0)
    }
    await expect(page.getByRole('link', { name: 'Inspect transferred item', exact: true }))
      .toHaveAttribute('href', '#inventory/finished/' + commandId)
    await expect(inspector).toContainText('1 unlisted unit · ' + f.empty.code)
    await expect(moves).toContainText('Museum display')
    await moves.getByText('Transfer receipt', { exact: true }).click()
    await expect(moves).toContainText(move.commandId)
    await expect(moves.getByRole('listitem')).toHaveCount(1)
    await audit(page)
    await inspector.screenshot({ path: info.outputPath('transferred-set.png') })
    expect((await purchases(page, ids)).map(p => [p.id, p.revision, p.offers])).toEqual(donorState)
    expect((await (await page.request.get(path, { headers })).json()).command.output).toEqual(proof.command.output)
    const oldBin = await page.request.get(stockPath, { headers })
    expect((await oldBin.json()).matchingUnits).toBe(2)
    const newBin = await page.request.get(stockPath.replace(f.b.id, f.empty.id), { headers })
    expect(await newBin.json()).toMatchObject({ matchingUnits: 1, finished: { rows: [{ positionId: commandId }] } })
    const file = await page.request.get('/api/v1/financial-exports/positions?workspaceId=' + headers['X-Workspace-Id'], { headers })
    expect(file.status(), await file.text()).toBe(200)
    // The fictional fields below contain neither commas nor quotes.
    const [header, ...lines] = (await file.text()).split(/\r?\n/)
    const fields = header.replaceAll('"', '').split(',')
    const rows = lines.filter(line => line.includes(commandId)).map(line => {
      const cells = line.replaceAll('"', '').split(',')
      expect(cells).toHaveLength(fields.length)
      return Object.fromEntries(fields.map((key, index) => [key, cells[index]]))
    })
    expect(rows).toHaveLength(mixed ? 3 : 1)
    expect(rows.reduce((total, row) => total + Number(row.bin_units), 0)).toBe(1)
    expect(rows.filter(row => row.origin === 'project-output')).toEqual([expect.objectContaining({
      position_id: commandId, location_id: f.empty.id, purchase_id: '', delivery_id: '', bin_units: '1', offer_backed_units: '0',
      item_number: number, includes_box: 'true', includes_instructions: 'false', currency: mixed ? '' : 'USD'
    })])
    const usd = rows.find(row => row.currency === 'USD')!
    expect(Number(usd.known_item_basis_minor)).toBe(308)
    expect(Number(usd.known_landed_adjustment_minor)).toBe(10)
    if (mixed) expect(rows.find(row => row.currency === 'EUR')).toMatchObject({
      bin_units: '0', known_item_basis_minor: '', origin: 'project-output-cost', item_cost_precision: 'unknown-material-cost'
    })
    await page.goto('/#financials')
    await page.getByRole('button', { name: 'Inventory', exact: true }).click()
    const values = page.getByRole('region', { name: 'Finished resale inventory' })
    await expect(values).toContainText(name)
    if (mixed) {
      const model = values.getByRole('row').filter({ hasText: name })
      await expect(model).toContainText('EUR · Incomplete cost')
      await expect(model).toContainText('Known item cost · Unknown')
    }
    await expect(values.getByRole('link', { name, exact: true })).toHaveAttribute('href', '#projects/' + projectId)
    await expect(values).toContainText(/USD\s*3\.08/)
    await expect(values).toContainText(/USD\s*0\.10/)
  })
}
