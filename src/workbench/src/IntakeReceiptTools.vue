<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ApiFailure, explain } from './api'
import { time } from './presentation'
import {
  cancelLabel, jobStates, labelMedia, queueLabel, reassignSavedLabel, receiptEvidence, receiptJobs, releaseLabel, resumeSavedLabel, reviewLabel, stationStates,
  type LabelMode, type Station, type StationContext, type StationJob
} from './intakeStation'

const props = defineProps<{ context: StationContext; deliveryId: string; minifigure: boolean; ready: boolean; stations: Station[]; expanded?: boolean }>()
const emit = defineEmits<{ failure: [unknown]; refreshStations: [] }>()
const open = ref(!!props.expanded), reading = ref(false), loaded = ref(false), busy = ref(false), message = ref('')
const stationId = ref(''), mode = ref<LabelMode>('queued'), media = ref(false), note = ref('')
const heldMedia = ref(false)
const reassigning = ref(false), newStation = ref(''), noSubmission = ref(false)
const evidence = shallowRef<Awaited<ReturnType<typeof receiptEvidence>>>()
const jobs = ref<StationJob[]>([])
const latest = computed(() => jobs.value[0])
const activeIntent = computed(() => evidence.value?.labelIntent)
const savedRequest = computed(() => activeIntent.value && !jobs.value.some(job => job.id === activeIntent.value?.jobId) ? activeIntent.value : undefined)
const isReview = computed(() => latest.value?.state === 'submitted' || latest.value?.state === 'uncertain')
const printers = computed(() => props.stations.filter(station => station.capabilities.includes('minifig_label') &&
  (station.state === 'online' || station.state === 'offline')))
const station = computed(() => printers.value.find(item => item.id === stationId.value))
const heldReady = computed(() => props.ready && loaded.value && !reading.value && !busy.value && latest.value?.state === 'held' &&
  printers.value.some(item => item.id === latest.value?.stationId && item.state === 'online'))
const replacements = computed(() => printers.value.filter(item => item.state === 'online' && item.id !== activeIntent.value?.stationId))
const canReassign = computed(() => !!activeIntent.value && (savedRequest.value
  ? props.stations.find(item => item.id === activeIntent.value?.stationId)?.state !== 'online'
  : latest.value?.id === activeIntent.value.jobId && latest.value.state === 'cancelled'))
const canIssue = computed(() => props.ready && loaded.value && !reading.value && !busy.value &&
  (!latest.value || ['confirmed_printed', 'confirmed_not_printed', 'failed_before_effect', 'cancelled'].includes(latest.value.state)))
const pending = ref<{ stationId: string; commandId: string; mode: LabelMode; replacesJobId?: string }>()
let generation = 0
let timer: number | undefined

function failure(error: unknown) { message.value = explain(error); emit('failure', error) }
function cancelTimer() { window.clearTimeout(timer); timer = undefined }

async function refresh() {
  if (!open.value || !props.ready) return
  const request = ++generation
  cancelTimer()
  reading.value = true
  try {
    const [saved, history] = await Promise.all([receiptEvidence(props.context.workspaceId, props.deliveryId),
      receiptJobs(props.context.workspaceId, props.deliveryId)])
    if (request !== generation) return
    evidence.value = saved
    jobs.value = history
    loaded.value = true
    if (pending.value && history.some(job => job.id === pending.value?.commandId)) pending.value = undefined
    if (latest.value && ['queued', 'dispatched'].includes(latest.value.state)) timer = window.setTimeout(refresh, 2500)
  } catch (error) {
    if (request === generation) { loaded.value = false; failure(error) }
  } finally {
    if (request === generation) reading.value = false
  }
}
watch([open, () => props.ready], () => {
  ++generation
  cancelTimer()
  loaded.value = false
  reading.value = false
  if (open.value && props.ready) void refresh()
}, { immediate: true })
watch([stationId, mode], () => { media.value = false })
watch(() => activeIntent.value?.jobId, () => { reassigning.value = false; newStation.value = ''; noSubmission.value = false; media.value = false })
watch(() => latest.value?.id, () => { note.value = '' })
watch([() => latest.value?.id, heldReady], () => { heldMedia.value = false })
onBeforeUnmount(() => { ++generation; cancelTimer() })

