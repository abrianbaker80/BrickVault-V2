<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ApiFailure, ContractFailure, explain, type Catalog } from './api'
import {
  getJob, jobStates, queueDevice, recordWeight, stationStates, unitWeight,
  type CameraEvidence, type DeviceRequest, type IntakeConfirmation, type ScaleEvidence, type Station, type StationContext,
  type StationJob, type TareEvidence
} from './intakeStation'
import { itemLabel } from './receiving'
import type { CatalogSeed } from './addPart'
import IntakeCameraPreview from './IntakeCameraPreview.vue'
import * as valid from './validators.cjs'

const props = defineProps<{
  context: StationContext; scopeKey: string; enabled: boolean; stations: Station[]; catalog: Catalog[];
  catalogId: string; quantity?: number; remaining: number; bench?: boolean; benchEnabled?: boolean; benchHidden?: boolean
}>()
const emit = defineEmits<{
  identify: [id: string]; suggest: [id: string]; count: [quantity: number]; evidence: [IntakeConfirmation | null];
  narrow: [itemNumber: string, type: string];
  registerItem: [seed: CatalogSeed, index: number]; requestCapture: [];
  failure: [unknown]; refreshStations: []
}>()
type DeviceKind = DeviceRequest['kind']
const scaleFailure = {
  no_reports: 'The scale sent no complete weight reports. Check its connection and continuous output.',
  unusable_reports: 'The scale sent reports without a usable stable weight. Check the displayed units and wait for a steady reading.',
  unstable_readings: 'Usable readings arrived, but they did not stay stable long enough. Let the scale settle and try again.',
}
type UnitWeight = NonNullable<Awaited<ReturnType<typeof unitWeight>>['weight']>
type CameraJob = { job: StationJob; reading: CameraEvidence }
const stationId = defineModel<string>('stationId', { default: '' })
// Keep the selected station visible when it reports a disconnect. A saved
// request still belongs to that station even if it has no devices right now.
const stations = computed(() => props.stations.filter(station =>
  station.id === stationId.value || station.capabilities.includes('camera_recognition') ||
  station.capabilities.includes('scale_tare') || station.capabilities.includes('scale_sample')))
const previewEnabled = defineModel<boolean>('previewEnabled', { default: false })
const chosen = computed(() => stations.value.find(station => station.id === stationId.value))
const canTare = computed(() => chosen.value?.capabilities.includes('scale_tare') ?? false)
const canSample = computed(() => chosen.value?.capabilities.includes('scale_sample') ?? false)
const hasScale = computed(() => canTare.value || canSample.value)
const selected = computed(() => props.catalog.find(item => item.id === props.catalogId))
const catalogKey = computed(() => selected.value ? selected.value.id + ':' + selected.value.revision : '')
const ready = computed(() => props.enabled && chosen.value?.state === 'online')
const draft = ref(crypto.randomUUID())
const working = ref(false), weightBusy = ref(false), message = ref(''), weightIssue = ref('')
// The server holds the recognition result. Only new station requests need
// a fresh directory read. The receipt still verifies the original job.
const canReview = computed(() => (props.bench ? props.benchEnabled : props.enabled) && !working.value)
const unfinished = shallowRef<DeviceRequest>()
const checkingCapture = computed(() => unfinished.value?.kind === 'camera_recognition')
const canCheck = computed(() => checkingCapture.value ? props.enabled && !!chosen.value : ready.value)
const camera = shallowRef<CameraJob>()
const reviewing = ref<number>()
let editedDuringCapture = false
const preview = ref<InstanceType<typeof IntakeCameraPreview>>()
const stationCamera = computed(() => chosen.value?.capabilities.includes('camera_recognition') ?? false)
const canPreview = computed(() => props.bench ? unfinished.value?.kind !== 'camera_recognition' : !working.value && !unfinished.value)
function closePreviewWhenCollapsed(event: Event) {
  if (event.target instanceof HTMLDetailsElement && !event.target.open) preview.value?.stop()
}
const acceptedCamera = shallowRef<NonNullable<IntakeConfirmation['camera']>>()
const cameraLabel = ref('')
const tare = shallowRef<{ job: StationJob; reading: TareEvidence }>()
const sample = shallowRef<{ job: StationJob; reading: ScaleEvidence }>()
const acceptedScale = shallowRef<NonNullable<IntakeConfirmation['scale']>>()
const acceptedQuantity = ref<number>()
const weight = shallowRef<UnitWeight>()
const weightLoaded = ref(false)
const grams = ref(''), source = ref('')
let generation = 0
let weightGeneration = 0

