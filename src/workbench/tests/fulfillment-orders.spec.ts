import { expect } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import type { components } from '../src/schema'
import { signIn, audit } from './bin-fixture'
import { test } from './trusted'

type Schema = components['schemas']

test('recovers a finished pick, packs the exact set, then unpacks and restores it after cancellation', async ({ page }) => {
  const orderId = '71061', path = '/api/v1/fulfillment/orders/' + orderId
  const catalog: Schema['CatalogRow'] = { id: randomUUID(), revision: 1, itemType: 'set', itemNumber: 'HALL-100',
    variant: 'second edition', name: 'Training hall', colorId: null, colorState: 'not-applicable', condition: 'used',
    completeness: 'complete', source: 'Fictional intake', license: 'operator-owned', mapping: 'confirmed', integrationEligible: true }
  const source: Schema['FinishedFulfillmentSource'] = { inventoryId: '9007199254741011', eventId: randomUUID(),
    positionId: randomUUID(), locationId: randomUUID(), binCode: 'FIN-03', bindingId: randomUUID(), reserved: true,
    inspectionRequired: false, review: false, catalog, setContents: { includesBox: false, includesInstructions: true } }
  const tote = 'TRAIN-TOTE-07', pickId = randomUUID()
  const returnBin = {id:randomUUID(), revision:1, code:'RETURN-ALT', name:'Training return shelf'}
  const alias = 'TRAIN-RETURN'
  let restored: Schema['FulfillmentHistory'] | undefined
  await page.route(url => url.pathname === '/api/v1/locations/lookup', async route => {
    const raw = new URL(route.request().url()).searchParams.get('label')!
    const original = raw === source.binCode, archived = raw === 'CLOSED-BIN'
    const location = original ? {...returnBin, id:source.locationId, code:source.binCode}
      : archived ? {...returnBin, code:raw} : returnBin
    const value: Schema['LocationLabelLookup'] = {scope:'location-label-lookup', complete:true,
      asOf:new Date().toISOString(), matchedLabel:raw, isCanonical:raw === location.code,
      bin:{location, archived, archivedAt:archived ? new Date().toISOString() : null,
        archiveEventId:archived ? randomUUID() : null, physicalQuantity:0, positionCount:0,
        capacity:{pieceLimit:null, remainingQuantity:null, overCapacityQuantity:0}}}
    await route.fulfill({json:value})
  })
  test.setTimeout(90_000)
  const existingParcel = { id: randomUUID(), label: 'TRAIN-PARCEL-01', toteCode: tote, packVersion: 1, packedQuantity: 1, handoffEventId: null }
  const otherParcel = { ...existingParcel, id: randomUUID(), label: 'TRAIN-PARCEL-02', toteCode: 'OTHER-TOTE' }
  const packId = randomUUID()
  let packed = false, parcelVersion = 1
  const parcels = () => [{...existingParcel, packVersion: parcelVersion, packedQuantity: packed ? 2 : 1 }, otherParcel]
  const commands: Schema['FulfillmentCommand'][] = []
  let picked = false, revision = 1, eventId = source.eventId
  function current(): Schema['FinishedFulfillmentSource'] {
    return { ...source, eventId, review: revision > 1, ...(picked ? { pickId, toteCode: tote } : {}),
      ...(packed ? { packId, parcelId: existingParcel.id, parcelLabel: existingParcel.label } : {}) }
  }
  await page.route(url => url.pathname === path, async route => {
    const response = await route.fetch()
    const value: Schema['FulfillmentOrderDetail'] = await response.json()
    value.order.revision = revision
    value.order.providerStatus = revision === 1 ? 'PAID' : 'CANCELLED'
    value.order.nextAction = 'review-line'
    value.lines = [{ ...value.lines[0], inventoryId: source.inventoryId, itemNumber: revision > 1 ? null : catalog.itemNumber,
      quantity: revision > 1 ? 0 : 1, reserved: 1, shortfall: 0, sources: [], finished: current() }]
    await route.fulfill({ response, json: value })
  })
  let legacyBins = true
  await page.route(url => url.pathname === path + '/custody', async route => {
    // Exercise the pre-handoff custody contract alongside cancellation recovery.
    const headers = { ...route.request().headers() }
    delete headers['x-brickvault-finished-handoff']
    const response = await route.fetch({ headers })
    const value: Schema['FulfillmentCustodyPage'] = await response.json()
    expect(value.finishedHandoff).toBeUndefined()
    expect(route.request().headers()['x-brickvault-finished-return-bins']).toBe('1')
    expect(value.finishedReturnBins).toBe(true)
    if (legacyBins) delete value.finishedReturnBins
    if (restored) value.events = [restored, ...value.events]
    Object.assign(value, { orderRevision: revision, version: commands.length, current: revision === 1,
      providerStatus: revision === 1 ? 'PAID' : 'CANCELLED', finished: [current()], parcels: parcels() })
    await route.fulfill({ response, json: value })
  })
  await page.route(url => url.pathname === path + '/shipping', async route => {
    const response = await route.fetch()
    const value: Schema['FulfillmentShippingPage'] = await response.json()
    Object.assign(value, { revision, shippingEligible: true, finished: [current()], parcels: parcels(), pickLines: [] })
    await route.fulfill({response, json: value})
  })
  await page.route(url => url.pathname === path + '/custody/commands', async route => {
    const req = route.request(), cmd: Schema['FulfillmentCommand'] = req.postDataJSON()
    expect(req.headers()['x-brickvault-finished-fulfillment']).toBe('3')
    expect(req.headers()['x-brickvault-finished-buyers']).toBe('3')
    expect(cmd).toMatchObject({ expectedOrderRevision: revision, expectedVersion: commands.length,
      positionId: source.positionId, inventoryId: source.inventoryId, finishedBindingId: source.bindingId,
      finishedEventId: eventId, itemNumber: catalog.itemNumber, condition: 'U', binCode: cmd.action === 'finished-restore' ? alias : source.binCode,
      toteCode: tote, quantity: 1, finishedSetContents: source.setContents })
    if (cmd.action !== 'finished-restore') expect(cmd).not.toHaveProperty('destinationLocationId')
    if (cmd.action === 'finished-pick' || cmd.action === 'finished-restore') expect(cmd).not.toHaveProperty('parcelId')
    expect(cmd).not.toHaveProperty('colorId')
    commands.push(cmd)
    if (!picked) {
      expect(cmd.action).toBe('finished-pick')
      expect(cmd).not.toHaveProperty('pickId')
      picked = true
      await route.abort('connectionreset')
      return
    } else if (cmd.action === 'finished-pack' || cmd.action === 'finished-unpack') {
      expect(cmd).toMatchObject({ pickId, parcelId: existingParcel.id, parcelLabel: existingParcel.label })
      expect(cmd).not.toHaveProperty('inspection')
      expect(cmd).not.toHaveProperty('evidence')
      packed = cmd.action === 'finished-pack'
      ++parcelVersion
      if (packed) {
        expect(cmd).not.toHaveProperty('reason')
        expect(cmd).not.toHaveProperty('finishedPackId')
      } else {
        expect(cmd).toMatchObject({ finishedPackId: packId, reason: 'Order canceled' })
      }
    } else {
      expect(cmd).toMatchObject({ action: 'finished-restore', pickId, inspection: 'sellable', destinationLocationId:returnBin.id,
        reason: 'Order canceled', evidence: 'Checked edition, condition and instructions' })
      restored = {id:randomUUID(), commandId:cmd.commandId, version:commands.length, orderRevision:revision,
        action:cmd.action, inventoryId:source.inventoryId, positionId:source.positionId, parcelId:null, toteCode:tote,
        reason:cmd.reason!, evidence:cmd.evidence!, recordedAt:new Date().toISOString(), observedCondition:'U',
        binCode:alias, destinationLocationId:returnBin.id}
      picked = false
    }
    await route.fulfill({ json: { commandId: cmd.commandId, entityId: randomUUID(), kind: 'fulfillment-custody',
      revision: commands.length, correlationId: randomUUID() } })
  })
  await page.goto('/#fulfillment/' + orderId + '/custody')
  await signIn(page)
  const records = page.getByRole('region', { name: 'Finished item reservations' })
  const pick = records.getByRole('button', { name: 'Pick finished item', exact: true })
  await pick.click()
  const form = page.getByRole('region', { name: 'Pick finished item', exact: true })
  eventId = randomUUID()
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(form.getByRole('alert')).toContainText('The order, reservation or custody changed.')
  await expect(form.getByRole('button', { name: 'Confirm finished pick' })).toBeDisabled()
  await form.getByRole('button', { name: 'Cancel' }).click()
  await pick.click()
  const fill = async (section: typeof form) => {
    await section.getByLabel('Confirm finished position ID').fill(source.positionId)
    await section.getByLabel('Confirm source bin label').fill(source.binCode)
    await section.getByLabel('Tote code').fill(tote)
    await section.getByLabel('Confirm item number').fill(catalog.itemNumber)
    await section.getByLabel('Confirm variant').fill(catalog.variant!)
    await section.getByLabel('Confirm condition').selectOption('U')
    await section.getByLabel('Original box observed').selectOption('no')
    await section.getByLabel('Printed instructions observed').selectOption('yes')
    await section.getByRole('checkbox', { name: /I checked one physical unit/ }).check()
  }
  await fill(form)
  const confirm = form.getByRole('button', { name: 'Confirm finished pick' })
  await form.getByLabel('Confirm variant').fill('first edition')
  await expect(confirm).toBeDisabled()
  await form.getByLabel('Confirm variant').fill(catalog.variant!)
  await form.getByLabel('Original box observed').selectOption('yes')
  await expect(confirm).toBeDisabled()
  await form.getByLabel('Original box observed').selectOption('no')
  await confirm.click()
  const pending = page.getByRole('region', { name: 'Pending fulfillment command' })
  await expect(pending).toBeVisible()
  await expect(records).toContainText('One finished unit is reserved in tote ' + tote)
  await page.reload()
  await expect(pending).toBeVisible()
  await expect(records).toContainText('One finished unit is reserved in tote ' + tote)
  await page.route('**/api/v1/fulfillment/commands/' + commands[0]!.commandId, route => route.fulfill({ json: {
    commandId: commands[0]!.commandId, entityId: pickId, kind: 'fulfillment-custody', revision: 1, correlationId: randomUUID() } }))
  await pending.getByRole('button', { name: 'Check saved command' }).click()
  await expect(page.getByText('Saved receipt confirmed. ' + commands[0]!.commandId)).toBeVisible()
  await expect(pending).toHaveCount(0)
  await expect(records).toContainText('One finished unit is reserved in tote ' + tote)
  await expect(records).toContainText(catalog.itemNumber)
  await records.getByRole('button', { name: 'Pack finished item', exact: true }).click()
  const pack = page.getByRole('region', { name: 'Pack finished item', exact: true })
  await fill(pack)
  await pack.getByLabel('Confirm order number').fill(orderId)
  const choice = pack.getByLabel('Destination parcel')
  await expect(choice.locator('option', {hasText: otherParcel.label})).toHaveCount(0)
  await choice.selectOption('new')
  const packButton = pack.getByRole('button', {name: 'Confirm finished pack'})
  await pack.getByLabel('Confirm parcel label').fill(otherParcel.label)
  await expect(packButton).toBeDisabled()
  await pack.getByLabel('Confirm parcel label').fill('NEW-LABEL')
  await expect(packButton).toBeEnabled()
  await choice.selectOption(existingParcel.id)
  await pack.getByLabel('Confirm parcel label').fill(existingParcel.label)
  await packButton.click()
  await expect(records).toContainText('One finished unit is packed in parcel ' + existingParcel.label)
  await expect(records.getByRole('button', {name: 'Inspect and return finished item'})).toHaveCount(0)
  await expect(page.getByText('Carrier handoff is on hold while this parcel contains a finished item.')).toBeVisible()
  await page.goto('/#fulfillment/' + orderId + '/shipping')
  await expect(page.getByRole('button', {name: 'Issue packing slip'})).toBeEnabled()
  await expect(page.getByRole('link', {name: 'review this parcel for carrier handoff in custody'}))
    .toHaveAttribute('href', '#fulfillment/' + orderId + '/custody')
  revision = 2
  eventId = randomUUID()
  await page.goto('/#fulfillment/' + orderId + '/custody')
  await records.getByRole('button', { name: 'Unpack finished item' }).click()
  const unpack = page.getByRole('region', { name: 'Unpack finished item', exact: true })
  await fill(unpack)
  await unpack.getByLabel('Confirm order number').fill(orderId)
  await unpack.getByLabel('Unpack reason').fill('Order canceled')
  await unpack.getByLabel('Confirm parcel label').fill(otherParcel.label)
  const unpackButton = unpack.getByRole('button', { name: 'Confirm finished unpack' })
  await expect(unpackButton).toBeDisabled()
  await unpack.getByLabel('Confirm parcel label').fill(existingParcel.label)
  await unpackButton.click()
  await expect(records).toContainText('One finished unit is reserved in tote ' + tote)
  await expect(records.getByRole('button', { name: /pack/i })).toHaveCount(0)
  await records.getByRole('button', { name: 'Inspect and return finished item' }).click()
  const restore = page.getByRole('region', { name: 'Inspect and return finished item', exact: true })
  await fill(restore)
  const save = restore.getByRole('button', { name: 'Confirm inspected return' })
  await expect(save).toBeDisabled()
  await restore.getByLabel('Return reason').fill('Order canceled')
  await restore.getByLabel('Inspection evidence').fill('Checked edition, condition and instructions')
  await restore.getByRole('checkbox', { name: /I inspected the unit/ }).check()
  await restore.getByLabel('Tote code').fill('OTHER-TOTE')
  await expect(save).toBeDisabled()
  await restore.getByLabel('Tote code').fill(tote)
  await expect(save).toBeEnabled()
  await expect(restore.getByLabel('Finished return destination')).toHaveCount(0)
  legacyBins = false
  await page.reload()
  await records.getByRole('button', { name: 'Inspect and return finished item' }).click()
  await fill(restore)
  await restore.getByLabel('Return reason').fill('Order canceled')
  await restore.getByLabel('Inspection evidence').fill('Checked edition, condition and instructions')
  await restore.getByRole('checkbox', { name: /I inspected the unit/ }).check()
  await restore.getByLabel('Finished return destination').selectOption({label:'Another registered bin'})
  await expect(save).toBeDisabled()
  const lookup = restore.getByLabel('Find finished return bin by label')
  const find = restore.getByRole('button', {name:'Look up finished return bin'})
  const ranked = restore.getByRole('group', {name:'Suggested finished return bins'})
  const suggest = ranked.getByRole('button', {name:'Suggest return bins'})
  const selectBin = ranked.getByRole('button', {name:'Use ' + returnBin.code, exact:false})
  const scan = restore.getByLabel('Confirm finished return bin label')
  let ranking: 'valid' | 'changed' | 'removed' | 'refit' | 'failed' = 'valid'
  let delayRanking: Promise<void> | undefined
  await page.route(url => url.pathname === '/api/v1/receiving/intake/add-part/bins', async route => {
    const req = route.request(), query = new URL(req.url()).searchParams
    expect(req.method()).toBe('GET')
    expect(req.headers()['x-workspace-id']).toBeTruthy()
    expect(Object.fromEntries(query)).toMatchObject({catalogId:catalog.id, catalogRevision:'1', quantity:'1',
      includeFit:'true', excludeLocationId:source.locationId})
    if (delayRanking) await delayRanking
    if (ranking === 'failed') return route.fulfill({status:409, json:{code:'revision_conflict'}})
    const entry = {location:{...returnBin, revision:ranking === 'changed' ? 2 : 1}, matchingQuantity:0,
      physicalQuantity:0, pieceLimit:null, remainingQuantity:null, fit:{allowed:true, verified:false,
        currentFill:0, projectedFill:ranking === 'refit' ? 8 : 4.5, score:6, reasons:['Measured width is near the clearance limit']}}
    // Older servers can include the original bin even when the client excludes it.
    const result: Schema['AddPartBinSuggestions'] = {asOf:new Date().toISOString(),
      bins:ranking === 'removed' ? [] : [{...entry, location:{...returnBin,id:source.locationId,code:source.binCode}},entry]}
    await route.fulfill({json:result})
  })
  await suggest.click()
  await expect(selectBin).toBeVisible()
  await expect(ranked.getByRole('button',{name:'Use ' + source.binCode})).toHaveCount(0)
  await selectBin.click()
  await expect(ranked).toContainText('Selected ' + returnBin.code)
  await expect(ranked).toContainText('Projected fill 4.5%')
  await expect(ranked).toContainText('Measured width is near the clearance limit')
  await expect(ranked).toContainText('Check physical clearance by hand')
  await expect(scan).toHaveValue('')
  await expect(save).toBeDisabled()
  await scan.fill(returnBin.code)
  await expect(save).toBeEnabled()
  ranking = 'changed'
  await suggest.click()
  await selectBin.click()
  await expect(ranked).toContainText('This suggested bin changed')
  await expect(selectBin).toHaveCount(0)
  await expect(scan).toHaveValue('')
  await expect(save).toBeDisabled()
  // The label, revision and total units are unchanged. A new rule can
  // remove a bin or a different mix of parts can change the fill.
  for (const change of ['removed', 'refit'] as const) {
    ranking = 'valid'
    await suggest.click()
    await expect(selectBin).toBeVisible()
    ranking = change
    await selectBin.click()
    await expect(ranked).toContainText('This suggested bin changed')
    await expect(selectBin).toHaveCount(0)
    await expect(scan).toHaveValue('')
    await expect(save).toBeDisabled()
  }
  ranking = 'failed'
  await suggest.click()
  await expect(ranked).toContainText('Suggestions unavailable')
  await expect(selectBin).toHaveCount(0)
  ranking = 'valid'
  let finishRanking!: () => void
  delayRanking = new Promise(resolve => { finishRanking = resolve })
  const rankingPath = '**/receiving/intake/add-part/bins?*'
  const requestStarted = page.waitForRequest(rankingPath)
  await suggest.click()
  await requestStarted
  await lookup.fill(source.binCode)
  const returned = page.waitForResponse(rankingPath)
  finishRanking()
  await returned
  await find.click()
  await expect(restore.getByRole('status')).toContainText('This is the original bin')
  await expect(selectBin).toHaveCount(0)
  await lookup.fill('CLOSED-BIN')
  await find.click()
  await expect(restore.getByRole('status')).toContainText('Choose an active registered bin')
  await expect(save).toBeDisabled()
  await lookup.fill(alias)
  await find.click()
  await expect(restore.getByRole('status')).toContainText(returnBin.name)
  await scan.fill(source.binCode)
  await expect(save).toBeDisabled()
  await scan.fill(returnBin.code)
  await expect(save).toBeEnabled()
  await scan.fill(alias)
  await expect(save).toBeEnabled()
  await lookup.fill(returnBin.code)
  await expect(scan).toHaveValue('')
  await expect(save).toBeDisabled()
  await lookup.fill(alias)
  await find.click()
  await expect(restore.getByRole('status')).toContainText(alias)
  await scan.fill(alias)
  await save.click()
  await expect(restore).toHaveCount(0)
  // The form closes before the readback of both custody and order completes.
  await expect(page.getByRole('region', { name: 'Order custody' })).toContainText('Custody version 4')
  await expect(page.getByRole('region',{name:'Custody history'}).getByRole('link',{name:alias})).toHaveAttribute('href', '#locations/' + returnBin.id)
  expect(commands.map(cmd => cmd.action)).toEqual(['finished-pick', 'finished-pack', 'finished-unpack', 'finished-restore'])
})