async function issue() {
  const selectedMode = pending.value?.mode ?? mode.value
  if (!canIssue.value || (selectedMode === 'direct' && !media.value) ||
      (!pending.value && (!station.value || (selectedMode === 'direct' && station.value.state !== 'online')))) return
  const exact = pending.value ?? { stationId: stationId.value, commandId: crypto.randomUUID(), mode: mode.value, replacesJobId: latest.value?.id }
  pending.value = exact
  busy.value = true
  cancelTimer()
  message.value = ''
  media.value = false
  try {
    await queueLabel(props.context, exact.stationId, { commandId: exact.commandId, kind: 'minifig_label',
      receiptId: props.deliveryId, mode: exact.mode, replacesJobId: exact.replacesJobId,
      confirmedMedia: exact.mode === 'direct' ? labelMedia : undefined })
  } catch (error) {
    if (error instanceof ApiFailure && error.detail && [400, 403, 404, 409].includes(error.status)) pending.value = undefined
    failure(error)
  } finally {
    await refresh()
    busy.value = false
    emit('refreshStations')
  }
}

async function sendSaved() {
  const intent = savedRequest.value
  if (!canIssue.value || !intent || (intent.mode === 'direct' && !media.value)) return
  busy.value = true
  cancelTimer()
  message.value = ''
  media.value = false
  try { await resumeSavedLabel(props.context, props.deliveryId, intent.mode === 'direct' ? labelMedia : undefined) }
  catch (error) { failure(error) }
  finally { await refresh(); busy.value = false }
}

async function reassign() {
  const current = activeIntent.value
  if (!canIssue.value || !current || !canReassign.value || !newStation.value || !noSubmission.value) return
  busy.value = true
  message.value = ''
  try { await reassignSavedLabel(props.context, props.deliveryId, current.jobId, newStation.value) }
  catch (error) { failure(error) }
  finally { await refresh(); busy.value = false }
}

async function settle(outcome: 'release' | 'cancel' | 'confirmed_printed' | 'confirmed_not_printed') {
  const job = latest.value
  if (!job || !loaded.value || !props.ready || busy.value) return
  if (outcome === 'release' && (!heldReady.value || !heldMedia.value)) return
  if ((outcome === 'confirmed_printed' || outcome === 'confirmed_not_printed') && !note.value.trim()) return
  busy.value = true
  cancelTimer()
  message.value = ''
  try {
    if (outcome === 'release') await releaseLabel(props.context, job)
    else if (outcome === 'cancel') await cancelLabel(props.context, job)
    else await reviewLabel(props.context, job, outcome, note.value.trim())
  } catch (error) { failure(error) }
  finally { await refresh(); busy.value = false }
}
</script>

