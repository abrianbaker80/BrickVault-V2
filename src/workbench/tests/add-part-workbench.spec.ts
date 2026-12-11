import { expect as configured, type Page, type Request } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { signIn, audit } from './bin-fixture'
import { test } from './trusted'

const expect = configured.configure({ timeout: 25000 })
const part = 'TRAINING-INTAKE-PART'
const figure = 'TRAINING-INTAKE-FIG'

test('recovers and deliberately reprints a saved Add Part minifigure label', async ({ page }) => {
  test.setTimeout(150000)
  await page.goto('/#add-part')
  await signIn(page)
  const batch = page.getByRole('combobox', { name: 'Purchase or batch', exact: true })
  await batch.selectOption({ label: 'Add Part label batch · 3 remaining' })
  const identity = page.getByRole('region', { name: 'Item identity' })
  await identity.getByRole('combobox', { name: 'Item type' }).selectOption('minifigure')
  await identity.getByRole('textbox', { name: 'Search catalog' }).fill(figure)
  await identity.getByRole('list', { name: 'Catalog matches' }).getByRole('button', { name: new RegExp(figure) }).click()
  await page.getByRole('spinbutton', { name: 'Quantity', exact: true }).fill('1')
  const destination = page.getByRole('region', { name: 'Destination bin' })
  await destination.getByRole('group', { name: 'Ranked bins' }).getByRole('button', { name: /^AP-B01/ }).click()
  const label = page.getByRole('group', { name: 'Label after receiving' })
  await label.getByRole('combobox', { name: 'Minifigure label after saving' }).selectOption('queued')
  await label.getByRole('combobox', { name: 'Label station', exact: true }).selectOption({ label: 'Training intake bench · Online' })
  await label.getByRole('textbox', { name: 'Bag notes (optional)' }).fill('Fictional accessories inspected')
  await label.getByRole('textbox', { name: 'Selling price (optional)' }).fill('12.50')
  await label.getByRole('textbox', { name: 'Price currency (optional)' }).fill('USD')

  let issuedReceipt = ''
  await page.route('**/receiving/intake/receipts/*/label', async route => {
    const response = await route.fetch()
    expect(response.ok(), await response.text()).toBe(true)
    issuedReceipt = (await response.json()).receiptId
    await response.dispose()
    await route.abort('connectionreset')
  }, { times: 1 })
  await page.getByRole('button', { name: 'Save 1 to AP-B01', exact: true }).click()
  const saved = page.getByRole('region', { name: 'Last Add Part save' })
  await expect(saved).toContainText('Stock saved. Read the saved label request to continue.')
  await saved.getByRole('button', { name: 'Review saved minifigure label' }).click()
  const receipt = page.getByRole('combobox', { name: 'Minifigure receipt', exact: true })
  await expect(receipt).toHaveValue(issuedReceipt)
  const { workspaceId, csrfToken } = await (await page.request.get('/api/v1/session')).json()
  const headers = { Origin: new URL(page.url()).origin, 'X-CSRF-Token': csrfToken, 'X-Workspace-Id': workspaceId }
  const workspace = await (await page.request.get('/api/v1/workspace', { headers })).json()
  const original = workspace.catalog.find((entry: { itemNumber: string }) => entry.itemNumber === figure)
  const edit = await page.request.post('/api/v1/catalog', { headers, data: {
    commandId: randomUUID(), id: original.id, expectedRevision: original.revision, itemType: 'part',
    itemNumber: figure, name: 'Edited training part', variant: null, colorId: 7, colorState: 'known',
    condition: 'used', completeness: 'complete', source: 'Fictional catalog correction',
    license: 'operator-owned', mapping: 'confirmed',
  } })
  expect(edit.status(), await edit.text()).toBe(200)
  await page.reload()

  await page.getByText('Saved minifigure labels', { exact: true }).click()
  const historical = receipt.getByRole('option', { name: /Recorded catalog revision 1/ })
  await expect(historical).toHaveAttribute('value', issuedReceipt)
  await expect(historical).not.toContainText('Edited training part')
  await receipt.selectOption(issuedReceipt)
  const tools = page.locator('details.receipt-tools')
  await expect(tools).toContainText('Held for the print queue')
  await expect(tools).toContainText('Bag notes · Fictional accessories inspected')
  const printHeld = tools.getByRole('button', { name: 'Print held label', exact: true })
  const media = tools.getByRole('checkbox', { name: /I verified that 2.25 × 1.25 in labels are loaded/ })
  await expect(printHeld).toBeDisabled()
  await media.check()
  await printHeld.click()
  await expect(tools).toContainText('Submitted to printer')
  await expect(tools.getByRole('button', { name: 'Print same label again' })).toHaveCount(0)
  const inspection = tools.getByRole('textbox', { name: 'Printer inspection note' })
  await inspection.fill('Fictional station reported no paper output')
  await tools.getByRole('button', { name: 'Confirm no label printed' }).click()
  await expect(tools).toContainText('No output confirmed')
  await tools.getByRole('combobox', { name: 'Label mode' }).selectOption('direct')
  await tools.getByRole('combobox', { name: 'Label station', exact: true }).selectOption({ label: 'Training intake bench · Online' })
  const reprint = tools.getByRole('button', { name: 'Print same label again' })
  await expect(reprint).toBeDisabled()
  await media.check()
  await reprint.click()
  await expect(tools).toContainText('Submitted to printer')
  await inspection.fill('Fictional station confirmed the original bag label')
  await tools.getByRole('button', { name: 'Confirm printed label' }).click()
  await expect(tools).toContainText('Printed output confirmed')
})