for (const outcome of ['damaged part', 'damaged set', 'different set contents'] as const) {
  test('holds a positively identified finished return under buyer protection: ' + outcome, async ({page}) => {
    const orderId = '71061', path = '/api/v1/fulfillment/orders/' + orderId
    const set = outcome !== 'damaged part', damaged = outcome !== 'different set contents'
    const toteCode = 'TRAIN-HOLD', pickId = randomUUID(), reviewId = randomUUID()
    const expectedContents = {includesBox:true, includesInstructions:true}
    const observedContents = {includesBox:false, includesInstructions:true}
    const catalog: Schema['CatalogRow'] = {id:randomUUID(), revision:1, itemType:set ? 'set' : 'part',
      itemNumber:'TRAIN-HOLD-1', name:'Training build', variant:'Edition B', condition:'used', completeness:'complete',
      colorState:set ? 'not-applicable' : 'known', colorId:set ? null : 4,
      source:'Training catalog', license:'operator-owned', mapping:'confirmed', integrationEligible:true}
    const source: Schema['FinishedFulfillmentSource'] = {inventoryId:'81003', positionId:randomUUID(),
      locationId:randomUUID(), binCode:'RETURN-04', eventId:randomUUID(), bindingId:randomUUID(),
      reserved:true, review:false, inspectionRequired:false, catalog, ...(set ? {setContents:expectedContents} : {})}
    let supported = false, receipt: Schema['FulfillmentHistory'] | undefined
    const current = () => receipt ? {...source, review:true, inspectionRequired:true} : {...source, pickId, toteCode}
    await page.route(url => url.pathname === path, async route => {
      const response = await route.fetch(), order: Schema['FulfillmentOrderDetail'] = await response.json()
      Object.assign(order.order, {revision:1, providerStatus:'PAID', pickup:false, nextAction:'review-line'})
      order.lines = [{...order.lines[0], quantity:1, reserved:1, shortfall:0, inventoryId:source.inventoryId,
        sources:[], reason:receipt ? 'finished_inspection_required' : 'finished_pack_required', finished:current()}]
      await route.fulfill({response, json:order})
    })
    await page.route(url => url.pathname === path + '/custody', async route => {
      expect(route.request().headers()['x-brickvault-finished-return-review']).toBe('1')
      const response = await route.fetch(), custody: Schema['FulfillmentCustodyPage'] = await response.json()
      if (supported) custody.finishedReturnReview = true
      else delete custody.finishedReturnReview
      Object.assign(custody,{orderRevision:1, version:receipt ? 3 : 2, providerStatus:'PAID', current:true, finished:[current()],
        events:receipt ? [receipt] : [], parcels:[]})
      await route.fulfill({response, json:custody})
    })
    await page.route(url => url.pathname === path + '/custody/commands', async route => {
      expect(route.request().headers()['x-brickvault-finished-return-review']).toBe('1')
      const cmd: Schema['FulfillmentCommand'] = route.request().postDataJSON()
      expect(receipt).toBeUndefined()
      expect(cmd).toMatchObject({action:'finished-restore', inspection:'quarantine', quantity:1, pickId, positionId:source.positionId,
        expectedOrderRevision:1, expectedVersion:2, finishedEventId:source.eventId, finishedBindingId:source.bindingId,
        inventoryId:source.inventoryId, toteCode, binCode:source.binCode, itemNumber:catalog.itemNumber,
        reason:'Hold for inspection', evidence:'Checked the returned build', condition:damaged ? 'damaged' : 'U'})
      expect(cmd).not.toHaveProperty('destinationLocationId')
      if (set) expect(cmd.finishedSetContents).toEqual(observedContents)
      else { expect(cmd).not.toHaveProperty('finishedSetContents'); expect(cmd.colorId).toBe(4) }
      receipt = {id:randomUUID(), commandId:cmd.commandId, version:3, orderRevision:1, action:cmd.action,
        inventoryId:source.inventoryId, positionId:source.positionId, parcelId:null, toteCode, binCode:source.binCode,
        observedCondition:cmd.condition!, reason:cmd.reason!, evidence:cmd.evidence!, recordedAt:new Date().toISOString(),
        finishedReviewId:reviewId, ...(set ? {finishedObservedContents:observedContents} : {})}
      await route.fulfill({json:{commandId:cmd.commandId, entityId:receipt.id, kind:'fulfillment-custody', revision:3, correlationId:randomUUID()}})
    })
    await page.goto('/#fulfillment/' + orderId + '/custody')
    await signIn(page)
    const records = page.getByRole('region', {name:'Finished item reservations'})
    await records.getByRole('button', {name:'Inspect and return finished item'}).click()
    const form = page.getByRole('region', {name:'Inspect and return finished item'}), decision = form.getByLabel('Finished return decision')
    await expect(decision).toHaveCount(0)
    supported = true
    await page.getByRole('button', {name:'Refresh',exact:true}).click()
    await expect(decision).toHaveValue('sellable')
    await decision.selectOption('quarantine')
    const confirm = form.getByRole('button', {name:'Confirm held return'}), condition = form.getByLabel('Confirm condition')
    await form.getByLabel('Confirm finished position ID').fill(source.positionId)
    await form.getByLabel('Confirm source bin label').fill(source.binCode)
    await form.getByLabel('Tote code').fill(toteCode)
    await form.getByLabel('Confirm item number').fill(catalog.itemNumber)
    await form.getByLabel('Confirm variant').fill('Edition B')
    if (!set) await form.getByLabel('Confirm color ID').fill('4')
    await expect(condition.getByRole('option',{name:/unverified/i})).toHaveCount(0)
    await condition.selectOption('U')
    await form.getByRole('checkbox',{name:/I checked one physical unit/}).check()
    await form.getByLabel('Return reason').fill('Hold for inspection')
    await form.getByLabel('Inspection evidence').fill('Checked the returned build')
    const consent = form.getByRole('checkbox',{name:/Keep it under buyer protection/})
    if (set) {
      await form.getByLabel('Original box observed').selectOption('yes')
      await form.getByLabel('Printed instructions observed').selectOption('yes')
    }
    await consent.check()
    await expect(confirm).toBeDisabled()
    if (damaged) await condition.selectOption('damaged')
    if (set) {
      await form.getByLabel('Original box observed').selectOption('')
      await consent.check()
      await expect(confirm).toBeDisabled()
      await form.getByLabel('Original box observed').selectOption('no')
    }
    await form.getByLabel('Confirm variant').fill('Wrong edition')
    await consent.check()
    await expect(confirm).toBeDisabled()
    await form.getByLabel('Confirm variant').fill('Edition B')
    await expect(consent).not.toBeChecked()
    await expect(confirm).toBeDisabled()
    await consent.check()
    await confirm.click()
    const history = page.getByRole('region',{name:'Custody history'})
    await expect(history).toContainText(reviewId)
    await expect(history.getByRole('link',{name:'Open finished item inspections'})).toHaveAttribute('href','#inventory/finished/'+source.positionId)
    if (set) await expect(history).toContainText('No box')
    await expect(records).toContainText('One finished unit is reserved for this buyer.')
    await expect(records).toContainText('Physical inspection required.')
    await expect(records.getByRole('button',{name:/pick|pack|return/i})).toHaveCount(0)
  })
}

