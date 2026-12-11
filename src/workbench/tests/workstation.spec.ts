import { expect, firefox, test, type Locator, type Page } from '@playwright/test'
import { createHash } from 'node:crypto'
import { mkdtempDisposable, readFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { audit, signIn } from './bin-fixture'
import { prepareProfile } from './trusted'

const order = '71065'
const api = '/api/v1/fulfillment/orders/' + order
const tote = 'STATION-TOTE'

async function open(page: Page, screen: string) {
  await page.goto('/#fulfillment/' + order + '/' + screen)
  const password = page.getByLabel('Password')
  await expect(password.or(page.getByText('Connected', { exact: true }))).toBeVisible()
  if (await password.isVisible()) await signIn(page)
}

async function station(profile: string) {
  return firefox.launchPersistentContext(profile, { baseURL: process.env.BV_PUBLIC_ORIGIN })
}

async function submitTwice(button: Locator) {
  await button.evaluate(element => {
    const submitter = element as HTMLButtonElement
    submitter.form!.requestSubmit(submitter)
    submitter.form!.requestSubmit(submitter)
  })
}

test('checks typed identity and recovers one committed confirmation after a disconnect and Firefox restart', async () => {
  test.setTimeout(90_000)
  await using scratch = await mkdtempDisposable(join(tmpdir(), 'brickvault-station-'))
  const profile = join(scratch.path, 'profile')
  prepareProfile(profile)
  let context = await station(profile)
  let writes = 0
  try {
    let page = context.pages()[0]!
    await open(page, 'custody')
    const setup = (current: Page) => ({
      form: current.getByRole('region', { name: 'Custody confirmation' }),
      planned: current.getByRole('region', { name: 'Pick by bin' }),
      pending: current.getByRole('region', { name: 'Pending fulfillment command' }),
      picked: current.getByRole('region', { name: 'Stock custody and handoff' }).getByRole('article').filter({ hasText: 'In tote' }),
      history: current.getByRole('region', { name: 'Custody history' }).getByRole('listitem')
    })
    let { form, planned, pending, picked, history } = setup(page)
    page.on('request', request => {
      if (request.method() === 'POST' && new URL(request.url()).pathname === api + '/custody/commands') writes++
    })
    await planned.getByRole('button', { name: 'Pick units' }).click()
    const pick = form.getByRole('button', { name: 'Confirm pick' })
    await form.getByLabel('Tote code').pressSequentially(tote)
    await form.getByLabel('Confirm original bin').pressSequentially('PICK-A01')
    await form.getByLabel('Confirm item number').pressSequentially('WRONG-ITEM')
    await form.getByLabel('Confirm color ID').fill('0')
    await form.getByLabel('Confirm condition').selectOption('U')
    await form.getByLabel('Confirmed quantity').fill('1')
    await pick.click()
    await expect(form.getByRole('alert')).toContainText('entered item')
    await form.getByLabel('Confirm item number').fill('LAB-TRAIN-49')
    await pick.click()
    await expect(form.getByRole('alert')).toContainText('entered bin')
    await form.getByLabel('Confirm original bin').fill('PICK-B01')
    expect(writes).toBe(0)
    await expect(history).toHaveCount(2)

    await context.setOffline(true)
    await expect(page.getByText('Disconnected', { exact: true })).toBeVisible()
    await expect(pick).toBeDisabled()
    const fresh = page.waitForResponse(response => new URL(response.url()).pathname === api + '/custody' && response.ok())
    await context.setOffline(false)
    await fresh
    await expect(pick).toBeEnabled()
    await expect(form.getByLabel('Tote code')).toHaveValue(tote)

    // Commit through the real API and lose only the reply.
    await page.route('**/custody/commands', async route => {
      const response = await route.fetch()
      expect([200, 201], await response.text()).toContain(response.status())
      await response.dispose()
      await route.abort('connectionreset')
    }, { times: 1 })
    await submitTwice(pick)
    await expect(pending).toBeVisible()
    await expect(planned).toContainText('No remaining bin reservations.')
    expect(writes).toBe(1)

    await context.close()
    context = await station(profile)
    page = context.pages()[0]!
    await open(page, 'custody')
    ;({ form, planned, pending, picked, history } = setup(page))
    page.on('request', request => {
      if (request.method() === 'POST' && new URL(request.url()).pathname === api + '/custody/commands') writes++
    })
    await expect(pending).toBeVisible()
    await expect(picked.getByRole('button', { name: 'Verify and pack' })).toBeDisabled()
    await pending.getByRole('button', { name: 'Check saved command' }).click()
    await expect(pending).toHaveCount(0)
    await expect(history).toHaveCount(3)
    expect(writes).toBe(1)

    await picked.getByRole('button', { name: 'Verify and pack' }).click()
    await form.getByLabel('Confirm order number').fill(order)
    await form.getByLabel('Tote code').fill('WRONG-TOTE')
    await form.getByLabel('Confirm item number').fill('LAB-TRAIN-49')
    await form.getByLabel('Confirm color ID').fill('0')
    await form.getByLabel('Confirm condition').selectOption('U')
    await form.getByLabel('Confirmed quantity').fill('1')
    await form.getByLabel('Destination parcel').selectOption('new')
    await form.getByLabel('Confirm parcel label').fill('STATION-PACK-PARCEL')
    const pack = form.getByRole('button', { name: 'Verify and pack' })
    await pack.click()
    await expect(form.getByRole('alert')).toContainText('entered tote')
    expect(writes).toBe(1)
    await form.getByLabel('Tote code').fill(tote)
    await submitTwice(pack)
    await expect(history).toHaveCount(4)
    await expect(picked).toHaveCount(0)
    await expect(planned).toContainText('No remaining bin reservations.')
    expect(writes).toBe(2)
  } finally { await context.close() }
})

test('reopens the same saved HTML and PDF following cancel, offline and unconfirmed results', async () => {
  test.setTimeout(90_000)
  await using scratch = await mkdtempDisposable(join(tmpdir(), 'brickvault-station-'))
  const profile = join(scratch.path, 'profile')
  prepareProfile(profile)
  let context = await station(profile)
  const businessWrites: string[] = []
  function observe(current: typeof context) {
    current.on('request', request => {
      const path = new URL(request.url()).pathname
      if (path.startsWith('/api/v1/') && request.method() !== 'GET' && !path.startsWith('/api/v1/auth/')) businessWrites.push(path)
    })
  }
  function documents(current: Page) {
    const rows = current.getByRole('region', { name: 'Issued documents' }).getByRole('listitem')
    const slip = (paper: string) => rows.filter({ hasText: 'Packing slip · ' + paper }).getByRole('group', { name: 'Printable document' })
    return { a4: slip('A4'), letter: slip('Letter'), pdf: rows.getByRole('group', { name: 'Carrier label PDF' }) }
  }
  try {
    let page = context.pages()[0]!
    await open(page, 'shipping')
    observe(context)
    let { a4, letter, pdf } = documents(page)
    const workspace = await (await page.request.get('/api/v1/session')).json()
    async function snapshot(current: Page) {
      const options = { headers: { 'X-Workspace-Id': workspace.workspaceId } }
      return Promise.all(['shipping', 'custody', 'dispatch', 'refunds'].map(async scope => {
        const response = await current.request.get(api + '/' + scope, options)
        expect(response.ok()).toBe(true)
        return response.json()
      }))
    }
    const before = await snapshot(page)
    const initial = a4.getByRole('button', { name: 'Open printable document' })
    await expect(initial).toBeEnabled()
    await page.route('**/documents/*/print?workspaceId=*', route => route.abort('connectionreset'), { times: 1 })
    await initial.click()
    await expect(a4.getByRole('alert')).toContainText('could not be opened')
    await expect(a4.getByText('Print outcome unconfirmed.', { exact: false })).toHaveCount(0)

    async function viewSlip(current: Page, button: Locator) {
      const [popup] = await Promise.all([current.waitForEvent('popup'), button.click()])
      await popup.waitForURL('**/print?workspaceId=*')
      await expect(popup.getByRole('heading', { name: 'Packing slip' })).toBeVisible()
      const url = popup.url()
      const response = await current.request.get(url)
      expect(response.ok()).toBe(true)
      const digest = createHash('sha256').update(await response.body()).digest('hex')
      await popup.close()
      return { url, digest }
    }
    const firstSlip = await viewSlip(page, initial)
    expect(before[0].documents).toContainEqual(expect.objectContaining({ kind: 'packing', format: 'A4', digest: firstSlip.digest }))
    await expect(a4).toContainText('Print outcome unconfirmed')
    await expect(letter.getByRole('button', { name: 'Open printable document' })).toBeEnabled()
    // A closed preview may have been canceled or printed. The operator confirms the outcome.
    await a4.getByRole('button', { name: 'Confirm no output' }).click()
    await expect(a4).toContainText('No output confirmed.')
    const reopen = a4.getByRole('button', { name: 'Reopen same printable document' })
    await context.setOffline(true)
    await expect(reopen).toBeDisabled()
    await expect(pdf.getByRole('button', { name: 'Download carrier label' })).toBeDisabled()
    await context.setOffline(false)
    expect(await viewSlip(page, reopen)).toEqual(firstSlip)
    await expect(a4).toContainText('Print outcome unconfirmed')

    async function savePdf(current: Page, button: Locator) {
      const [response, download] = await Promise.all([
        current.waitForResponse(result => new URL(result.url()).pathname.endsWith('/label')),
        current.waitForEvent('download'), button.click()
      ])
      expect(response.ok()).toBe(true)
      const downloaded = await readFile(await download.path())
      expect(downloaded.subarray(0, 5).toString()).toBe('%PDF-')
      expect(downloaded).toEqual(await response.body())
      return { url: response.url(), digest: createHash('sha256').update(downloaded).digest('hex') }
    }
    const firstLabel = await savePdf(page, pdf.getByRole('button', { name: 'Download carrier label' }))
    await expect(pdf).toContainText('Print outcome unconfirmed')
    const other = await context.newPage()
    await open(other, 'shipping')
    const anotherLetter = documents(other).letter
    const firstLetterButton = letter.getByRole('button', { name: 'Open printable document' })
    const otherLetterButton = anotherLetter.getByRole('button', { name: 'Open printable document' })
    let unblock!: () => void
    const blocked = new Promise<void>(resolve => { unblock = resolve })
    let observed!: () => void
    const firstFetch = new Promise<void>(resolve => { observed = resolve })
    await page.route('**/documents/*/print?workspaceId=*', async route => {
      observed()
      await blocked
      await route.continue()
    }, { times: 1 })
    let competingReads = 0
    other.on('request', request => {
      if (new URL(request.url()).pathname.endsWith('/print')) competingReads++
    })
    const firstPopup = page.waitForEvent('popup')
    await firstLetterButton.click()
    await firstFetch
    await otherLetterButton.click()
    await expect(anotherLetter.getByRole('status')).toHaveCount(0)
    unblock()
    const popup = await firstPopup
    await expect(popup.getByRole('heading', { name: 'Packing slip' })).toBeVisible()
    await expect(anotherLetter).toContainText('Print outcome unconfirmed')
    expect(competingReads).toBe(0)
    await popup.close()
    await other.close()
    expect(businessWrites).toEqual([])
    await context.close()
    context = await station(profile)
    page = context.pages()[0]!
    await open(page, 'shipping')
    observe(context)
    ;({ a4, letter, pdf } = documents(page))
    await expect(a4.getByRole('button', { name: 'Reopen same printable document' })).toBeDisabled()
    await expect(pdf.getByRole('button', { name: 'Download same carrier label' })).toBeDisabled()
    await expect(a4).toContainText('Print outcome unconfirmed')
    await expect(pdf).toContainText('Print outcome unconfirmed')
    await a4.getByRole('button', { name: 'Confirm printed' }).click()
    await expect(a4).toContainText('Printed output confirmed.')
    await expect(pdf).toContainText('Print outcome unconfirmed')
    await pdf.getByRole('button', { name: 'Confirm no output' }).click()
    expect(await savePdf(page, pdf.getByRole('button', { name: 'Download same carrier label' }))).toEqual(firstLabel)
    await pdf.getByRole('button', { name: 'Confirm printed' }).click()
    await expect(pdf).toContainText('Printed output confirmed.')
    const after = await snapshot(page)
    expect(after).toEqual(before)
    expect(businessWrites).toEqual([])
    await page.setViewportSize({ width: 390, height: 844 })
    await audit(page)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  } finally { await context.close() }
})
