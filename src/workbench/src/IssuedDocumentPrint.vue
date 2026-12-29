<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ApiFailure } from './api'

const props = defineProps<{
  workspaceId: string; actor: string; orderId: string; documentId: string; view: 'print' | 'label'; connected: boolean
}>()
const emit = defineEmits<{ failure: [unknown] }>()
type Outcome = 'unconfirmed' | 'printed' | 'no-output'

// Keep only the artifact identity and the operator's outcome in this browser profile.
const storageKey = 'bv2:print:' + [props.workspaceId, props.actor, props.orderId, props.documentId, props.view].map(encodeURIComponent).join(':')
const url = '/api/v1/fulfillment/orders/' + encodeURIComponent(props.orderId) + '/documents/' + props.documentId
  + '/' + props.view + '?workspaceId=' + encodeURIComponent(props.workspaceId)
const label = props.view === 'label'
const outcome = ref<Outcome>()
const storageError = ref(false)
const opening = ref(false)
const error = ref('')
const controller = new AbortController()
const action = computed(() => label
  ? outcome.value ? 'Download same carrier label' : 'Download carrier label'
  : outcome.value ? 'Reopen same printable document' : 'Open printable document')

function load() {
  try {
    if (!navigator.locks?.request) throw new Error('Print recovery lock unavailable')
    const value = localStorage.getItem(storageKey)
    if (value !== null && value !== 'unconfirmed' && value !== 'printed' && value !== 'no-output')
      throw new Error('Invalid print outcome')
    outcome.value = value ?? undefined
    storageError.value = false
    return outcome.value
  } catch {
    storageError.value = true
  }
}
function sync(event: StorageEvent) {
  if (event.key === null || event.key === storageKey) load()
}
function record(value: Outcome) {
  try {
    localStorage.setItem(storageKey, value)
    outcome.value = value
    return true
  } catch {
    storageError.value = true
    return false
  }
}
async function resolve(value: 'printed' | 'no-output') {
  if (storageError.value) return
  try {
    await navigator.locks.request(storageKey, () => {
      if (controller.signal.aborted) return
      load()
      if (!storageError.value && outcome.value === 'unconfirmed') record(value)
    })
  } catch {
    storageError.value = true
  }
}

async function open() {
  load()
  if (!props.connected || opening.value || storageError.value || outcome.value === 'unconfirmed') return
  error.value = ''
  let preview: Window | null = null
  if (!label) {
    preview = window.open('about:blank', '_blank')
    if (!preview) {
      error.value = 'The preview was blocked. Allow pop-ups for this workspace and open the saved document again.'
      return
    }
    preview.opener = null
  }

  opening.value = true
  let started = false
  try {
    await navigator.locks.request(storageKey, { ifAvailable: true }, async lock => {
      if (!lock) return
      const latest = load()
      if (storageError.value || latest === 'unconfirmed' || controller.signal.aborted || !props.connected) return
      const mime = label ? 'application/pdf' : 'text/html'
      const response = await fetch(url, {
        cache: 'no-store', credentials: 'same-origin', mode: 'same-origin', redirect: 'error',
        headers: { 'X-Workspace-Id': props.workspaceId, Accept: mime },
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)])
      })
      if (!response.ok) throw new ApiFailure(response.status)
      if (response.headers.get('Content-Type')?.split(';', 1)[0] !== mime) throw new Error('Unexpected document type')
      const pdf = label ? await response.blob() : null
      // HTML opens on its original protected URL with the server's restrictive document policy.
      if (!label) await response.body?.cancel()
      if (!props.connected || controller.signal.aborted || preview?.closed) throw new Error('Preview canceled')

      if (!record('unconfirmed')) return
      if (pdf) {
        const fileUrl = URL.createObjectURL(pdf)
        try {
          const download = document.createElement('a')
          download.href = fileUrl
          download.download = 'carrier-label-' + props.documentId + '.pdf'
          download.click()
        } finally { window.setTimeout(() => URL.revokeObjectURL(fileUrl), 1000) }
      } else {
        preview!.location.replace(url)
      }
      started = true
    })
  } catch (failure) {
    if (!controller.signal.aborted) {
      error.value = label
        ? 'The carrier label could not be downloaded. Check the connection and try again.'
        : 'The printable document could not be opened. Check the connection and try again.'
      emit('failure', failure)
    }
  } finally {
    if (!started) preview?.close()
    opening.value = false
  }
}

load()
onMounted(() => window.addEventListener('storage', sync))
onBeforeUnmount(() => {
  controller.abort()
  window.removeEventListener('storage', sync)
})
</script>

<template>
  <div class="print-document" role="group" :aria-label="label ? 'Carrier label PDF' : 'Printable document'">
    <button type="button" :disabled="!connected || opening || storageError || outcome === 'unconfirmed'" @click="open">{{ action }}</button>
    <p v-if="opening" role="status">{{ label ? 'Reading saved carrier label…' : 'Reading saved printable document…' }}</p>
    <p v-if="storageError" role="alert" class="warning">Print recovery storage is unavailable. Restore access to this browser’s local storage and reload.</p>
    <p v-if="error" role="alert" class="warning">{{ error }}</p>
    <template v-if="outcome === 'unconfirmed'">
      <p role="status">Print outcome unconfirmed. Check the paper and printer queue before trying again.</p>
      <div class="outcomes">
        <button type="button" :disabled="storageError" @click="resolve('printed')">Confirm printed</button>
        <button type="button" :disabled="storageError" @click="resolve('no-output')">Confirm no output</button>
      </div>
      <p>Confirm no output after checking that printing was canceled or failed and no copy remains queued.</p>
    </template>
    <p v-else-if="outcome === 'printed'" role="status">Printed output confirmed.</p>
    <p v-else-if="outcome === 'no-output'" role="status">No output confirmed.</p>
  </div>
</template>

<style scoped>
.print-document{margin-top:.4rem}.print-document p{margin:.35rem 0}.outcomes{display:flex;flex-wrap:wrap;gap:.45rem}
</style>