test('a finished-only parcel keeps its version through cancellation but its packing slip becomes historical', async ({ page }) => {
  const id = '71061'
  const parcel = { id: randomUUID(), label: 'TRAIN-PARCEL-04', toteCode: 'TRAIN-TOTE', packVersion: 2,
    packedQuantity: 1, handoffEventId: null }
  const item: Schema['FinishedFulfillmentSource'] = {
    inventoryId: '10101', eventId: randomUUID(), positionId: randomUUID(), locationId: randomUUID(), binCode: 'FIN-03',
    bindingId: randomUUID(), reserved: true, inspectionRequired: false, review: false,
    pickId: randomUUID(), toteCode: parcel.toteCode, packId: randomUUID(), parcelId: parcel.id, parcelLabel: parcel.label,
    catalog: { id: randomUUID(), revision: 1, itemType: 'set', itemNumber: 'HALL-100', name: 'Training hall',
      variant: null, colorId: null, colorState: 'not-applicable', condition: 'used', completeness: 'complete',
      source: 'Training catalog', license: 'operator-owned', mapping: 'confirmed', integrationEligible: true },
    setContents: { includesBox: false, includesInstructions: true }
  }
  const slip: Schema['ShippingDocumentRow'] = { id: randomUUID(), kind: 'packing', format: 'Letter',
    parcelId: parcel.id, orderRevision: 1, packVersion: parcel.packVersion, addressReviewId: null,
    issuedAt: new Date().toISOString(), digest: 'a'.repeat(64), postageId: null, carrier: null, service: null,
    purchaseReference: null, actualCost: null, currency: null, trackingNumber: null, labelAvailable: false }
  let revision = 1
  await page.route(url => url.pathname === '/api/v1/fulfillment/orders/' + id + '/shipping', async route => {
    const response = await route.fetch()
    expect(response.status()).toBe(200)
    const page: Schema['FulfillmentShippingPage'] = await response.json()
    await route.fulfill({ response, json: { ...page, revision, addressReviewId: null, shippingEligible: true,
      finished: [item], parcels: [parcel], pickLines: [], documents: [slip], nextBefore: null } })
  })
  await page.goto('/#fulfillment/' + id + '/shipping')
  await signIn(page)
  const issue = page.getByRole('button', { name: 'Issue packing slip' })
  const history = page.getByRole('region', { name: 'Issued documents' })
  await expect(issue).toBeEnabled()
  await expect(history).toContainText(parcel.label)
  await expect(history).not.toContainText('Historical copy only')
  revision++
  item.eventId = randomUUID()
  item.review = true
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(history).toContainText('Historical copy only')
  await expect(issue).toBeDisabled()
  await expect(page.getByText('Resolve the finished item review before issuing a packing slip.')).toBeVisible()
})