async function fakeCamera(page: Page) {
  await page.addInitScript(() => {
    const state = { releases: 0 }
    Object.defineProperty(window, 'testBenchCamera', { value: state })
    navigator.mediaDevices.enumerateDevices = async () => [
      { deviceId: 'other', kind: 'videoinput', label: 'Integrated camera', groupId: 'internal', toJSON: () => ({}) },
      { deviceId: 'ipevo', kind: 'videoinput', label: 'IPEVO V4K', groupId: 'bench', toJSON: () => ({}) },
    ]
    navigator.mediaDevices.getUserMedia = async constraints => {
      const video = constraints?.video as MediaTrackConstraints
      if ((video.deviceId as ConstrainDOMStringParameters)?.exact !== 'ipevo') throw new Error('Unexpected camera selection')
      const canvas = document.createElement('canvas')
      canvas.width = 640; canvas.height = 480
      const paint = canvas.getContext('2d')!
      const draw = () => {
        paint.fillStyle = '#32483f'; paint.fillRect(0, 0, 640, 480)
        paint.fillStyle = '#507a68'; paint.fillRect(260, 180, 120, 120)
      }
      draw()
      const stream = canvas.captureStream(12)
      const track = stream.getVideoTracks()[0]
      Object.defineProperty(track, 'label', { value: 'IPEVO V4K' })
      const timer = window.setInterval(draw, 100)
      const stop = track.stop.bind(track)
      track.stop = () => { state.releases++; window.clearInterval(timer); stop() }
      return stream
    }
  })
}

