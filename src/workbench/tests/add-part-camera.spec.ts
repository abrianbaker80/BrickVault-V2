import { expect as configured } from '@playwright/test'
import { audit } from './bin-fixture'
import { openCameraBench } from './camera-fixture'
import { test } from './trusted'

const expect = configured.configure({ timeout: 15000 })

test('reviews exact camera variants, registers a missing color and continues manually after a failed or delayed capture', async ({ page }, info) => {
  test.setTimeout(120000)
  await page.setViewportSize({ width: 1280, height: 720 })
  const { bench, capture, preview, open } = await openCameraBench(page)
  const identity = page.getByRole('region', { name: 'Item identity' })
  const verify = identity.getByRole('checkbox', { name: /I verified this item/ })
  const search = identity.getByRole('textbox', { name: 'Search catalog' })
  const matches = identity.getByRole('list', { name: 'Catalog matches' })
  const quantity = page.getByRole('spinbutton', { name: 'Quantity', exact: true })
  const bin = page.getByRole('group', { name: 'Ranked bins' }).getByRole('button', { name: /^CAM-01/ })
  const save = page.getByRole('group', { name: 'Add Part actions' }).getByRole('button', { name: /^Save / })
  const form = page.getByRole('dialog', { name: 'New catalog item' })
  const activeBatch = page.getByRole('combobox', { name: 'Purchase or batch' })
  async function recoverCapture(scope: typeof bench, verifyResult: () => Promise<void>) {
    const shutter = scope.getByRole('button', { name: 'Capture item' })
    // Lose the queue acknowledgement and disconnect the camera. Checking
    // the saved job must work without its capability and must send no POST.
    const station = scope.getByRole('combobox', { name: 'Intake workstation' })
    const original = await station.inputValue()
    let jobId = ''
    let submissions = 0
    await page.route('**/intake-stations/*/jobs', async route => {
      if (route.request().method() !== 'POST') return route.continue()
      submissions++
      const response = await route.fetch()
      jobId = (await response.json()).id
      await response.dispose()
      await route.abort('failed')
    })
    await shutter.click()
    const check = scope.getByRole('button', { name: 'Check pending station reading' })
    await expect(check).toBeVisible()
    if (scope === bench) await expect(activeBatch).toBeDisabled()
    const directory = '**/api/v1/intake-stations'
    await page.route(directory, async route => {
      const response = await route.fetch()
      const data = await response.json()
      for (const row of data.stations) if (row.id === original) row.capabilities = []
      await route.fulfill({ response, json: data })
      await response.dispose()
    })
    await page.getByText('Intake stations', { exact: true }).click()
    const refresh = page.getByRole('button', { name: 'Refresh stations' })
    await refresh.click()
    await expect(scope).toContainText('No camera is available at Camera bench.')
    await expect(station).toHaveValue(original)
    await expect(shutter).toHaveCount(0)
    if (scope === bench) await expect(scope).toContainText('Waiting for capture confirmation')
    await expect(check).toBeEnabled()
    const read = page.waitForResponse(r => r.request().method() === 'GET' && r.url().endsWith('/jobs/' + jobId))
    await check.click()
    expect((await read).ok()).toBe(true)
    await verifyResult()
    expect(submissions).toBe(1)
    await page.unrouteAll({ behavior: 'wait' })
    await refresh.click()
    await expect(shutter).toBeEnabled()
    await page.getByText('Intake stations', { exact: true }).click()
  }
  const register = async (color: number) => {
    await form.getByRole('combobox', { name: 'Color state' }).selectOption('known')
    await form.getByRole('spinbutton', { name: 'Color ID' }).fill(String(color))
    await form.getByRole('combobox', { name: 'Completeness' }).selectOption('complete')
    await form.getByRole('textbox', { name: 'Catalog source' }).fill('Fictional intake reference')
    await form.getByRole('combobox', { name: 'Source license' }).selectOption('operator-owned')
    await form.getByRole('combobox', { name: 'Catalog mapping' }).selectOption('confirmed')
    await form.getByRole('button', { name: 'Save catalog item' }).click()
    await expect(form).toHaveCount(0)
  }
  const receive = async (count: number) => {
    await quantity.fill(String(count))
    await bin.click()
    await expect(save).toHaveText('Save ' + count + ' to CAM-01')
    const request = page.waitForRequest(r => r.method() === 'POST' && r.url().endsWith('/receiving/intake/add-part'))
    await save.click()
    const body = (await request).postDataJSON()
    await expect(search).toHaveValue('')
    await expect(capture).toBeEnabled()
    return body
  }
  await page.getByRole('combobox', { name: 'Purchase or batch' }).selectOption({ label: 'Camera practice · 16 remaining' })
  await bench.getByRole('combobox', { name: 'Intake workstation' }).selectOption({ label: 'Camera bench · Online' })
  await open.click()
  await expect(preview).toBeVisible()

  await test.step('add a color missing from the only existing catalog match', async () => {
    await capture.click()
    await expect(verify).toBeFocused()
    await expect(identity).toContainText('Camera color suggestion · Blue')
    await expect(identity).not.toContainText('EX-310')
    await bench.getByRole('button', { name: 'Register EX-98' }).click()
    await form.getByRole('button', { name: 'Cancel', exact: true }).click()
    await identity.getByRole('button', { name: 'Register catalog variant' }).click()
    await expect(form.getByRole('textbox', { name: 'Item number' })).toHaveValue('EX-31')
    await expect(form.getByRole('textbox', { name: 'Name', exact: true })).toHaveValue('Training plate')
    let resume!: () => void
    const held = new Promise<void>(resolve => { resume = resolve })
    const directory = '**/api/v1/intake-stations'
    await page.route(directory, async route => { await held; await route.continue() })
    try {
      await register(19)
      await expect(capture).toBeDisabled()
      await expect(verify).not.toBeChecked()
      await expect(identity).toContainText('Color ID 19')
      await quantity.fill('1')
      await bin.click()
      await expect(save).toBeDisabled()
      await verify.press('Space')
      await expect(bench).toContainText('Camera match confirmed')
    } finally {
      resume()
      await page.unrouteAll({ behavior: 'wait' })
    }
    await expect(quantity).toBeFocused()
    expect((await receive(1)).intakeConfirmation.camera.candidateIndex).toBe(0)
  })

  await test.step('review an alternate without including longer part numbers', async () => {
    await expect(preview).toBeVisible()
    await page.evaluate(() => window.scrollTo(0, 0))
    const video = await preview.boundingBox()
    const footer = await page.getByRole('group', { name: 'Add Part actions' }).boundingBox()
    expect(video && footer && video.y + video.height < footer.y).toBe(true)
    await capture.click()
    const alternate = bench.getByRole('button', { name: 'Review EX-42', exact: true })
    await expect(alternate).toBeVisible()
    await expect(search).toHaveValue('')
    const originalBatch = await activeBatch.inputValue()
    await activeBatch.selectOption({ label: 'Mechanics · 1 remaining' })
    const confirmSwitch = page.getByRole('dialog', { name: 'Switch purchases?' })
    await confirmSwitch.getByRole('button', { name: 'Keep editing' }).click()
    await expect(activeBatch).toHaveValue(originalBatch)
    await expect(alternate).toBeVisible()
    await alternate.click()
    await expect(search).toHaveValue('EX-42')
    await expect(identity).toContainText('Camera color suggestion · Red')
    await expect(matches.getByRole('listitem')).toHaveCount(2)
    await expect(matches).not.toContainText('EX-420')
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.screenshot({ path: info.outputPath('camera-review.png') })
    await audit(page)
    await page.setViewportSize({ width: 390, height: 844 })
    await page.evaluate(() => window.scrollTo(0, 0))
    const controls = await capture.boundingBox()
    const actions = await page.getByRole('group', { name: 'Add Part actions' }).boundingBox()
    const frame = await preview.boundingBox()
    expect(controls && frame && actions && controls.y > 0 && controls.y + controls.height <= frame.y &&
      frame.y + frame.height <= Math.min(actions.y, 844)).toBe(true)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.screenshot({ path: info.outputPath('camera-review-small.png'), fullPage: true })
    await audit(page)
    await matches.getByRole('button', { name: /Training slope.*Color ID 7/ }).click()
    await expect(bench).toContainText('Camera match confirmed')
    await search.fill('EX-42 color ID 12')
    await expect(matches.getByRole('listitem')).toHaveCount(1)
    await expect(bench).not.toContainText('Camera match confirmed')
    await search.press('Enter')
    await expect(bench).toContainText('Camera match confirmed')
    expect((await receive(2)).intakeConfirmation.camera.candidateIndex).toBe(1)
    await page.setViewportSize({ width: 1280, height: 720 })
  })

  await test.step('retry an unknown result and complete the entry manually after disconnect', async () => {
    await capture.click()
    await expect(bench).toContainText('No item match')
    await expect(search).toHaveValue('')
    await expect(bench).toContainText('Suggested colors · Blue, Red')
    const original = await activeBatch.inputValue()
    await activeBatch.selectOption({ label: 'Mechanics · 1 remaining' })
    const switchPrompt = page.getByRole('dialog', { name: 'Switch purchases?' })
    await expect(switchPrompt).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(activeBatch).toHaveValue(original)
    await expect(bench).toContainText('Suggested colors · Blue, Red')
    await recoverCapture(bench, async () => {
      await expect(bench).toContainText('No image was sent for recognition. Check the camera or enter the item manually.')
      await expect(capture).toBeDisabled()
    })
    await capture.click()
    await expect(bench).toContainText('One image may have reached Brickognize.')
    await expect(bench.getByRole('list', { name: 'Camera matches' })).toHaveCount(0)
    await search.fill('EX-310')
    await search.press('Enter')
    expect((await receive(3)).intakeConfirmation).toBeUndefined()
  })

  await test.step('keep manual typing and focus when a result arrives late', async () => {
    let resume!: () => void
    const held = new Promise<void>(resolve => { resume = resolve })
    await page.route('**/intake-stations/*/jobs', async route => {
      const response = await route.fetch()
      try { await held; await route.fulfill({ response }) }
      finally { await response.dispose() }
    }, { times: 1 })
    try {
      await capture.click()
      await expect(bench).toContainText('Waiting for the station reading')
      await expect(activeBatch).toBeDisabled()
      await search.fill('EX-310')
    } finally { resume() }
    await expect(bench.getByRole('button', { name: 'Review EX-31', exact: true })).toBeVisible()
    await expect(search).toHaveValue('EX-310')
    await expect(search).toBeFocused()
    await page.getByRole('button', { name: 'Clear part', exact: true }).click()
  })

  await test.step('a corrected item number cannot inherit the unrelated camera match', async () => {
    await capture.click()
    await bench.getByRole('button', { name: 'Register EX-98' }).click()
    await form.getByRole('textbox', { name: 'Item number' }).fill('EX-99')
    await register(8)
    await expect(search).toHaveValue('EX-99')
    await expect(verify).toHaveCount(0)
    expect((await receive(4)).intakeConfirmation).toBeUndefined()
  })

  await test.step('switching to manual identification severs the link even for the same item', async () => {
    await capture.click()
    await matches.getByRole('button', { name: /Training plate.*Color ID 7/ }).click()
    await bench.getByRole('button', { name: 'Use manual identification' }).click()
    await matches.getByRole('button', { name: /Training plate.*Color ID 19/ }).click()
    await expect(bench).not.toContainText('Camera match confirmed')
    expect((await receive(5)).intakeConfirmation).toBeUndefined()
  })

  await test.step('a verified figure opens a piece inspection and leaves the camera off while repairing', async () => {
    await page.getByRole('combobox', { name: 'Purchase or batch' }).selectOption({ label: 'Mechanics · 1 remaining' })
    await capture.click()
    await expect(verify).toBeFocused()
    await expect(page.getByRole('group', { name: 'Verify pieces' })).toHaveCount(0)
    // Confirmation replaces the suggested identity and its checkbox with the reviewed figure.
    await verify.click()
    await expect(verify).toHaveCount(0)
    await expect(bench).toContainText('Camera match confirmed')
    const inspection = page.getByRole('group', { name: 'Verify pieces' })
    await inspection.getByLabel('Add a required piece').fill('EX-310')
    await inspection.getByRole('button', { name: /^Add EX-310 / }).click()
    await inspection.getByRole('button', { name: 'Missing', exact: true }).click()
    await page.getByRole('checkbox', { name: /^I confirmed the required parts/ }).check()
    await page.getByRole('button', { name: 'Save to Awaiting Parts' }).click()
    await expect(page.getByText(/Saved to Awaiting Parts/)).toBeVisible()
    if (await open.isVisible()) await open.click()
    await expect(preview).toBeVisible()
    const stopped = await page.evaluate(() => window.previewCamera.stops)
    await page.getByRole('button', { name: /^Awaiting Parts/ }).click()
    await expect(page.getByRole('button', { name: /^Repair MF-/ })).toBeVisible()
    await expect(preview).toHaveCount(0)
    await expect.poll(() => page.evaluate(() => window.previewCamera.stops)).toBeGreaterThan(stopped)
  })

  await test.step('Receiving retains a recovered match for review without a connected camera', async () => {
    await page.goto('/#receiving')
    const purchase = page.getByRole('region', { name: 'Purchase selection' }).getByLabel('Purchase')
    await purchase.selectOption({ label: 'Camera practice · Fictional intake purchase' })
    const task = page.getByRole('region', { name: 'Purchase workflow' })
    await task.getByText('Camera and counting scale', { exact: true }).click()
    await task.getByLabel('Intake workstation').selectOption({ label: 'Camera bench · Online' })
    await recoverCapture(task, async () => {
      const camera = task.getByRole('region', { name: 'Camera identification' })
      await camera.getByRole('button', { name: /Use EX-310 / }).click()
      await expect(camera).toContainText('Camera match confirmed')
      await expect(camera.getByRole('button', { name: 'Capture item' })).toHaveCount(0)
      await camera.getByRole('button', { name: 'Use manual identification' }).click()
      await expect(task).not.toContainText('Camera match confirmed')
    })
  })
})