test('records and reconfirms purchased postage against every finished buyer in a mixed parcel', async ({page}) => {
  const id = '71061', shippingPath = '/api/v1/fulfillment/orders/' + id + '/shipping'
  const parcel = {id:randomUUID(), label:'TRAIN-MIXED', toteCode:'TRAIN-TOTE', packedQuantity:3, packVersion:7, handoffEventId:null}
  const catalog: Schema['CatalogRow'] = {id:randomUUID(), revision:1, itemType:'part', itemNumber:'TRAIN-52',
    name:'Training build', condition:'used', completeness:'complete', colorId:1, colorState:'known', variant:null,
    source:'Training catalog', license:'operator-owned', mapping:'confirmed', integrationEligible:true}
  const sources: Schema['FinishedFulfillmentSource'][] = ['8101','8102'].map(inventoryId => ({
    inventoryId, positionId:randomUUID(), locationId:randomUUID(), eventId:randomUUID(), bindingId:randomUUID(),
    pickId:randomUUID(), packId:randomUUID(), catalog, binCode:'BIN-01', toteCode:parcel.toteCode,
    parcelId:parcel.id, parcelLabel:parcel.label, reserved:true, review:false, inspectionRequired:false }))
  type Command = Schema['ParcelPostageCommand']
  type Pack = Schema['FinishedPostagePack']
  const proof = (): Pack[] => sources.map(s => ({ packId:s.packId!, positionId:s.positionId, eventId:s.eventId, bindingId:s.bindingId }))
  const docs: Schema['ShippingDocumentRow'][] = [], posts: Command[] = [], otherWrites: string[] = []
  let supported = false, incomplete = false
  let allowPage: (() => void) | undefined
  const earlier = new Promise<void>(resolve => { allowPage = resolve })
  const before = randomUUID()
  page.on('request', req => {
    const path = new URL(req.url()).pathname
    if (path.startsWith('/api/v1/fulfillment/') && req.method() === 'POST' && path !== '/api/v1/fulfillment/postage') otherWrites.push(path)
  })
  await page.route(url => url.pathname === shippingPath, async route => {
    expect(route.request().headers()['x-brickvault-finished-postage']).toBe('1')
    const paging = new URL(route.request().url()).searchParams.has('before')
    const response = await route.fetch({url: new URL(shippingPath, route.request().url()).href})
    const value: Schema['FulfillmentShippingPage'] = await response.json()
    if (paging) await earlier
    const headers = {...response.headers()}
    if (supported) headers['x-brickvault-finished-postage'] = '1'
    else delete headers['x-brickvault-finished-postage']
    await route.fulfill({response, headers, json:{...value, orderId:id, revision:2, addressReviewId:null,
      shippingEligible:true, destination:{recipient:'Training buyer', full:'Training address', countryCode:'US'},
      parcels:[parcel], finished:sources.map((s,i) => incomplete && i === 1 ? {...s, bindingId:undefined} : s),
      pickLines:[], documents:paging ? [] : docs, nextBefore:!paging && parcel.packVersion === 7 ? before : null}})
  })
  await page.route(url => url.pathname === '/api/v1/fulfillment/postage', async route => {
    const cmd: Command = route.request().postDataJSON()
    expect(route.request().headers()['x-brickvault-finished-postage']).toBe('1')
    expect(cmd).toMatchObject({orderId:id, parcelId:parcel.id, expectedPackVersion:7, expectedRevision:2, destinationConfirmed:true})
    expect(cmd.finishedPacks).toHaveLength(2)
    expect(cmd.finishedPacks).toEqual(expect.arrayContaining(proof()))
    posts.push(cmd)
    docs.unshift({id:cmd.commandId, parcelId:parcel.id, kind:'postage', packVersion:7, format:'Letter', orderRevision:2,
      addressReviewId:null, issuedAt:new Date().toISOString(), digest:'a'.repeat(64), postageId:posts[0].commandId,
      carrier:'Training Carrier', service:'Tracked', purchaseReference:'POST-01', actualCost:5.25, currency:'USD',
      trackingNumber:'TRAIN-TRACK-9101', labelAvailable:false, finishedPacks:[...cmd.finishedPacks!].reverse()})
    await route.fulfill({json:{commandId:cmd.commandId, entityId:cmd.commandId, kind:'fulfillment-postage', correlationId:randomUUID(), revision:1}})
  })
  await page.goto('/#fulfillment/' + id + '/shipping')
  await signIn(page)
  const panel = page.getByRole('region',{name:'Postage and tracking'}), history = page.getByRole('region',{name:'Issued documents'})
  const refresh = page.getByRole('button',{name:'Refresh', exact:true}).first()
  const confirm = panel.getByRole('checkbox'), save = panel.getByRole('button',{name:'Record purchased postage'})
  await expect(panel).toContainText('Recording postage for finished items is unavailable')
  await expect(save).toHaveCount(0)
  supported = true
  await refresh.click()
  await panel.getByLabel('Carrier',{exact:true}).fill('Training Carrier')
  await panel.getByLabel('Service').fill('Tracked')
  await panel.getByLabel('Purchase reference').fill('POST-01')
  await panel.getByLabel('Tracking number').fill('TRAIN-TRACK-9101')
  await panel.getByLabel('Actual postage').fill('5.00')
  await confirm.check()
  await panel.getByLabel('Actual postage').fill('5.25')
  await expect(confirm).not.toBeChecked()
  await expect(save).toBeDisabled()
  await confirm.check()
  await save.click()
  const reuse = panel.getByRole('button',{name:'Confirm existing postage'})
  await expect(reuse).toBeVisible()
  await expect(history).not.toContainText('Historical copy only')
  await confirm.check()
  sources[0].eventId = randomUUID()
  await refresh.click()
  await expect(history).toContainText('Historical copy only')
  const choice = panel.getByLabel('Postage record')
  await expect(choice).toHaveValue('')
  await choice.selectOption(posts[0].commandId)
  await expect(reuse).toBeDisabled()
  await confirm.check()
  await reuse.click()
  await expect(history.getByRole('listitem')).toHaveCount(2)
  expect(posts[1].existingPostageId).toBe(posts[0].commandId)
  expect(posts[1].finishedPacks).not.toEqual(posts[0].finishedPacks)
  await expect(history.getByRole('listitem').first()).not.toContainText('Historical copy only')
  await expect(history.getByRole('listitem').last()).toContainText('Historical copy only')
  // Only the receipt line changes while history is in flight. Do not
  // keep the old postage confirmation or merge two parcel versions.
  await confirm.check()
  const older = page.waitForRequest(req => new URL(req.url()).searchParams.get('before') === before)
  await history.getByRole('button',{name:'Earlier documents'}).click()
  await older
  await expect(reuse).toBeDisabled()
  parcel.packVersion++
  parcel.packedQuantity++
  allowPage!()
  await expect(history.getByText(/Historical copy only/)).toHaveCount(2)
  await expect(confirm).not.toBeChecked()
  await expect(choice).toHaveValue('')
  await expect(save).toBeDisabled()
  sources[1].review = true
  await refresh.click()
  await expect(panel).toContainText('Review the finished buyer reservation')
  await expect(reuse).toHaveCount(0)
  incomplete = true
  await refresh.click()
  await expect(page.getByRole('alert').filter({hasText:'could not verify the server response'}).first()).toBeVisible()
  await expect(panel).toHaveCount(0)
  expect(posts).toHaveLength(2)
  expect(otherWrites).toEqual([])
})