// Use decimal digit ratios so positive ties agree with the server's decimal midpoint rule.
function scaledDigits(value: number) {
  const [mantissa, exponent = '0'] = String(value).split('e')
  const [whole, fraction = ''] = mantissa.split('.')
  return { digits: BigInt(whole + fraction), places: fraction.length - Number(exponent) }
}
const proposed = computed(() => {
  if (!sample.value?.reading.stable || sample.value.reading.grams <= 0 || !weight.value) return undefined
  const net = scaledDigits(sample.value.reading.grams), unit = scaledDigits(weight.value.gramsPerPiece)
  const numerator = net.digits * 10n ** BigInt(Math.max(0, unit.places - net.places))
  const denominator = unit.digits * 10n ** BigInt(Math.max(0, net.places - unit.places))
  const quantity = Number((2n * numerator + denominator) / (2n * denominator))
  return Number.isSafeInteger(quantity) && quantity >= 1 && quantity <= props.remaining ? quantity : undefined
})
const evidence = computed<IntakeConfirmation | null>(() => {
  if (!selected.value || (!acceptedCamera.value && !acceptedScale.value)) return null
  return { draftId: draft.value, catalogId: selected.value.id, catalogRevision: selected.value.revision,
    camera: acceptedCamera.value, scale: acceptedScale.value }
})
watch(evidence, value => emit('evidence', value), { flush: 'sync' })

function canKeepTare() {
  return props.bench && canSample.value && tare.value?.job.stationId === stationId.value &&
    Date.now() - Date.parse(tare.value.reading.sampledAt) < 10 * 60 * 1000
}
function clearReading(keepTare = false, keepCapture = false) {
  // A recognition result belongs to the current entry. Changing its catalog
  // choice invalidates confirmation while keeping the suggestions available.
  if (!keepCapture || unfinished.value?.kind !== 'camera_recognition') {
    ++generation
    working.value = false
    unfinished.value = undefined
    message.value = ''
  }
  if (!keepCapture) {
    camera.value = undefined
    reviewing.value = undefined
  }
  acceptedCamera.value = undefined
  cameraLabel.value = ''
  if (!keepTare) tare.value = undefined
  sample.value = undefined
  acceptedScale.value = undefined
  acceptedQuantity.value = undefined
}
watch(() => props.scopeKey, () => {
  draft.value = crypto.randomUUID()
  clearReading(!!canKeepTare())
}, { flush: 'sync' })
watch([() => props.context.workspaceId, () => props.context.csrf, stationId], () => {
  draft.value = crypto.randomUUID()
  clearReading()
}, { flush: 'sync' })
watch(catalogKey, () => clearReading(!!canKeepTare(), props.bench), { flush: 'sync' })
watch(canSample, (available, previouslyAvailable) => {
  if (available || !previouslyAvailable) return
  tare.value = undefined
  sample.value = undefined
  acceptedScale.value = undefined
  acceptedQuantity.value = undefined
  if (unfinished.value?.kind === 'scale_sample') {
    ++generation
    unfinished.value = undefined
    working.value = false
  }
})
watch(() => props.quantity, quantity => {
  if (quantity !== acceptedQuantity.value) acceptedScale.value = undefined
}, { flush: 'sync' })
onBeforeUnmount(() => {
  ++generation
  ++weightGeneration
})

