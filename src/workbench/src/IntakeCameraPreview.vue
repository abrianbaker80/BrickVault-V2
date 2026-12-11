<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'

defineProps<{ stationName: string }>()
const video = ref<HTMLVideoElement>()
const pending = ref(false)
const active = ref(false)
const issue = ref('')
let generation = 0
let stream: MediaStream | undefined

function release(media: MediaStream | undefined) {
  for (const track of media?.getTracks() ?? []) track.stop()
}

function stop() {
  generation++
  release(stream)
  stream = undefined
  if (video.value) video.value.srcObject = null
  active.value = false
  pending.value = false
}

function isBenchCamera(name: string) {
  return /\bIPEVO\s+V4K\b/i.test(name)
}

async function start() {
  if (pending.value || active.value) return
  if (!navigator.mediaDevices?.getUserMedia) {
    issue.value = 'Open the private HTTPS Workbench on the laptop with the IPEVO attached.'
    return
  }
  issue.value = ''
  const request = ++generation
  pending.value = true
  let acquired: MediaStream | undefined
  try {
    const devices = await navigator.mediaDevices.enumerateDevices()
    if (request !== generation) return
    const external = devices.filter(device => device.kind === 'videoinput' && isBenchCamera(device.label))
    if (!devices.some(device => device.kind === 'videoinput' && device.label)) {
      issue.value = 'In the browser’s site settings, allow Camera for this Workbench. Select IPEVO V4K in the browser camera settings, then reload Workbench.'
      return
    }
    if (external.length !== 1) {
      issue.value = 'Connect one IPEVO V4K to this laptop, then try the preview again.'
      return
    }
    acquired = await navigator.mediaDevices.getUserMedia({
      audio: false,
      video: {
        deviceId: { exact: external[0].deviceId },
        width: { ideal: 1280 }, height: { ideal: 960 }, aspectRatio: { ideal: 4 / 3 },
      },
    })
    if (request !== generation) return
    const track = acquired.getVideoTracks()[0]
    if (!track || !isBenchCamera(track.label)) {
      issue.value = 'Select IPEVO V4K in the browser’s site camera settings, then reopen the preview.'
      return
    }
    const element = video.value
    if (!element) return
    stream = acquired
    acquired = undefined
    track.addEventListener('ended', () => {
      if (generation !== request) return
      stop()
      issue.value = 'The IPEVO disconnected. Reconnect it and start the preview again.'
    }, { once: true })
    element.srcObject = stream
    await element.play()
    if (request === generation) active.value = true
  } catch (failure) {
    if (request !== generation) return
    stop()
    issue.value = failure instanceof DOMException && failure.name === 'NotAllowedError'
      ? 'Allow camera access for this Workbench in the browser, then try again.'
      : 'The IPEVO preview could not start. Check that it is connected and close any other application using it.'
  } finally {
    release(acquired)
    if (request === generation) pending.value = false
  }
}

function hidden() {
  if (document.visibilityState === 'hidden') stop()
}

onMounted(() => document.addEventListener('visibilitychange', hidden))
onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', hidden)
  stop()
})
defineExpose({ stop, pending })
</script>

<template>
  <div class="camera-preview">
    <p>This preview shows the IPEVO attached to this browser’s computer. Use it here when {{ stationName }} is this laptop.</p>
    <button v-if="!active && !pending" type="button" @click="start">Preview IPEVO camera</button>
    <button v-else type="button" @click="stop">Close camera preview</button>
    <p v-if="pending" role="status">Opening IPEVO preview…</p>
    <p v-if="issue" role="alert" class="warning">{{ issue }}</p>
    <video v-show="active" ref="video" autoplay muted playsinline aria-label="Live IPEVO camera preview" />
  </div>
</template>

<style scoped>
.camera-preview video{display:block;width:min(100%,32rem);margin:.55rem 0;border-radius:.35rem;background:#161d19}
</style>