test('reviews the accepted packed price by purchase and discards conflicting, stale and cancelled previews', async ({ page }) => {
  const orderId = '71061', path = '/api/v1/fulfillment/orders/' + orderId
  const parcel = { id: randomUUID(), label: 'TRAIN-PACK', toteCode: 'TRAIN-TOTE', handoffEventId: null, packedQuantity: 1, packVersion: 1 }
  const source: Schema['FinishedFulfillmentSource'] = { positionId: randomUUID(), inventoryId: '9007199254741011',
    eventId: randomUUID(), bindingId: randomUUID(), locationId: randomUUID(), binCode: 'FIN-03', reserved: true,
    inspectionRequired: false, review: false, packId: randomUUID(), parcelId: parcel.id, parcelLabel: parcel.label,
    pickId: randomUUID(), toteCode: parcel.toteCode, catalog: { id: randomUUID(), revision: 1, itemType: 'part',
      itemNumber: 'S-1', colorId: 1, colorState: 'known', condition: 'used', variant: null, name: 'Sample build',
      completeness: 'complete', source: 'Fixture', license: 'operator-owned', mapping: 'confirmed', integrationEligible: true } }
  const good: Schema['FinishedOrderShares'] = { orderId, orderRevision: 1, custodyVersion: 3, inventoryId: source.inventoryId,
    positionId: source.positionId, eventId: source.eventId, bindingId: source.bindingId, packId: source.packId!,
    parcelId: parcel.id, currency: 'USD', merchandise: '12.3456', unallocated: '0', reason: 'allocated',
    purchases: [{ purchaseId: randomUUID(), purchaseReference: 'Training A', materialMinor: '15.003', share: '9.2592' },
      { purchaseId: randomUUID(), purchaseReference: 'Training B', materialMinor: '5.001', share: '3.0864' }] }
  let response = good, cancelled = false, calls = 0, writes = 0
  let releaseRead: (() => void) | undefined, delayRead = false
  page.on('request', request => {
    if (request.method() !== 'GET' && new URL(request.url()).pathname.startsWith(path)) writes++
  })
  await page.route(url => url.pathname === path, async route => {
    const original = await route.fetch(), detail: Schema['FulfillmentOrderDetail'] = await original.json()
    Object.assign(detail.order, { revision: 1, pickup: false, providerStatus: cancelled ? 'CANCELLED' : 'PAID', nextAction: 'review-line' })
    detail.lines = [{ ...detail.lines[0], quantity: 1, shortfall: 0, reserved: 1, inventoryId: source.inventoryId,
      sources: [], finished: { ...source, review: cancelled }, unitPrice: '12.3456', currencyCode: 'USD' }]
    await route.fulfill({response: original, json: detail})
  })
  await page.route(url => url.pathname === path + '/custody', async route => {
    const original = await route.fetch(), custody: Schema['FulfillmentCustodyPage'] = await original.json()
    Object.assign(custody, { orderRevision: 1, version: 3, current: !cancelled, providerStatus: cancelled ? 'CANCELLED' : 'PAID',
      parcels: [parcel], finished: [{ ...source, review: cancelled }] })
    await route.fulfill({response: original, json: custody})
  })
  await page.route(url => url.pathname === path + '/finished/' + source.packId + '/sale-shares', async route => {
    calls++
    expect(route.request().method()).toBe('GET')
    expect(route.request().headers()['x-workspace-id']).toBeTruthy()
    expect(route.request().headers()['x-brickvault-finished-fulfillment']).toBe('3')
    if (delayRead) await new Promise<void>(resolve => { releaseRead = resolve })
    await route.fulfill({json: response})
  })
  await page.goto('/#fulfillment/' + orderId + '/custody')
  await signIn(page)
  const button = page.getByRole('button', {name:'Review sale by purchase'}), panel = page.getByRole('region', {name:'Sale by purchase'})
  const refresh = page.getByRole('button', {name:'Refresh', exact:true})
  await expect(button).toBeVisible()
  expect(calls).toBe(0)
  await button.click()
  await expect(panel).toContainText('Accepted unit price USD 12.3456')
  await expect(panel.getByRole('link', {name:'Training A'})).toHaveAttribute('href', '#receiving/' + good.purchases[0].purchaseId)
  await expect(panel).toContainText('0.15003')
  await expect(panel).toContainText('Estimated share USD 9.2592')
  await expect(panel).toContainText('Estimated share USD 3.0864')
  await refresh.click()
  await expect(panel).toHaveCount(0)
  await expect(button).toBeVisible()
  expect(calls).toBe(1)
  for (const bad of [{ ...good, eventId: randomUUID() }, { ...good, merchandise: '12.34' },
      { ...good, purchases: [good.purchases[0]] }]) {
    response = bad
    await button.click()
    await expect(panel.getByRole('alert')).toBeVisible()
    await expect(panel.getByRole('link')).toHaveCount(0)
    await page.getByRole('button', {name:'Hide sale by purchase'}).click()
  }
  response = {...good, reason: 'unverified-source', purchases: [], unallocated: good.merchandise}
  await button.click()
  await expect(panel).toContainText('Unallocated USD 12.3456')
  await expect(panel).toContainText('could not be traced')
  await expect(panel.getByRole('link')).toHaveCount(0)
  await page.getByRole('button', {name:'Hide sale by purchase'}).click()
  delayRead = true
  await button.click()
  await expect.poll(() => !!releaseRead).toBe(true)
  cancelled = true
  await refresh.click()
  releaseRead!()
  await expect(page.getByRole('region', {name:'Order custody'})).toContainText('CANCELLED')
  await expect(panel).toHaveCount(0)
  await expect(button).toHaveCount(0)
  expect(writes).toBe(0)
})