async function loadWeight() {
  const item = selected.value
  const request = ++weightGeneration
  weight.value = undefined
  weightLoaded.value = false
  if (!item || !hasScale.value) return
  try {
    const current = await unitWeight(props.context.workspaceId, item.id)
    if (request !== weightGeneration) return
    if (current.catalogRevision !== item.revision) throw new Error('The catalog changed. Refresh the workspace before using reference weights.')
    weight.value = current.weight ?? undefined
    weightLoaded.value = true
  } catch (error) {
    if (request === weightGeneration) { weightIssue.value = explain(error); emit('failure', error) }
  }
}
watch([catalogKey, stationId, hasScale, () => props.enabled, () => props.context.workspaceId, () => props.context.csrf], () => {
  weightIssue.value = ''
  grams.value = ''
  source.value = ''
  if (props.enabled) void loadWeight()
}, { immediate: true })

const validWeight = computed(() => /^(?:[0-9]{1,6}(?:\.[0-9]{1,6})?|\.[0-9]{1,6})$/.test(grams.value.trim()) &&
  Number(grams.value) > 0 && source.value.trim().length > 0)
async function saveWeight() {
  const item = selected.value
  if (!item || !props.enabled || working.value || weightBusy.value || !weightLoaded.value || !validWeight.value) return
  const request = weightGeneration
  const commandId = crypto.randomUUID()
  const next = Number(grams.value)
  weightBusy.value = true
  weightIssue.value = ''
  sample.value = undefined
  acceptedScale.value = undefined
  try {
    const receipt = await recordWeight(props.context, { commandId, catalogId: item.id, catalogRevision: item.revision,
      expectedRevision: weight.value?.version ?? 0, gramsPerPiece: next, source: source.value.trim() })
    if (receipt.commandId !== commandId || receipt.kind !== 'intake-unit-weight') throw new ContractFailure()
    if (request === weightGeneration) { grams.value = ''; source.value = '' }
  } catch (error) {
    if (request === weightGeneration) { weightIssue.value = explain(error); emit('failure', error) }
  } finally {
    if (request === weightGeneration) await loadWeight()
    weightBusy.value = false
  }
}