<template>
  <details class="receipt-tools" :open="open" @toggle="open = ($event.target as HTMLDetailsElement).open">
    <summary>{{ minifigure ? 'Intake evidence and minifigure label' : 'Intake evidence' }}</summary>
    <p v-if="message" class="warning" role="alert">{{ message }}</p>
    <p v-if="!ready" role="status">Reconnect to read this receipt’s evidence.</p>
    <p v-if="reading && !loaded" role="status">Reading saved receipt evidence…</p>
    <p v-if="evidence?.camera">Camera suggestion · {{ evidence.camera.name }} · {{ evidence.camera.itemNumber }}
      <span v-if="evidence.camera.colorName"> · {{ evidence.camera.colorName }}</span> · Confirmed color ID {{ evidence.camera.confirmedColorId ?? 'Unknown' }}
      <small>{{ time(evidence.camera.capturedAt) }} · Reading {{ evidence.camera.jobId }}</small>
    </p>
    <p v-if="evidence?.scale">Scale count · {{ evidence.scale.confirmedQuantity }} pieces from {{ evidence.scale.netGrams }} g net
      <small>{{ evidence.scale.unitWeight.gramsPerPiece }} g per piece · {{ evidence.scale.unitWeight.source }} · Weight version {{ evidence.scale.unitWeight.version }}</small>
      <small>{{ time(evidence.scale.sampledAt) }} · Reading {{ evidence.scale.sampleJobId }}</small>
    </p>
    <p v-if="loaded && !evidence?.camera && !evidence?.scale">No station reading was attached to this receipt.</p>
    <p v-if="evidence?.labelIntent?.labelNotes">Bag notes · {{ evidence.labelIntent.labelNotes }}</p>
    <p v-if="evidence?.labelIntent?.labelPrice != null">Label price · {{ evidence.labelIntent.labelCurrency }} {{ evidence.labelIntent.labelPrice }}</p>
    <div v-if="minifigure || jobs.length || evidence?.labelIntent" class="label-controls">
      <button type="button" :disabled="!ready || busy || reading" @click="refresh">Read saved label status</button>
      <template v-if="loaded">
        <p v-if="latest" role="status">{{ jobStates[latest.state] }} · {{ stations.find(item => item.id === latest?.stationId)?.name ?? latest.stationId }}</p>
        <div v-if="latest?.state === 'held'" class="label-actions">
          <label class="check"><input type="checkbox" v-model="heldMedia" :disabled="!heldReady">
            I verified that 2.25 × 1.25 in labels are loaded.
          </label>
          <button type="button" :disabled="!heldReady || !heldMedia" @click="settle('release')">Print held label</button>
        </div>
        <button v-if="latest?.state === 'held' || latest?.state === 'queued'" type="button" :disabled="busy || !ready" @click="settle('cancel')">Cancel label job</button>
        <template v-if="isReview">
          <p>Check the paper and printer queue before confirming the output.</p>
          <label>Printer inspection note<input v-model="note" maxlength="240"></label>
          <div class="label-actions">
            <button type="button" :disabled="!ready || busy || !note.trim()" @click="settle('confirmed_printed')">Confirm printed label</button>
            <button type="button" :disabled="!ready || busy || !note.trim()" @click="settle('confirmed_not_printed')">Confirm no label printed</button>
          </div>
        </template>
        <div v-if="canReassign && replacements.length" class="label-actions">
          <button v-if="!reassigning" type="button" :disabled="!canIssue" @click="reassigning = true">Choose another label station</button>
          <template v-else>
            <label>Replacement label station<select v-model="newStation" :disabled="busy || !ready"><option value="">Choose a station</option>
              <option v-for="item in replacements" :key="item.id" :value="item.id">{{ item.name }}</option>
            </select></label>
            <label class="check"><input type="checkbox" v-model="noSubmission" :disabled="busy || !ready"> I checked that the previous station submitted no copy.</label>
            <button type="button" :disabled="!canIssue || !newStation || !noSubmission" @click="reassign">Reassign saved label</button>
            <button type="button" :disabled="busy" @click="reassigning = false">Keep label station</button>
          </template>
        </div>
        <template v-if="savedRequest">
          <p>Saved label request · {{ stations.find(item => item.id === savedRequest?.stationId)?.name ?? savedRequest.stationId }}</p>
          <label v-if="savedRequest.mode === 'direct'" class="check"><input type="checkbox" v-model="media" :disabled="busy || !ready">
            I verified that 2.25 × 1.25 in labels are loaded.
          </label>
          <button type="button" :disabled="!canIssue || (savedRequest.mode === 'direct' && !media)" @click="sendSaved">Send saved label request</button>
        </template>
        <template v-else-if="pending">
          <p>Check the original label request before issuing another.</p>
          <label v-if="pending.mode === 'direct'" class="check"><input type="checkbox" v-model="media" :disabled="busy || !ready">
            I verified that 2.25 × 1.25 in labels are loaded.
          </label>
          <button type="button" :disabled="!canIssue || (pending.mode === 'direct' && !media)" @click="issue">Check original label request</button>
        </template>
        <div v-else-if="!latest || ['confirmed_printed', 'confirmed_not_printed', 'failed_before_effect', 'cancelled'].includes(latest.state)" class="label-actions">
          <label>Label station<select v-model="stationId" :disabled="busy || !ready"><option value="">Choose a station</option>
            <option v-for="item in printers" :key="item.id" :value="item.id">{{ item.name }} · {{ stationStates[item.state] }}</option>
          </select></label>
          <label>Label mode<select v-model="mode" :disabled="busy || !ready"><option value="queued">Hold in print queue</option><option value="direct">Print directly</option></select></label>
          <label v-if="mode === 'direct'" class="check"><input type="checkbox" v-model="media" :disabled="busy || !ready">
            I verified that 2.25 × 1.25 in labels are loaded.
          </label>
          <button type="button" :disabled="!canIssue || !station || (mode === 'direct' && (!media || station.state !== 'online'))" @click="issue">
            {{ mode === 'direct' ? (latest ? 'Print same label again' : 'Print minifigure label') : (latest ? 'Queue same label again' : 'Queue minifigure label') }}
          </button>
        </div>
      </template>
    </div>
  </details>
</template>

<style scoped>
.receipt-tools{margin:.55rem 0;overflow-wrap:anywhere}.receipt-tools summary{cursor:pointer}
.receipt-tools p,.receipt-tools button{margin:.35rem 0}.label-actions{display:flex;align-items:end;gap:.5rem;flex-wrap:wrap}
.label-controls label:not(.check){display:grid;gap:.25rem}.check{display:flex;align-items:center;gap:.45rem}.check input{width:auto;min-height:0}
</style>