test('runs the repeat intake loop and recovers the exact stock save after a lost response', async ({ page }, info) => {
  test.setTimeout(180000)
  await fakeCamera(page)
  await page.setViewportSize({ width: 1280, height: 720 })
  await page.goto('/#add-part')
  await signIn(page)
  const session = page.getByRole('region', { name: 'Intake session' })
  const batch = session.getByRole('combobox', { name: 'Purchase or batch' })
  const capture = page.getByRole('region', { name: 'Capture bench' })
  const station = capture.getByRole('combobox', { name: 'Intake workstation' })
  const identity = page.getByRole('region', { name: 'Item identity' })
  const catalogSearch = identity.getByRole('textbox', { name: 'Search catalog' })
  const count = page.getByRole('region', { name: 'Count and pricing' })
  const qty = count.getByRole('spinbutton', { name: 'Quantity' })
  const cost = count.getByRole('textbox', { name: /Cost per piece/ })
  const placement = page.getByRole('region', { name: 'Destination bin' })
  const footer = page.getByRole('group', { name: 'Add Part actions' })
  const saved = page.getByRole('region', { name: 'Last Add Part save' })

  await batch.selectOption({ label: 'December workbench batch · 14 remaining' })
  await station.selectOption({ label: 'Training intake bench · Online' })
  await session.getByRole('checkbox', { name: 'Keep current part after save' }).check()
  await capture.getByRole('button', { name: 'Preview IPEVO camera' }).click()
  const preview = capture.locator('video[aria-label="Live IPEVO camera preview"]')
  await expect(preview).toBeVisible()
  await page.evaluate(() => window.scrollTo(0, 0))
  await expect(capture.getByRole('button', { name: 'Capture item' })).toBeInViewport()
  await preview.evaluate((video: HTMLVideoElement) => video.readyState >= 2
    ? Promise.resolve() : new Promise<void>(resolve => video.addEventListener('loadeddata', () => resolve(), { once: true })))
  const topFrame = await preview.boundingBox()
  const topSave = await footer.boundingBox()
  expect(topFrame && topSave && topFrame.y + topFrame.height <= topSave.y).toBe(true)
  await page.screenshot({ path: info.outputPath('add-part-desktop-top.png') })
  await page.keyboard.press('Control+Shift+C')
  await expect(catalogSearch).toHaveValue(part)
  expect(await page.evaluate(() => (window as unknown as { testBenchCamera: { releases: number } }).testBenchCamera.releases)).toBeGreaterThan(0)
  await expect(identity).toContainText('Camera color suggestion · Blue')
  await expect(identity.getByRole('list', { name: 'Catalog matches' }).getByRole('listitem')).toHaveCount(2)
  await capture.getByRole('button', { name: 'Register TRAINING-UNREGISTERED' }).click()
  const firstCatalog = page.getByRole('dialog', { name: 'New catalog item' })
  await expect(firstCatalog.getByRole('textbox', { name: 'Item number' })).toHaveValue('TRAINING-UNREGISTERED')
  await expect(firstCatalog.getByRole('textbox', { name: 'Name', exact: true })).toHaveValue('Unregistered training piece')
  await firstCatalog.getByRole('button', { name: 'Cancel', exact: true }).click()
  await identity.getByRole('button', { name: /Color 7/ }).click()
  await expect(qty).toBeFocused()
  await expect(identity.getByRole('checkbox', { name: /I verified this item/ })).toHaveCount(0)
  await qty.fill('3')
  await cost.fill('0.005')
  await placement.getByRole('group', { name: 'Ranked bins' }).getByRole('button', { name: /AP-A01/ }).click()
  await expect(footer).toContainText('exact receipt total')
  await expect(footer.getByRole('button', { name: /Save/ })).toBeDisabled()
  await capture.getByRole('button', { name: 'Tare empty scale', exact: true }).click()
  await capture.getByRole('button', { name: 'Count on scale', exact: true }).click({ timeout: 25000 })
  await capture.getByRole('button', { name: 'Confirm 2 inspected pieces' }).click({ timeout: 25000 })
  await expect(qty).toHaveValue('2')
  await expect(count).toContainText('Receipt item cost · USD 0.01')
  const scan = placement.getByRole('textbox', { name: 'Scan or type bin code' })
  await scan.fill('WRONG-BIN')
  await expect(footer.getByRole('button', { name: /Save/ })).toBeDisabled()
  await scan.fill('AP-B01')
  await scan.press('Enter')
  await expect(placement).toContainText('The scanned code belongs to AP-B01. The chosen bin is AP-A01.')
  await expect(footer.getByRole('button', { name: /Save/ })).toBeDisabled()
  await scan.fill('ap-old')
  await scan.press('Enter')
  await expect(placement).toContainText('Printed label ap-old · Current bin AP-A01')
  await count.getByRole('checkbox', { name: 'Create an unpublished draft offer' }).check()
  const salePrice = count.getByRole('textbox', { name: 'Selling price per unit' })
  const saleCurrency = count.getByRole('textbox', { name: 'Selling currency' })
  await salePrice.fill('2.15')
  await saleCurrency.fill('EUR')
  await expect(salePrice).toHaveValue('')
  await expect(footer.getByRole('button', { name: /Save/ })).toBeDisabled()
  await saleCurrency.fill('USD')
  await salePrice.fill('2.15')
  const save = footer.getByRole('button', { name: 'Save 2 to AP-A01', exact: true })
  await expect(save).toBeEnabled()
  await expect(save).toBeInViewport()
  await expect(capture.getByRole('button', { name: 'Capture item' })).toBeInViewport()
  await page.screenshot({ path: info.outputPath('add-part-desktop-controls.png') })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.evaluate(() => window.scrollTo(0, 0))
  await page.screenshot({ path: info.outputPath('add-part-narrow-top.png') })
  await placement.scrollIntoViewIfNeeded()
  await expect(save).toBeInViewport()
  await page.screenshot({ path: info.outputPath('add-part-narrow-controls.png') })
  await page.setViewportSize({ width: 1280, height: 720 })
  const firstSave = page.waitForRequest(request => request.url().endsWith('/receiving/intake/add-part') && request.method() === 'POST')
  await save.click()
  expect((await firstSave).postDataJSON().confirmedLocationCode).toBe('ap-old')
  await expect(saved).toContainText('Unpublished draft offer saved.')
  await expect(batch).toHaveValue(await batch.locator('option').filter({ hasText: 'December workbench batch' }).getAttribute('value') ?? '')
  await expect(catalogSearch).toBeFocused()
  await expect(catalogSearch).toHaveValue(part)
  await expect(identity.getByRole('list', { name: 'Catalog matches' }).getByRole('listitem')).toHaveCount(2)
  await expect(qty).toHaveValue('')
  await expect(cost).toHaveValue('0.005')
  await expect(count.getByRole('checkbox', { name: 'Create an unpublished draft offer' })).not.toBeChecked()

  await identity.getByRole('button', { name: /Color 7/ }).click()
  await expect(qty).toBeFocused()
  await capture.getByRole('button', { name: 'Count on scale', exact: true }).click({ timeout: 25000 })
  await capture.getByRole('button', { name: 'Confirm 2 inspected pieces' }).click({ timeout: 25000 })
  await identity.getByRole('button', { name: /Color 12/ }).click()
  await expect(qty).toHaveValue('')
  await identity.getByRole('button', { name: /Color 7/ }).click()
  await capture.getByRole('button', { name: 'Count on scale', exact: true }).click({ timeout: 25000 })
  await capture.getByRole('button', { name: 'Confirm 2 inspected pieces' }).click({ timeout: 25000 })
  const request = page.waitForRequest(request => request.url().endsWith('/receiving/intake/add-part') && request.method() === 'POST')
  await page.route('**/receiving/intake/add-part', async route => {
    const response = await route.fetch()
    expect(response.ok(), await response.text()).toBe(true)
    await response.dispose()
    await route.abort('connectionreset')
  }, { times: 1 })
  await page.keyboard.press('Control+Enter')
  const original = (await request).postDataJSON()
  expect(original.confirmedLocationCode).toBe('AP-A01')
  const pending = page.getByRole('region', { name: 'Pending confirmations' })
  await expect(pending).toContainText(original.commandId)
  const originalStation = await station.inputValue()
  await page.reload()
  await expect(station).toHaveValue(originalStation)
  await expect(preview).not.toBeVisible()
  await expect(pending).toContainText(original.commandId)
  const recovered = page.waitForRequest(request => request.url().endsWith('/receiving/intake/add-part/' + original.commandId) && request.method() === 'GET')
  await pending.getByRole('button', { name: 'Retry command' }).click()
  await recovered
  await expect(pending).toHaveCount(0)
  await expect(preview).toBeVisible()
  await expect(saved).toContainText('AP-A01')

  const condition = session.getByRole('combobox', { name: 'Condition' })
  await condition.selectOption('new')
  await expect(cost).toHaveValue('')
  await cost.fill('0.07')
  await condition.selectOption('used')
  await expect(cost).toHaveValue('0.005')
  await page.keyboard.press('Control+k')
  await expect(catalogSearch).toBeFocused()
  await catalogSearch.fill('MANUAL-NEW-VARIANT')
  await qty.fill('4')
  await identity.getByRole('button', { name: 'Register catalog variant' }).click()
  const catalog = page.getByRole('dialog', { name: 'New catalog item' })
  await expect(catalog.getByRole('textbox', { name: 'Item number' })).toHaveValue('MANUAL-NEW-VARIANT')
  await catalog.getByRole('textbox', { name: 'Name', exact: true }).fill('Registered part whose name still fits at narrow widths')
  await catalog.getByRole('combobox', { name: 'Color state' }).selectOption('known')
  await catalog.getByRole('spinbutton', { name: 'Color ID' }).fill('7')
  await catalog.getByRole('combobox', { name: 'Completeness' }).selectOption('complete')
  await catalog.getByRole('textbox', { name: 'Catalog source' }).fill('Fictional operator reference')
  await catalog.getByRole('combobox', { name: 'Source license' }).selectOption('operator-owned')
  await catalog.getByRole('combobox', { name: 'Catalog mapping' }).selectOption('confirmed')
  await catalog.getByRole('button', { name: 'Save catalog item' }).click()
  await expect(catalog).toHaveCount(0)
  await expect(catalogSearch).toHaveValue('MANUAL-NEW-VARIANT')
  await expect(qty).toHaveValue('4')
  await condition.selectOption('new')
  await capture.getByRole('button', { name: 'Capture item', exact: true }).click()
  const recapture = page.getByRole('group', { name: 'Capture with unsaved changes' })
  await expect(recapture).toBeVisible()
  await expect(recapture.getByRole('button', { name: 'Continue editing' })).toBeFocused()
  await recapture.getByRole('button', { name: 'Continue editing' }).click()
  await expect(qty).toHaveValue('4')
  await page.keyboard.press('Control+Shift+C')
  await recapture.getByRole('button', { name: 'Discard and capture' }).click()
  await expect(qty).toHaveValue('')
  await expect(identity).toContainText('Camera suggestion · confirm the physical variant.')
  await expect(identity.getByRole('checkbox', { name: /I verified this item/ })).not.toBeChecked()

  await page.setViewportSize({ width: 390, height: 844 })
  await audit(page)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({ path: info.outputPath('add-part-narrow.png'), fullPage: true })

  const shutter = capture.getByRole('button', { name: 'Capture item', exact: true })
  const isCameraCommand = (request: Request) => request.method() === 'POST' &&
    /\/intake-stations\/[^/]+\/jobs$/.test(request.url()) && request.postDataJSON().kind === 'camera_recognition'
  async function prepareSaveAndCapture() {
    await identity.getByRole('checkbox', { name: /I verified this item/ }).focus()
    await page.keyboard.press('Space')
    await expect(capture).toContainText('Camera match confirmed')
    await qty.fill('1')
    await placement.getByRole('group', { name: 'Ranked bins' }).getByRole('button', { name: /AP-B01/ }).click()
    await expect(shutter).toBeEnabled()
    await page.keyboard.press('Control+Shift+C')
    await expect(recapture.getByRole('button', { name: 'Save and capture' })).toBeEnabled()
  }
  async function holdDirectory() {
    let resume!: () => void
    let ready!: () => void
    const pending = new Promise<void>(resolve => { ready = resolve })
    const hold = new Promise<void>(resolve => { resume = resolve })
    await page.route('**/api/v1/intake-stations', async route => {
      ready()
      await hold
      await route.continue()
    })
    return { pending, resume }
  }

  await prepareSaveAndCapture()
  const held = await holdDirectory()
  const freshCapture = page.waitForRequest(isCameraCommand)
  try {
    await recapture.getByRole('button', { name: 'Save and capture' }).click()
    await expect(saved).toContainText('AP-B01')
    await held.pending
    await expect(capture).toContainText('Waiting to start the next capture')
  } finally { held.resume() }
  await freshCapture
  await expect(qty).toHaveValue('')
  await expect(identity).toContainText('Camera suggestion · confirm the physical variant.')
  await expect(identity.getByRole('checkbox', { name: /I verified this item/ })).not.toBeChecked()

  await prepareSaveAndCapture()
  const delayed = await holdDirectory()
  const cameraRequests: Request[] = []
  page.on('request', request => { if (isCameraCommand(request)) cameraRequests.push(request) })
  try {
    await recapture.getByRole('button', { name: 'Save and capture' }).click()
    await delayed.pending
    await expect(capture).toContainText('Waiting to start the next capture')
    await catalogSearch.fill('Manual entry while station reconnects')
    await expect(footer).toContainText('Next capture canceled.')
  } finally { delayed.resume() }
  await expect(shutter).toBeEnabled()
  await expect(catalogSearch).toHaveValue('Manual entry while station reconnects')
  expect(cameraRequests).toHaveLength(0)
})