async function run(kind: DeviceKind) {
  const station = chosen.value
  const tareJobId = tare.value?.job.id
  if (!station || working.value || (unfinished.value && unfinished.value.kind !== kind)) return
  const readCapture = checkingCapture.value
  if (readCapture ? !canCheck.value : !ready.value || !station.capabilities.includes(kind)) return
  if (kind !== 'camera_recognition' && weightBusy.value) return
  if (kind === 'scale_sample' && tare.value && Date.now() - Date.parse(tare.value.reading.sampledAt) >= 10 * 60 * 1000) {
    tare.value = undefined
    unfinished.value = undefined
    message.value = 'The tare expired. Empty the scale and tare again.'
    return
  }
  const request = generation
  const context = props.context
  const identifiers = { commandId: crypto.randomUUID(), draftId: draft.value }
  if (kind === 'scale_sample' && !tareJobId) return
  const command: DeviceRequest = unfinished.value ?? (kind === 'scale_sample' ? { ...identifiers, kind, tareJobId } : { ...identifiers, kind })
  if (!unfinished.value && kind === 'camera_recognition') editedDuringCapture = false
  unfinished.value = command
  working.value = true
  message.value = ''
  if (kind === 'camera_recognition') {
    preview.value?.stop()
    camera.value = undefined
    reviewing.value = undefined
    acceptedCamera.value = undefined
    cameraLabel.value = ''
  } else {
    sample.value = undefined
    acceptedScale.value = undefined
    if (kind === 'scale_tare') tare.value = undefined
  }
  try {
    // The broker uses the command ID as the job ID. A status check may
    // retrieve a lost reply, but must never enqueue an unreceived capture.
    let job = readCapture ? await getJob(context.workspaceId, station.id, command.commandId)
      : await queueDevice(context, station.id, command)
    const deadline = Date.now() + 35000
    while (request === generation && ['queued', 'dispatched'].includes(job.state) && Date.now() < deadline) {
      await new Promise(resolve => window.setTimeout(resolve, 650))
      if (request !== generation) return
      job = await getJob(context.workspaceId, station.id, job.id)
    }
    if (request !== generation) return
    if (job.draftId !== command.draftId || job.kind !== kind) throw new ContractFailure()
    if (['queued', 'dispatched'].includes(job.state)) throw new Error('The reading is pending. Check this same station job.')
    unfinished.value = undefined
    if (job.state !== 'succeeded') {
      if (kind === 'camera_recognition' && job.state === 'failed_before_effect')
        message.value = 'No image was sent for recognition. Check the camera or enter the item manually.'
      else if (kind === 'camera_recognition' && job.state === 'uncertain')
        message.value = 'Recognition could not be confirmed. One image may have reached Brickognize. Enter the item manually or choose Capture item to send a new photo.'
      else message.value = job.state === 'failed_before_effect' && kind !== 'camera_recognition' &&
        valid.IntakeStationScaleFailureEvidence(job.evidence) ? scaleFailure[job.evidence.reason] : jobStates[job.state] ?? job.state
      return
    }
    if (kind === 'camera_recognition' && valid.IntakeStationCameraEvidence(job.evidence)) {
      camera.value = { job, reading: job.evidence }
      const best = props.bench && !editedDuringCapture ? clearCandidate(job.evidence) : undefined
      if (best) reviewCandidate(best.index)
    } else if (kind === 'scale_tare' && valid.IntakeStationTareEvidence(job.evidence)) {
      tare.value = { job, reading: job.evidence }
      emit('refreshStations')
    }
    else if (kind === 'scale_sample' && valid.IntakeStationScaleEvidence(job.evidence)) {
      if (!tare.value || job.evidence.tareJobId !== tare.value.job.id ||
          Date.parse(job.evidence.sampledAt) <= Date.parse(tare.value.reading.sampledAt)) {
        message.value = 'Tare the scale again before reading the batch.'
        return
      }
      sample.value = { job, reading: job.evidence }
    } else throw new ContractFailure()
  } catch (error) {
    if (request === generation) {
      if (error instanceof ApiFailure && error.detail && [400, 403, 404, 409].includes(error.status)) {
        unfinished.value = undefined
        if (error.detail.code === 'station_tare_mismatch') tare.value = undefined
      }
      message.value = explain(error)
      emit('failure', error)
    }
  } finally {
    if (request === generation) working.value = false
  }
}

