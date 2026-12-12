import { expect as configured, type Page } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { audit, signIn } from './bin-fixture'
import { test } from './trusted'

const expect = configured.configure({ timeout: 15000 })
const palette = '**/api/v1/catalog/visuals/colors'
const image = '**/api/v1/catalog/visuals/image'

async function open(page: Page) {
  await page.goto('/#add-part')
  await signIn(page)
  const identity = page.getByRole('region', { name: 'Item identity' })
  const search = identity.getByRole('textbox', { name: 'Search catalog' })
  const matches = identity.getByRole('list', { name: 'Catalog matches' })
  const dialog = page.getByRole('dialog')
  const source = dialog.getByRole('textbox', { name: 'Reference source' })
  const rights = dialog.getByRole('combobox', { name: 'Usage rights' })
  const colorName = dialog.getByRole('textbox', { name: 'Catalog color name' })
  const reference = identity.getByRole('img', { name: /Catalog image/ })
  async function select(number: string, color: number) {
    await search.fill(number)
    await matches.getByRole('button', { name: new RegExp('^' + number + ' .*Color ID ' + color + '\\b') }).click()
  }
  return { identity, search, matches, dialog, source, rights, colorName, reference, select }
}

test('matches by catalog color, compares an exact photo, and receives stock without a station', async ({ page }, info) => {
  test.setTimeout(100000)
  await page.setViewportSize({ width: 1280, height: 800 })
  const { identity, search, matches, dialog, source, rights, colorName, reference, select } = await open(page)
  await page.getByRole('combobox', { name: 'Purchase or batch' }).selectOption({ label: 'Reference practice · 6 remaining' })
  await select('EX-71', 0)
  await identity.getByRole('button', { name: 'Name color' }).click()
  await expect(dialog).toContainText('color ID 0 in Fictional intake catalog')
  await colorName.fill('Harbor Blue')
  const hex = dialog.getByRole('textbox', { name: 'Swatch hex (optional)' })
  await hex.fill('red')
  await source.fill('Training palette')
  const saveColor = dialog.getByRole('button', { name: 'Save color' })
  await expect(saveColor).toBeDisabled()
  await rights.selectOption('permitted')
  await expect(saveColor).toBeDisabled()
  await hex.fill('#2366b0')
  await saveColor.click()
  await expect(identity).toContainText('Color reference saved.')
  await expect(identity.locator('.identity .swatch rect')).toHaveAttribute('fill', '#2366B0')
  await identity.getByRole('button', { name: 'Add image' }).click()
  const choose = dialog.getByLabel('Choose image')
  const png = await page.evaluate(() => {
    const canvas = document.createElement('canvas')
    canvas.width = 64
    canvas.height = 32
    const ctx = canvas.getContext('2d')!
    ctx.fillStyle = '#2366b0'
    ctx.fillRect(0, 0, 64, 32)
    return canvas.toDataURL().split(',')[1]
  })
  await choose.setInputFiles({ name: 'incomplete.png', mimeType: 'image/png', buffer: Buffer.from(png, 'base64').subarray(0, 60) })
  await expect(dialog.getByRole('alert')).toContainText('complete JPG or PNG')
  // Two grayscale blocks separated by a restart marker with an extra JPEG fill byte.
  const paddedJpeg = Buffer.from([
    0xff,0xd8,0xff,0xdb,0,67,0,...Array(64).fill(8),
    0xff,0xc0,0,11,8,0,8,0,16,1,1,0x11,0,
    0xff,0xc4,0,38,0,1,...Array(15).fill(0),7,0x10,1,...Array(15).fill(0),0,
    0xff,0xdd,0,4,0,1,0xff,0xda,0,8,1,1,0,0,63,0,
    0x3f,0x7f,0xff,0xff,0xd0,0x40,0x7f,0xff,0xd9
  ])
  await choose.setInputFiles({ name: 'training.jpg', mimeType: 'image/jpeg', buffer: paddedJpeg })
  const preview = dialog.getByRole('img', { name: 'Reference preview' })
  expect(await preview.evaluate((canvas: HTMLCanvasElement) =>
    [32, 128].map(x => canvas.getContext('2d')!.getImageData(x, 80, 1, 1).data[0]))).toEqual([64, 192])
  await choose.setInputFiles({ name: 'private-file.png', mimeType: 'image/png', buffer: Buffer.from(png, 'base64') })
  await expect(dialog.getByRole('img', { name: 'Reference preview' })).toBeVisible()
  await source.fill('Training photograph')
  const saveImage = dialog.getByRole('button', { name: 'Save image' })
  await expect(saveImage).toBeDisabled()
  await rights.selectOption('operator-owned')
  await audit(page)
  await page.route(image, async route => {
    const response = await route.fetch()
    expect(response.ok()).toBeTruthy()
    await response.dispose()
    await route.abort('connectionreset')
  }, { times: 1 })
  const saving = page.waitForRequest(r => r.method() === 'POST' && r.url().endsWith('/catalog/visuals/image'))
  await saveImage.click()
  const body = (await saving).postDataJSON()
  expect(body.pixels.length).toBe(102400)
  expect(JSON.stringify(body)).not.toContain('private-file')
  await expect(identity).toContainText('Reference image saved.')
  await expect(reference).toBeVisible()
  await page.reload()
  await search.fill('harbor blue')
  await expect(matches.getByRole('button', { name: /^EX-/ })).toHaveCount(2)
  await expect(matches).toContainText('EX-72')
  await expect(matches).not.toContainText('EX-74')
  await expect(matches).not.toContainText('Color ID 7')
  await matches.getByRole('button', { name: /^EX-72/ }).click()
  await expect(identity.getByRole('button', { name: 'Add image' })).toBeEnabled()
  await expect(reference).toHaveCount(0)
  await select('EX-71', 0)
  await expect(reference).toBeVisible()
  expect(await reference.evaluate((canvas: HTMLCanvasElement) => {
    const ctx = canvas.getContext('2d')!
    return [10, 80].map(y => [...ctx.getImageData(80, y, 1, 1).data])
  })).toEqual([[255, 255, 255, 255], [35, 102, 176, 255]])
  await select('EX-71', 7)
  await expect(identity.getByRole('button', { name: 'Add image' })).toBeEnabled()
  await expect(reference).toHaveCount(0)
  await expect(identity.getByRole('button', { name: 'Name color' })).toBeEnabled()
  await select('EX-71', 0)
  await expect(reference).toBeVisible()
  await page.getByRole('spinbutton', { name: 'Quantity', exact: true }).fill('2')
  await page.getByRole('group', { name: 'Ranked bins' }).getByRole('button', { name: /^REF-01/ }).click()
  const save = page.getByRole('button', { name: 'Save 2 to REF-01' })
  await expect(save).toBeEnabled()
  await audit(page)
  await page.screenshot({ path: info.outputPath('catalog-desktop.png'), fullPage: true })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.screenshot({ path: info.outputPath('catalog-mobile.png'), fullPage: true })
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await identity.getByRole('button', { name: 'View or edit image' }).click()
  await expect(source).toHaveValue('Training photograph')
  await source.press('Control+Enter')
  await expect(dialog).toBeVisible()
  await page.screenshot({ path: info.outputPath('image-dialog.png') })
  expect(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true)
  await dialog.getByRole('button', { name: 'Remove…' }).click()
  await dialog.getByRole('button', { name: 'Confirm removal' }).click()
  await expect(identity).toContainText('Reference image removed.')
  await expect(reference).toHaveCount(0)
  await identity.getByRole('button', { name: 'Edit color' }).click()
  await dialog.getByRole('button', { name: 'Remove…' }).click()
  await dialog.getByRole('button', { name: 'Confirm removal' }).click()
  await expect(identity).toContainText('Color reference removed.')
  await expect(identity).not.toContainText('Harbor Blue')
  const receive = page.waitForRequest(r => r.method() === 'POST' && r.url().endsWith('/receiving/intake/add-part'))
  await save.click()
  expect((await receive).postDataJSON().catalogId).toBe(body.catalogId)
  await expect(search).toHaveValue('')
  await expect(page.getByText('Reference practice · 4 remaining', { exact: true })).toHaveCount(1)
})

