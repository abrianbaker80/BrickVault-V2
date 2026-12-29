import type { Page } from '@playwright/test'
import { signIn } from './bin-fixture'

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

export async function openCameraBench(page: Page) {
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
      canvas.width = 640; canvas.height = 480
      const pixels = canvas.getContext('2d')!
      const timer = window.setInterval(() => {
        pixels.fillStyle = '#cfd8d3'; pixels.fillRect(0, 0, 640, 480)
        pixels.fillStyle = '#914934'; pixels.fillRect(220, 180, 200, 120)
      }, 100)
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