type Candidate = CameraEvidence['candidates'][number]
function sameItem(candidate: Candidate, item: Catalog) {
  const type = candidate.itemType === 'minifig' ? 'minifigure' : candidate.itemType
  return item.itemType === type && item.itemNumber.toUpperCase() === candidate.itemNumber.toUpperCase()
}
function matches(candidate: Candidate) {
  return props.catalog.filter(item => sameItem(candidate, item))
}
function clearCandidate(reading: CameraEvidence) {
  const ranked = reading.candidates.map((candidate, index) => ({ candidate, index }))
    .sort((a, b) => (b.candidate.confidence ?? 0) - (a.candidate.confidence ?? 0))
  const best = ranked[0]
  const confidence = best?.candidate.confidence ?? 0
  if (!best || confidence < .8 || confidence - (ranked[1]?.candidate.confidence ?? 0) < .15) return
  return best
}
function manualEdit() {
  if (unfinished.value?.kind === 'camera_recognition') editedDuringCapture = true
}
function reviewCandidate(index: number) {
  const reading = camera.value?.reading
  const candidate = reading?.candidates[index]
  if (!props.benchEnabled || !candidate) return
  reviewing.value = index
  const registered = matches(candidate)
  if (registered.length === 1) emit('suggest', registered[0].id)
  else emit('narrow', candidate.itemNumber, candidate.itemType)
}
function registerCandidate(index: number) {
  const candidate = camera.value?.reading.candidates[index]
  if (!candidate) return
  emit('registerItem', { itemNumber: candidate.itemNumber, name: candidate.name,
    itemType: candidate.itemType === 'minifig' ? 'minifigure' : candidate.itemType }, index)
}
const review = computed(() => {
  const reading = camera.value?.reading
  const candidate = reviewing.value === undefined ? undefined : reading?.candidates[reviewing.value]
  if (!candidate) return undefined
  return { ...candidate, colorName: candidate.itemType === 'part' ? candidate.colorName ?? reading?.colors?.[0]?.name : undefined }
})
function leaveReview() { reviewing.value = undefined }
function useManualIdentity() {
  acceptedCamera.value = undefined
  cameraLabel.value = ''
  camera.value = undefined
  leaveReview()
}
function reviewRegistration(item: Catalog, index = reviewing.value) {
  const candidate = index === undefined ? undefined : camera.value?.reading.candidates[index]
  reviewing.value = candidate && sameItem(candidate, item) ? index : undefined
  return review.value
}
async function confirmCamera(index: number, item: Catalog) {
  const result = camera.value
  if (!canReview.value || !result || !matches(result.reading.candidates[index]).includes(item)) return
  emit('identify', item.id)
  await nextTick()
  if (!canReview.value || result.job.draftId !== draft.value || selected.value?.id !== item.id || selected.value.revision !== item.revision) return
  acceptedCamera.value = { stationId: result.job.stationId, jobId: result.job.id, candidateIndex: index }
  cameraLabel.value = itemLabel(props.catalog, item.id)
  if (!props.bench) camera.value = undefined
}
async function chooseRecognizedVariant(id: string) {
  const item = props.catalog.find(row => row.id === id)
  const index = reviewing.value
  if (!item || index === undefined || !review.value || !sameItem(review.value, item)) return false
  await confirmCamera(index, item)
  return true
}
function confirmCount() {
  if (!props.enabled || working.value || weightBusy.value || !proposed.value || !weight.value || !tare.value || !sample.value) return
  acceptedQuantity.value = proposed.value
  acceptedScale.value = { stationId: sample.value.job.stationId, tareJobId: tare.value.job.id, sampleJobId: sample.value.job.id,
    weightId: weight.value.id }
  emit('count', proposed.value)
}
const canCapture = computed(() => ready.value && stationCamera.value && !working.value && !unfinished.value && !preview.value?.pending)
// A pending station command must remain recoverable even before any
// catalog candidate has been selected. A reusable tare alone is not an entry.
const stationPending = computed(() => working.value || !!unfinished.value || weightBusy.value)
const hasReading = computed(() => !!(camera.value?.reading.candidates.length || camera.value?.reading.colors?.length || sample.value))
defineExpose({ canCapture, canReview, stationPending, hasReading, capture: () => run('camera_recognition'), manualEdit, review, leaveReview, reviewRegistration, chooseRecognizedVariant, useManualIdentity })
</script>

