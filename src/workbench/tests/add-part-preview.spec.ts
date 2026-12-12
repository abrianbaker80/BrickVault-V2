import { expect, type Page } from '@playwright/test'
import { signIn } from './bin-fixture'
import { test } from './trusted'

type CameraDouble = {
  mode: 'ready' | 'unnamed' | 'ambiguous' | 'denied' | 'pending'
  opens: number
  stops: number
  grant?: () => void
  disconnect?: () => void
}

declare global {
  interface Window { previewCamera: CameraDouble }
}

async function openBench(page: Page) {
  await page.addInitScript(() => {
    const camera: CameraDouble = { mode: 'ready', opens: 0, stops: 0 }
    window.previewCamera = camera
    navigator.mediaDevices.enumerateDevices = async () => {
      const input = (deviceId: string, label: string): MediaDeviceInfo =>
        ({ deviceId, label, kind: 'videoinput', groupId: deviceId, toJSON: () => ({}) })
      if (camera.mode === 'unnamed') return [input('', '')]
      const devices = [input('builtin', 'Integrated camera'), input('desk', 'IPEVO V4K')]
      if (camera.mode === 'ambiguous') devices.push(input('second', 'IPEVO V4K'))
      return devices
    }
    navigator.mediaDevices.getUserMedia = async constraints => {
      camera.opens++
      const video = constraints?.video as MediaTrackConstraints
      if (constraints?.audio !== false || (video?.deviceId as ConstrainDOMStringParameters)?.exact !== 'desk')
        throw new Error('Expected just the external camera')
      if (camera.mode === 'denied') throw new DOMException('Denied', 'NotAllowedError')
      if (camera.mode === 'pending') await new Promise<void>(resolve => { camera.grant = resolve })
      const canvas = document.createElement('canvas')
      const timer = window.setInterval(() => canvas.getContext('2d')!.fillRect(0, 0, 50, 50), 100)
      const media = canvas.captureStream(12)
      const track = media.getVideoTracks()[0]
      Object.defineProperty(track, 'label', { value: 'IPEVO V4K' })
      // Firefox canvas tracks ignore synthetic ended events. Model the device
      // lifecycle separately from the real canvas stream used to render frames.
      const device = new EventTarget()
      track.addEventListener = device.addEventListener.bind(device)
      camera.disconnect = () => device.dispatchEvent(new Event('ended'))
      const stop = track.stop.bind(track)
      track.stop = () => { camera.stops++; window.clearInterval(timer); stop() }
      return media
    }
  })
  await page.goto('/#add-part')
  await signIn(page)
  const bench = page.getByRole('region', { name: 'Capture bench' })
  return {
    bench, station: bench.getByRole('combobox', { name: 'Intake workstation' }),
    open: bench.getByRole('button', { name: 'Preview IPEVO camera' }),
    close: bench.getByRole('button', { name: 'Close camera preview' }),
    capture: bench.getByRole('button', { name: 'Capture item' }),
    preview: bench.getByLabel('Live IPEVO camera preview'),
  }
}

async function visibility(page: Page, state: DocumentVisibilityState) {
  await page.evaluate(value => {
    Object.defineProperty(document, 'visibilityState', { value, configurable: true })
    document.dispatchEvent(new Event('visibilitychange'))
  }, state)
}

test('frames a local part before station selection and only resumes an opted-in preview at a ready station', async ({ page }) => {
  const { bench, station, open, close, preview, capture } = await openBench(page)
  const jobs: string[] = []
  page.on('request', request => {
    if (request.method() === 'POST' && request.url().endsWith('/jobs')) jobs.push(request.url())
  })
  await expect(station).toHaveValue('')
  await expect(bench).toContainText('Choose a paired camera station')
  await expect(capture).toBeDisabled()
  await open.click()
  await expect(preview).toBeVisible()
  await expect(capture).toBeDisabled()
  await visibility(page, 'hidden')
  await expect(preview).toBeHidden()
  await visibility(page, 'visible')
  expect(await page.evaluate(() => window.previewCamera.opens)).toBe(1)
  await station.selectOption({ label: 'Camera bench · Online' })
  await expect(preview).toBeVisible()
  await expect(capture).toBeEnabled()
  await expect(bench).toContainText('selected station camera to Brickognize')
  await visibility(page, 'hidden')
  expect(await page.evaluate(() => window.previewCamera.stops)).toBe(2)
  await visibility(page, 'visible')
  await expect(preview).toBeVisible()
  await close.click()
  await visibility(page, 'hidden')
  await visibility(page, 'visible')
  expect(await page.evaluate(() => window.previewCamera)).toMatchObject({ opens: 3, stops: 3 })
  await page.reload()
  await expect(capture).toBeEnabled()
  expect(await page.evaluate(() => window.previewCamera.opens)).toBe(0)
  expect(jobs).toEqual([])
})

test('unidentified devices, denied permission and disconnects require a deliberate preview retry', async ({ page }) => {
  const { bench, station, open, close, preview } = await openBench(page)
  await station.selectOption({ label: 'Camera bench · Online' })
  await page.evaluate(() => { window.previewCamera.mode = 'unnamed' })
  await open.click()
  await expect(bench.getByRole('alert')).toContainText('site settings')
  await page.evaluate(() => { window.previewCamera.mode = 'ambiguous' })
  await open.click()
  await expect(bench.getByRole('alert')).toContainText('Connect one IPEVO')
  expect(await page.evaluate(() => window.previewCamera.opens)).toBe(0)
  await page.evaluate(() => { window.previewCamera.mode = 'denied' })
  await open.click()
  await expect(bench.getByRole('alert')).toContainText('Allow camera access')
  await page.evaluate(() => { window.previewCamera.mode = 'ready' })
  await visibility(page, 'hidden')
  await visibility(page, 'visible')
  expect(await page.evaluate(() => window.previewCamera.opens)).toBe(1)
  await open.click()
  await expect(preview).toBeVisible()
  await page.evaluate(() => window.previewCamera.disconnect!())
  await expect(bench.getByRole('alert')).toContainText('disconnected')
  await visibility(page, 'hidden')
  await visibility(page, 'visible')
  expect(await page.evaluate(() => window.previewCamera)).toMatchObject({ opens: 2, stops: 1 })
  await page.evaluate(() => { window.previewCamera.mode = 'pending' })
  await open.click()
  await expect.poll(() => page.evaluate(() => !!window.previewCamera.grant)).toBe(true)
  await close.click()
  await page.evaluate(() => window.previewCamera.grant!())
  await expect.poll(() => page.evaluate(() => window.previewCamera.stops)).toBe(2)
  await expect(preview).toBeHidden()
  await page.evaluate(() => { window.previewCamera.mode = 'ready' })
  await open.click()
  await expect(preview).toBeVisible()
  await page.goto('/#catalog')
  await expect.poll(() => page.evaluate(() => window.previewCamera.stops)).toBe(3)
})