test('reviews finished units across order, custody and shipping and rejects mismatched reservation evidence', async ({ page }) => {
  const orderId = '71061', path = '/api/v1/fulfillment/orders/' + orderId
  const reserved: Schema['FinishedFulfillmentSource'] = { inventoryId: '9007199254740993', eventId: randomUUID(),
    positionId: randomUUID(), locationId: randomUUID(), bindingId: randomUUID(), binCode: 'FIN-A01',
    reserved: true, inspectionRequired: true, review: true }
  const waiting: typeof reserved = { ...reserved, inventoryId: '9223372036854775807', eventId: randomUUID(),
    bindingId: randomUUID(), positionId: randomUUID(), reserved: false, inspectionRequired: false, review: false }
  const sources = [reserved, waiting]
  let disagree = false, mixed = false, invalidQuantity = false
  let delayOlder = true
  let releaseOlder!: () => void
  const older = new Promise<void>(resolve => { releaseOlder = resolve })
  await page.route(url => url.pathname === path, async route => {
    expect(route.request().headers()['x-brickvault-finished-fulfillment']).toBe('3')
    const response = await route.fetch()
    const detail: Schema['FulfillmentOrderDetail'] = await response.json()
    const template = detail.lines[0]
    detail.lines = sources.map(source => ({ ...template, inventoryId: source.inventoryId,
      itemNumber: source.reserved ? 'HALL-100' : 'HALL-200', quantity: 2,
      reserved: Number(source.reserved), shortfall: invalidQuantity ? 0 : 2 - Number(source.reserved),
      reason: null, sources: [], finished: source }))
    await route.fulfill({ response, json: detail })
  })
  await page.route(url => url.pathname === path + '/custody', async route => {
    expect(route.request().headers()['x-brickvault-finished-fulfillment']).toBe('3')
    const response = await route.fetch()
    const custody: Schema['FulfillmentCustodyPage'] = await response.json()
    custody.finished = [waiting, disagree ? { ...reserved, eventId: randomUUID() } : reserved]
    await route.fulfill({ response, json: custody })
  })
  await page.route(url => url.pathname === path + '/shipping', async route => {
    expect(route.request().headers()['x-brickvault-finished-fulfillment']).toBe('3')
    const url = new URL(route.request().url())
    const paging = url.searchParams.has('before')
    // This synthetic cursor belongs only to the fixture. Derive both replies
    // from the real first page before introducing a conflicting source.
    url.searchParams.delete('before')
    const response = await route.fetch({ url: url.href })
    expect(response.status()).toBe(200)
    const shipping: Schema['FulfillmentShippingPage'] = await response.json()
    if (paging && delayOlder) {
      await older
      await route.fulfill({ status: 503, json: {} })
      return
    }
    shipping.nextBefore = mixed && !paging ? randomUUID() : null
    shipping.finished = sources
    shipping.pickLines = mixed ? [{ lotId: paging ? reserved.inventoryId : '114', positionId: randomUUID(), bin: 'R-01',
      item: 'LAB-114', name: 'Fixture plate', color: 0, condition: 'U', quantity: 1, variantDetails: '' }] : []
    await route.fulfill({ response, json: shipping })
  })
  const writes: string[] = []
  page.on('request', req => {
    if (req.method() !== 'GET' && new URL(req.url()).pathname.startsWith('/api/v1/fulfillment/')) writes.push(req.url())
  })
  await page.goto('/#fulfillment/' + orderId)
  await signIn(page)
  const lines = page.getByRole('region', { name: 'Order lines' })
  const held = lines.getByRole('article').filter({ hasText: reserved.inventoryId })
  await expect(held).toContainText('2 ordered · 1 reserved · 1 unbacked')
  await expect(held.getByRole('link', { name: 'Inspect finished item' })).toHaveAttribute('href', '#inventory/finished/' + reserved.positionId)
  await expect(held.getByRole('link', { name: 'Bin FIN-A01' })).toHaveAttribute('href', '#locations/' + reserved.locationId)
  await expect(lines.getByRole('article').filter({ hasText: waiting.inventoryId })).toContainText('Waiting for this finished unit.')
  await page.getByRole('link', { name: 'Picking, packing and recovery' }).click()
  const finished = page.getByRole('region', { name: 'Finished item reservations' })
  await expect(finished).toContainText('Buyer reservation under review.')
  await expect(finished).toContainText('Physical inspection required.')
  await expect(finished.getByRole('button')).toHaveCount(0)
  await expect(page.getByRole('region', { name: 'Pick by bin' })).toHaveCount(0)
  disagree = true
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('The order and custody records disagree.')
  await expect(finished).toHaveCount(0)
  disagree = false
  await page.getByRole('button', { name: 'Refresh custody' }).click()
  await expect(finished).toContainText(reserved.inventoryId)
  await page.getByRole('link', { name: 'Documents and shipping' }).click()
  const shipment = page.getByRole('region', { name: 'Finished items for this shipment' })
  await expect(shipment).toContainText('One finished unit is reserved for this buyer.')
  await expect(shipment).toContainText('Waiting for this finished unit.')
  const documents = page.getByRole('region', { name: 'Print documents' })
  await expect(documents).toContainText('There are no pick-list lines.')
  await expect(documents.getByRole('button', { name: 'Issue pick list' })).toHaveCount(0)
  mixed = true
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(documents).toContainText('The pick list covers receipt stock.')
  await expect(documents.getByRole('button', { name: 'Issue pick list' })).toBeVisible()
  const earlier = page.getByRole('button', { name: 'Earlier documents' })
  const pick = documents.getByRole('button', { name: 'Issue pick list' })
  const pending = page.waitForRequest(request => request.url().includes('/shipping?before='))
  await earlier.click()
  await pending
  await expect(pick).toBeDisabled()
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(pick).toBeEnabled()
  const late = page.waitForResponse(response => response.url().includes('/shipping?before='))
  releaseOlder()
  await late
  await expect(pick).toBeEnabled()
  delayOlder = false
  await earlier.click()
  await expect(page.getByRole('alert').filter({hasText:'could not verify the server response'}).first()).toBeVisible()
  await expect(documents).toHaveCount(0)
  await page.getByRole('alert').getByRole('button', { name: 'Refresh' }).click()
  await expect(pick).toBeEnabled()
  invalidQuantity = true
  await page.getByRole('link', { name: 'Order details', exact: true }).click()
  await expect(page.getByRole('alert').filter({hasText:'could not verify the server response'}).first()).toBeVisible()
  await expect(lines).toHaveCount(0)
  expect(writes).toEqual([])
})