<template>
  <component :is="bench ? 'div' : 'details'" v-if="bench || stations.length" class="intake-assist" :class="{ bench }" @toggle="closePreviewWhenCollapsed">
    <summary v-if="!bench">Camera and counting scale</summary>
    <label>Intake workstation<select v-model="stationId" :disabled="working">
      <option value="">Choose a station</option>
      <option v-for="station in stations" :key="station.id" :value="station.id">{{ station.name }} · {{ stationStates[station.state] }}</option>
    </select></label>
    <p v-if="chosen && !ready" role="status">Station controls are unavailable. Typed item and quantity entry is available when the workspace is connected.</p>
    <p v-if="message" class="warning" role="alert">{{ message }}</p>
    <p v-if="unfinished && working" role="status">Waiting for the station reading…</p>
    <button v-if="unfinished && !working" type="button" :disabled="!canCheck" @click="run(unfinished.kind)">Check pending station reading</button>
    <section v-if="bench || stationCamera || camera || acceptedCamera || checkingCapture" aria-label="Camera identification">
      <IntakeCameraPreview v-if="(bench || stationCamera) && canPreview && !benchHidden" :key="bench ? 'local' : chosen?.id" ref="preview" :station-name="chosen?.name"
        :framed="bench" :auto-start="bench && stationCamera && ready && previewEnabled" @preference="previewEnabled = $event">
        <template v-if="bench" #actions>
          <button type="button" :disabled="!canCapture"
            aria-keyshortcuts="Control+Shift+C" @click="emit('requestCapture')">Capture item</button>
        </template>
      </IntakeCameraPreview>
      <p v-else-if="bench" class="capture-frame" role="status">{{ working ? 'Capturing the part…' : 'Waiting for capture confirmation…' }}</p>
      <button v-if="!bench && stationCamera" type="button" :disabled="!canCapture"
        @click="run('camera_recognition')">Capture item</button>
      <p v-if="chosen && !stationCamera" role="status">No camera is available at {{ chosen.name }}. Reconnect it, choose another station or type the item manually.</p>
      <p v-else-if="bench && !stationCamera">Preview uses the IPEVO on this computer. Choose a paired camera station to capture, or enter the part manually.</p>
      <p v-else><template v-if="bench">Preview uses the IPEVO on this computer. </template>Capture item sends one image from the selected station camera to Brickognize.</p>
      <p v-if="acceptedCamera" class="capture-result" role="status">Camera match confirmed<span v-if="!bench"> · {{ cameraLabel }}</span>
        <button type="button" @click="useManualIdentity">Use manual identification</button>
      </p>
      <template v-else-if="camera">
        <p v-if="camera.reading.colors?.length">Suggested colors · {{ camera.reading.colors.map(color => color.name).join(', ') }}</p>
        <p v-if="!camera.reading.candidates.length" role="status">No item match. Identify the item manually.</p>
        <template v-else-if="bench">
          <p role="status">{{ camera.reading.candidates.length === 1 ? '1 possible match' : camera.reading.candidates.length + ' possible matches' }} · Check the physical item and color.</p>
          <ul class="camera-matches" aria-label="Camera matches">
            <li v-for="(candidate, index) in camera.reading.candidates" :key="index">
              <button v-if="matches(candidate).length" type="button" :disabled="!canReview" :aria-pressed="reviewing === index"
                @click="reviewCandidate(index)">Review {{ candidate.itemNumber }}</button>
              <button v-else type="button" :disabled="!canReview" @click="registerCandidate(index)">Register {{ candidate.itemNumber }}</button>
              <span>{{ candidate.name }}<small v-if="candidate.confidence != null"> · {{ Math.round(candidate.confidence * 100) }}% match</small></span>
            </li>
          </ul>
        </template>
        <ul v-else>
          <li v-for="(candidate, index) in camera.reading.candidates" :key="index">
            <strong>{{ candidate.name }}</strong> · {{ candidate.itemNumber }}<span v-if="candidate.colorName"> · {{ candidate.colorName }}</span>
            <template v-if="matches(candidate).length">
              <p>Check the physical color, condition and variant before choosing a catalog item.</p>
              <button v-for="item in matches(candidate)" :key="item.id" type="button" :disabled="!enabled"
                @click="confirmCamera(index, item)">Use {{ itemLabel(catalog, item.id) }}</button>
            </template>
            <p v-else>Choose another suggestion or <a href="#catalog" target="_blank" rel="noopener">register the item in Catalog</a>.</p>
          </li>
        </ul>
      </template>
    </section>
    <section v-if="hasScale" aria-label="Counting scale">
      <p v-if="!selected">Choose an identified catalog item to use a scale count.</p>
      <template v-else>
        <p v-if="weight">{{ weight.gramsPerPiece }} g per piece · {{ weight.source }} · version {{ weight.version }}</p>
        <p v-else-if="weightLoaded">No reference weight for this catalog revision. Record one or count the pieces manually.</p>
        <p v-if="weightIssue" class="warning" role="alert">{{ weightIssue }}</p>
        <div v-if="weight && bench" class="intake-actions">
          <button v-if="!tare" type="button" :disabled="!ready || !canTare || working || weightBusy || !!unfinished" @click="run('scale_tare')">Tare empty scale</button>
          <button v-else type="button" :disabled="!ready || !canSample || working || weightBusy || !!unfinished" @click="run('scale_sample')">Count on scale</button>
          <button v-if="tare" type="button" :disabled="!ready || !canTare || working || !!unfinished" @click="run('scale_tare')">Tare again</button>
        </div>
        <div v-else-if="weight" class="intake-actions">
          <button type="button" :disabled="!ready || !canTare || working || weightBusy || !!unfinished" @click="run('scale_tare')">Tare empty scale</button>
          <button type="button" :disabled="!ready || !canSample || working || weightBusy || !!unfinished || !tare" @click="run('scale_sample')">Read identical pieces</button>
        </div>
        <p v-if="tare && !sample" role="status">Tare confirmed. Place only identical pieces on the scale.</p>
        <template v-if="sample">
          <p role="status">{{ sample.reading.grams }} g net · {{ sample.reading.stable ? 'Stable' : 'Unstable' }}<span v-if="proposed"> · {{ proposed }} estimated pieces</span></p>
          <p v-if="!proposed">Read a fresh stable batch within the remaining quantity or count the pieces manually.</p>
          <button v-if="proposed && !acceptedScale" type="button" :disabled="!enabled || working || weightBusy" @click="confirmCount">Confirm {{ proposed }} inspected pieces</button>
          <button v-if="acceptedScale" type="button" @click="acceptedScale = undefined">Use manual count</button>
        </template>
        <component :is="bench && weight ? 'details' : 'div'" v-if="weightLoaded" class="reference-weight">
          <summary v-if="bench && weight">Change reference weight</summary>
          <div class="intake-weights">
            <label>Reference grams per piece<input v-model="grams" inputmode="decimal" maxlength="13"></label>
            <label>Reference weight source<input v-model="source" maxlength="160"></label>
            <button type="button" :disabled="!enabled || !validWeight || weightBusy || working" @click="saveWeight">Save reference weight</button>
          </div>
        </component>
      </template>
    </section>
  </component>
