import { expect as configured, type Page } from '@playwright/test'
import { signIn, audit } from './bin-fixture'
import { test } from './trusted'

const expect = configured.configure({ timeout: 25000 })
const part = 'TRAINING-INTAKE-PART'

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
  await scan.fill('')
  await count.getByRole('checkbox', { name: 'Create an unpublished draft offer' }).check()
  await count.getByRole('textbox', { name: 'Selling price per unit' }).fill('2.15')
  const save = footer.getByRole('button', { name: 'Save 2 to AP-A01', exact: true })
  await expect(save).toBeEnabled()
  await page.screenshot({ path: info.outputPath('add-part-desktop.png'), fullPage: false })
  await save.click()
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
  const request = page.waitForRequest(request => request.url().endsWith('/receiving/intake/add-part') && request.method() === 'POST')
  await page.route('**/receiving/intake/add-part', async route => {
    const response = await route.fetch()
    expect(response.ok(), await response.text()).toBe(true)
    await response.dispose()
    await route.abort('connectionreset')
  }, { times: 1 })
  await page.keyboard.press('Control+Enter')
  const original = (await request).postDataJSON()
  const pending = page.getByRole('region', { name: 'Pending confirmations' })
  await expect(pending).toContainText(original.commandId)
  await page.reload()
  await expect(preview).toBeVisible()
  await expect(pending).toContainText(original.commandId)
  const recovered = page.waitForRequest(request => request.url().endsWith('/receiving/intake/add-part/' + original.commandId) && request.method() === 'GET')
  await pending.getByRole('button', { name: 'Retry command' }).click()
  await recovered
  await expect(pending).toHaveCount(0)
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
  await expect(identity).toContainText('Camera suggestion · confirm the physical variant.')
  await expect(identity.getByRole('checkbox', { name: /I verified this item/ })).not.toBeChecked()

  await page.setViewportSize({ width: 390, height: 844 })
  await audit(page)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({ path: info.outputPath('add-part-narrow.png'), fullPage: true })
})