test('opens an exact order outside the current page and returns to the same filtered queue after picking review', async ({ page }) => {
  // Use the real queue's page-size option to exercise multiple pages in the four-order fixture.
  await page.route(/\/api\/v1\/fulfillment\/orders\?/, route => {
    const url = new URL(route.request().url())
    url.searchParams.set('limit', '1')
    return route.continue({ url: url.href })
  })
  await page.goto('/#fulfillment')
  await signIn(page)
  const queues = page.getByRole('navigation', { name: 'Fulfillment queues' })
  const queue = page.getByRole('region', { name: 'Orders in queue' })
  await queues.getByRole('button', { name: /Needs review/ }).click()
  await expect(queue.getByRole('heading', { name: 'Needs review' })).toBeVisible()
  await expect(queue.getByRole('link')).toHaveCount(1)
  const firstPage = await queue.getByRole('link').innerText()
  await queue.getByRole('button', { name: 'More orders' }).click()
  await expect(queue.getByRole('link')).toHaveCount(1)
  await expect(queue.getByRole('link')).not.toHaveText(firstPage)
  const secondPage = await queue.getByRole('link').innerText()
  const wanted = secondPage === 'Order 71061' ? '71062' : '71061'
  const lookup = page.getByRole('search', { name: 'Find fulfillment order' })
  await lookup.getByLabel('Order number').fill(wanted)
  await lookup.getByRole('button', { name: 'Find order' }).click()
  await expect(page.getByRole('region', { name: 'Order overview' })).toContainText('Order ' + wanted)
  await page.getByRole('link', { name: 'Picking, packing and recovery' }).click()
  await expect(page.getByRole('heading', { name: 'Order ' + wanted + ' custody' })).toBeVisible()
  await page.getByRole('link', { name: 'Order ' + wanted, exact: true }).click()
  await page.route(/\/api\/v1\/fulfillment\/orders\?/, route => route.fulfill({ status: 503 }), { times: 1 })
  await page.getByRole('link', { name: 'All fulfillment orders' }).click()
  await expect(queue.getByRole('alert')).toBeVisible()
  await expect(queues.locator('strong')).toHaveText(['—', '—', '—', '—', '—', '—'])
  await expect(queue.getByRole('link')).toHaveCount(0)
  await queue.getByRole('button', { name: 'Retry' }).click()
  await expect(queues.getByRole('button', { name: /Needs review/ })).toHaveAttribute('aria-pressed', 'true')
  await expect(queue.getByRole('link')).toHaveText(secondPage)
  await queue.getByRole('button', { name: 'Previous orders' }).click()
  await expect(queue.getByRole('link')).toHaveText(firstPage)
  await page.getByRole('button', { name: 'Sign out' }).click()
  await signIn(page)
  await expect(queues.getByRole('button', { name: /All orders/ })).toHaveAttribute('aria-pressed', 'true')
  await expect(lookup.getByLabel('Order number')).toHaveValue('')
})