</template>

<style scoped>
.intake-assist{grid-column:1/-1;border:1px solid var(--line);border-radius:.35rem;padding:.7rem;overflow-wrap:anywhere}
.intake-assist summary{cursor:pointer;font-weight:600}.intake-assist section,.intake-assist p,.intake-assist button{margin:.4rem 0}
.intake-assist label{display:grid;gap:.25rem;max-width:23rem}.intake-actions,.intake-weights{display:flex;flex-wrap:wrap;align-items:end;gap:.55rem}
.bench{border:0;padding:0}.bench section+section{margin-top:1rem;padding-top:.6rem;border-top:1px solid var(--line)}
.camera-matches{list-style:none;padding:0;margin:0;max-height:12rem;overflow:auto}
.camera-matches li{display:flex;align-items:center;flex-wrap:wrap;gap:.1rem .6rem}
.camera-matches li span{flex:1 1 9rem}.camera-matches small{color:var(--muted)}
.camera-matches button{max-width:100%;white-space:normal;overflow-wrap:anywhere}
.camera-matches button[aria-pressed=true]{background:#eaf5ed;border-color:#286448;color:#173d2b}
.capture-frame{display:grid;place-items:center;height:clamp(10rem,27vh,18rem);background:#181f1b;color:#e5eee8;border-radius:.4rem}
.bench .capture-result{display:flex;align-items:center;gap:.4rem .65rem;flex-wrap:wrap}
.bench .reference-weight{margin-top:.4rem}.bench .reference-weight .intake-weights{margin-top:.4rem}
@media(max-width:600px){.capture-frame{height:auto;aspect-ratio:4/3}}
</style>