test('keeps manual selection available on a read failure and never overwrites a competing color', async ({ page }) => {
  await page.route(palette, route => route.abort(), { times: 1 })
  const { identity, select, dialog, colorName, source, rights } = await open(page)
  await expect(identity).toContainText('Color names unavailable')
  await select('EX-73', 15)
  const name = identity.getByRole('button', { name: 'Name color' })
  await expect(name).toBeDisabled()
  await identity.getByRole('button', { name: 'Retry colors' }).click()
  await name.click()
  await colorName.fill('Obsolete color')
  await source.fill('Earlier chart')
  await rights.selectOption('permitted')
  await page.route(palette, async route => {
    const response = await route.fetch({ postData: { ...route.request().postDataJSON(),
      name: 'Current color', source: 'Corrected chart', commandId: randomUUID() } })
    expect(response.ok()).toBeTruthy()
    await response.dispose()
    await route.continue()
  }, { times: 1 })
  await dialog.getByRole('button', { name: 'Save color' }).click()
  await expect(identity).toContainText('Another edit changed this reference')
  await expect(identity).toContainText('Current color')
  await identity.getByRole('button', { name: 'Edit color' }).click()
  await expect(source).toHaveValue('Corrected chart')
  await expect(colorName).toHaveValue('Current color')
})

test('offers quick corrections only for close swatches of the same exact part and safely retries a lost request', async ({ page }) => {
  const { identity, select, dialog, source, rights, colorName } = await open(page)
  await select('EX-75', 21)
  const choices = identity.getByRole('group', { name: 'Similar colors' }).getByRole('button')
  await expect(choices).toHaveText(['Deep sky · ID 23', 'Trans Sky · ID 22'])
  await choices.first().click()
  await expect(identity.locator('.identity')).toContainText('Deep sky · Color ID 23')
  await expect(page.getByRole('spinbutton', { name: 'Quantity', exact: true })).toBeFocused()
  await identity.getByRole('button', { name: 'Edit color' }).click()
  await colorName.fill('Deep ocean')
  await source.fill('Rechecked color chart')
  await rights.selectOption('permitted')
  const writes: unknown[] = []
  await page.route(palette, async route => {
    if (route.request().method() === 'POST') {
      writes.push(route.request().postDataJSON())
      if (writes.length === 1) return route.abort()
    }
    return route.continue()
  })
  await dialog.getByRole('button', { name: 'Save color' }).click()
  await expect(dialog.getByRole('alert')).toContainText('Save unconfirmed')
  await dialog.getByRole('button', { name: 'Retry same save' }).click()
  await expect(identity).toContainText('Color reference saved.')
  await expect(identity.locator('.identity')).toContainText('Deep ocean · Color ID 23')
  expect(writes).toHaveLength(2)
  expect(writes[1]).toEqual(writes[0])
})