test('rejects invalid numbers locally and distinguishes an unavailable read from an unknown order', async ({ page }) => {
  await page.goto('/#fulfillment')
  await signIn(page)
  const lookup = page.getByRole('search', { name: 'Find fulfillment order' })
  const number = lookup.getByLabel('Order number')
  let detailReads = 0
  page.on('request', request => {
    if (/\/fulfillment\/orders\/\d+$/.test(request.url())) ++detailReads
  })
  for (const invalid of ['71061.5', '0', '9223372036854775808', '71061000000000000000']) {
    await number.fill(invalid)
    await lookup.getByRole('button', { name: 'Find order' }).click()
    await expect(number).toHaveAttribute('aria-invalid', 'true')
    await expect(lookup.getByRole('alert')).toBeVisible()
  }
  expect(detailReads).toBe(0)
  const unknown = '9223372036854775807'
  await page.route('**/api/v1/fulfillment/orders/' + unknown, route => route.fulfill({ status: 503, body: '' }), { times: 1 })
  await number.fill(unknown)
  await number.press('Enter')
  await expect(page.getByRole('alert')).toContainText('Could not read order ' + unknown)
  await expect(page.getByRole('region', { name: 'Order overview' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Refresh order' }).click()
  await expect(page.getByRole('alert')).toContainText('Order ' + unknown + ' has not been recorded in this workspace.')
  expect(detailReads).toBe(2)
})

test('finds a pickup and confirms a corrected destination across a lost response and reload', async ({ page }) => {
  await page.goto('/#fulfillment')
  await signIn(page)
  const queues = page.getByRole('navigation',{name:'Fulfillment queues'})
  await queues.getByRole('button',{name:/Local pickup/}).click()
  const register = page.getByRole('region',{name:'Orders in queue'})
  await expect(register.getByRole('link')).toHaveCount(1)
  await register.getByRole('link',{name:'Order 71062'}).click()
  await expect(page.getByText('Local pickup requires operator review.')).toBeVisible()
  await page.getByRole('link',{name:'All fulfillment orders'}).click()
  await queues.getByRole('button',{name:/All orders/}).click()
  await register.getByRole('link',{name:'Order 71063'}).click()
  const terms = page.getByRole('region',{name:'Shipping and payment'})
  await expect(terms).toContainText('Changed since earlier intake')
  await terms.getByRole('button',{name:'Record address correction'}).click()
  await terms.getByLabel('Complete address').fill('15 Fixture Park\nExample Borough')
  await terms.getByLabel('Decision reason').fill('Confirmed the address against fictional buyer instructions')
  let writes = 0
  await page.route('**/api/v1/fulfillment/commands/*', route => route.abort('connectionreset'), {times:1})
  await page.route('**/api/v1/fulfillment/address-reviews', async route => {
    writes++
    const result = await route.fetch()
    expect(result.status()).toBe(200)
    await result.dispose()
    await route.abort('connectionreset')
  }, {times:1})
  await terms.getByRole('button',{name:'Confirm address decision'}).click()
  const pending = page.getByRole('region',{name:'Pending fulfillment command'})
  await expect(pending).toBeVisible()
  await expect(terms).toContainText('Approved destination')
  await page.reload()
  await expect(pending).toBeVisible()
  expect(await page.evaluate(() => Object.entries(localStorage).filter(([key])=>key.startsWith('bv2:fulfillment:'))
    .some(([,value])=>value.includes('Fixture Park') || value.includes('buyer instructions')))).toBe(false)
  await pending.getByRole('button',{name:'Check saved command'}).click()
  await expect(pending).toHaveCount(0)
  await expect(terms).toContainText('15 Fixture Park')
  const timeline = page.getByRole('region',{name:'Order timeline'})
  await expect(timeline.getByRole('listitem').filter({hasText:'address · correct'})).toHaveCount(1)
  await expect(page.getByRole('region',{name:'Order lines'})).toContainText('LAB-TRAIN')
  expect(writes).toBe(1)
  await page.setViewportSize({width:390,height:844})
  await audit(page)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})
