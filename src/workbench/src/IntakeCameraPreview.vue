<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import videoIcon from 'lucide-static/icons/video.svg?raw'

const props = defineProps<{ stationName?: string; autoStart?: boolean; framed?: boolean }>()
const emit = defineEmits<{ preference: [enabled: boolean] }>()
const video = ref<HTMLVideoElement>()
const frame = ref<HTMLDivElement>()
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
  return /\bIPEVO\s+V4K\b/i.test(name) && !/\bvirtual\b/i.test(name)
}

function closePreview() {
  emit('preference', false)
  stop()
}

function failed(reason: string) {
  closePreview()
  issue.value = reason
}

async function start(requested = false) {
  if (pending.value || active.value || document.visibilityState !== 'visible') return
  if (!navigator.mediaDevices?.getUserMedia) {
    failed('Open the private HTTPS Workbench on the laptop with the IPEVO attached.')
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
      failed('In the browser’s site settings, allow Camera for this Workbench. Select IPEVO V4K in the browser camera settings, then try again.')
      return
    }
    if (external.length !== 1 || !external[0].deviceId || external[0].deviceId === 'default') {
      failed('Connect one IPEVO V4K to this laptop, then try the preview again.')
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
    const source = track?.getSettings().deviceId
    if (!track || track.readyState !== 'live' || !isBenchCamera(track.label) || (source && source !== external[0].deviceId)) {
      failed('Select IPEVO V4K in the browser’s site camera settings, then reopen the preview.')
      return
    }
    const element = video.value
    if (!element) return
    stream = acquired
    acquired = undefined
    track.addEventListener('ended', () => {
      if (generation !== request) return
      failed('The IPEVO disconnected. Reconnect it and start the preview again.')
    }, { once: true })
    element.srcObject = stream
    await element.play()
    if (request === generation) {
      active.value = true
      emit('preference', true)
      if (requested && props.framed) {
        await nextTick()
        if (request === generation) frame.value?.scrollIntoView({ block: 'nearest' })
      }
    }
  } catch (failure) {
    if (request !== generation) return
    failed(failure instanceof DOMException && failure.name === 'NotAllowedError'
      ? 'Allow camera access for this Workbench in the browser, then try again.'
      : 'The IPEVO preview could not start. Check that it is connected and close any other application using it.')
  } finally {
    release(acquired)
    if (request === generation) pending.value = false
  }
}

function hidden() {
  if (document.visibilityState === 'hidden') stop()
  else if (props.autoStart) void start()
}

onMounted(() => {
  document.addEventListener('visibilitychange', hidden)
  if (props.autoStart && document.visibilityState === 'visible') void start()
})
watch(() => props.autoStart, allowed => {
  if (allowed) void start()
  else if (pending.value) stop()
})
onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', hidden)
  stop()
})
defineExpose({ stop, pending })
</script>

<template>
  <div class="camera-preview" :class="{ framed }">
    <p v-if="!framed">This preview shows the IPEVO attached to this browser’s computer. Use it here when {{ stationName }} is this laptop.</p>
    <div class="preview-controls">
      <button v-if="!active && !pending" type="button" class="open-preview" @click="start(true)">
        <span v-if="framed" class="icon" aria-hidden="true" v-html="videoIcon"></span>Preview IPEVO camera
      </button>
      <button v-else type="button" @click="closePreview">Close camera preview</button>
      <slot name="actions" />
    </div>
    <div ref="frame" :class="{ 'preview-frame': framed && (active || pending) }">
      <video v-show="active" ref="video" autoplay muted playsinline aria-label="Live IPEVO camera preview" />
      <p v-if="pending" role="status">Opening IPEVO preview…</p>
    </div>
    <p v-if="issue" role="alert" class="warning">{{ issue }}</p>
  </div>
</template>

<style scoped>
.camera-preview video{display:block;width:min(100%,32rem);margin:.55rem 0;border-radius:.35rem;background:#161d19}
.preview-frame{display:grid;place-items:center;height:clamp(10rem,27vh,18rem);background:#181f1b;color:#e5eee8;border-radius:.4rem;overflow:hidden;scroll-margin-block:4rem 6rem}
.preview-frame video{width:100%;height:100%;min-width:0;min-height:0;object-fit:contain;margin:0;border-radius:0}.preview-frame p{margin:.6rem;text-align:center}
.preview-controls{display:flex;gap:.5rem;flex-wrap:wrap;align-items:center}.framed .preview-controls{margin-bottom:.3rem}
.framed .open-preview{display:inline-flex;gap:.45rem;align-items:center;background:#eaf5ed;border-color:#528464;color:#173d2b}
.framed .open-preview:hover{background:#d8eddf}
@media(max-width:600px){.preview-frame{height:clamp(10rem,22svh,18rem);scroll-margin-bottom:9rem}}
</style>
