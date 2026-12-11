<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ApiFailure, ContractFailure, explain, type Catalog } from './api'
import {
  getJob, jobStates, queueDevice, recordWeight, stationStates, unitWeight,
  type CameraEvidence, type DeviceRequest, type IntakeConfirmation, type ScaleEvidence, type Station, type StationContext,
  type StationJob, type TareEvidence
} from './intakeStation'
import { itemLabel } from './receiving'
import IntakeCameraPreview from './IntakeCameraPreview.vue'
import * as valid from './validators.cjs'

const props = defineProps<{
  context: StationContext; scopeKey: string; enabled: boolean; stations: Station[]; catalog: Catalog[];
  catalogId: string; quantity?: number; remaining: number
}>()
const emit = defineEmits<{
  identify: [id: string]; count: [quantity: number]; evidence: [IntakeConfirmation | null]; failure: [unknown]
}>()
type DeviceKind = DeviceRequest['kind']
type UnitWeight = NonNullable<Awaited<ReturnType<typeof unitWeight>>['weight']>
type CameraJob = { job: StationJob; reading: CameraEvidence }
const stations = computed(() => props.stations.filter(station =>
  station.capabilities.includes('camera_recognition') || station.capabilities.includes('scale_tare') ||
  station.capabilities.includes('scale_sample')))
const stationId = ref('')
const chosen = computed(() => stations.value.find(station => station.id === stationId.value))
const canTare = computed(() => chosen.value?.capabilities.includes('scale_tare') ?? false)
const canSample = computed(() => chosen.value?.capabilities.includes('scale_sample') ?? false)
const hasScale = computed(() => canTare.value || canSample.value)
const selected = computed(() => props.catalog.find(item => item.id === props.catalogId))
const catalogKey = computed(() => selected.value ? selected.value.id + ':' + selected.value.revision : '')
const ready = computed(() => props.enabled && chosen.value?.state === 'online')
const draft = ref(crypto.randomUUID())
const working = ref(false), weightBusy = ref(false), message = ref(''), weightIssue = ref('')
const unfinished = shallowRef<DeviceRequest>()
const camera = shallowRef<CameraJob>()
const preview = ref<InstanceType<typeof IntakeCameraPreview>>()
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

function clearReading() {
  ++generation
  working.value = false
  unfinished.value = undefined
  camera.value = undefined
  acceptedCamera.value = undefined
  cameraLabel.value = ''
  tare.value = undefined
  sample.value = undefined
  acceptedScale.value = undefined
  acceptedQuantity.value = undefined
  message.value = ''
}
watch([() => props.scopeKey, () => props.context.workspaceId, () => props.context.csrf, stationId], () => {
  draft.value = crypto.randomUUID()
  clearReading()
}, { flush: 'sync' })
watch(catalogKey, clearReading, { flush: 'sync' })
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
  if (!station || !ready.value || working.value || weightBusy.value || !station.capabilities.includes(kind) ||
      (kind === 'camera_recognition' && preview.value?.pending) ||
      (unfinished.value && unfinished.value.kind !== kind)) return
  const request = generation
  const context = props.context
  const identifiers = { commandId: crypto.randomUUID(), draftId: draft.value }
  if (kind === 'scale_sample' && !tareJobId) return
  const command: DeviceRequest = unfinished.value ?? (kind === 'scale_sample' ? { ...identifiers, kind, tareJobId } : { ...identifiers, kind })
  unfinished.value = command
  working.value = true
  message.value = ''
  if (kind === 'camera_recognition') {
    preview.value?.stop()
    camera.value = undefined
    acceptedCamera.value = undefined
    cameraLabel.value = ''
  } else {
    sample.value = undefined
    acceptedScale.value = undefined
    if (kind === 'scale_tare') tare.value = undefined
  }
  try {
    let job = await queueDevice(context, station.id, command)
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
    if (job.state !== 'succeeded') { message.value = jobStates[job.state] ?? job.state; return }
    if (kind === 'camera_recognition' && valid.IntakeStationCameraEvidence(job.evidence)) camera.value = { job, reading: job.evidence }
    else if (kind === 'scale_tare' && valid.IntakeStationTareEvidence(job.evidence)) tare.value = { job, reading: job.evidence }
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
      if (error instanceof ApiFailure && error.detail && [400, 403, 404, 409].includes(error.status)) unfinished.value = undefined
      message.value = explain(error)
      emit('failure', error)
    }
  } finally {
    if (request === generation) working.value = false
  }
}

function matches(candidate: CameraEvidence['candidates'][number]) {
  const type = candidate.itemType === 'minifig' ? 'minifigure' : candidate.itemType
  return props.catalog.filter(item => item.itemType === type && item.itemNumber.toUpperCase() === candidate.itemNumber.toUpperCase())
}
async function confirmCamera(index: number, item: Catalog) {
  const result = camera.value
  if (!props.enabled || !result || working.value || !matches(result.reading.candidates[index]).includes(item)) return
  emit('identify', item.id)
  await nextTick()
  if (!props.enabled || result.job.draftId !== draft.value || selected.value?.id !== item.id || selected.value.revision !== item.revision) return
  acceptedCamera.value = { stationId: result.job.stationId, jobId: result.job.id, candidateIndex: index }
  cameraLabel.value = itemLabel(props.catalog, item.id)
  camera.value = undefined
}
function confirmCount() {
  if (!props.enabled || working.value || weightBusy.value || !proposed.value || !weight.value || !tare.value || !sample.value) return
  acceptedQuantity.value = proposed.value
  acceptedScale.value = { stationId: sample.value.job.stationId, tareJobId: tare.value.job.id, sampleJobId: sample.value.job.id,
    weightId: weight.value.id }
  emit('count', proposed.value)
}
</script>

<template>
  <details v-if="stations.length" class="intake-assist" @toggle="closePreviewWhenCollapsed">
    <summary>Camera and counting scale</summary>
    <label>Intake workstation<select v-model="stationId" :disabled="working">
      <option value="">Choose a station</option>
      <option v-for="station in stations" :key="station.id" :value="station.id">{{ station.name }} · {{ stationStates[station.state] }}</option>
    </select></label>
    <p v-if="chosen && !ready" role="status">Station controls are unavailable. Typed item and quantity entry is available when the workspace is connected.</p>
    <p v-if="message" class="warning" role="alert">{{ message }}</p>
    <p v-if="unfinished && working" role="status">Waiting for the station reading…</p>
    <button v-if="unfinished && !working" type="button" :disabled="!ready" @click="run(unfinished.kind)">Check pending station reading</button>
    <section v-if="chosen?.capabilities.includes('camera_recognition')" aria-label="Camera identification">
      <IntakeCameraPreview v-if="!working && !unfinished" :key="chosen.id" ref="preview" :station-name="chosen.name" />
      <button type="button" :disabled="!ready || working || !!unfinished || preview?.pending" @click="run('camera_recognition')">Capture item</button>
      <p>Capture item sends one image from the selected station camera to Brickognize.</p>
      <p v-if="acceptedCamera" role="status">Camera match confirmed · {{ cameraLabel }}
        <button type="button" @click="acceptedCamera = undefined; cameraLabel = ''">Use manual identification</button>
      </p>
      <template v-if="camera">
        <p v-if="camera.reading.colors?.length">Suggested colors · {{ camera.reading.colors.map(color => color.name).join(', ') }}</p>
        <p v-if="!camera.reading.candidates.length">No item match. Identify the item manually.</p>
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
        <div v-if="weightLoaded" class="intake-weights">
          <label>Reference grams per piece<input v-model="grams" inputmode="decimal" maxlength="13"></label>
          <label>Reference weight source<input v-model="source" maxlength="160"></label>
          <button type="button" :disabled="!enabled || !validWeight || weightBusy || working" @click="saveWeight">Save reference weight</button>
        </div>
        <div v-if="weight" class="intake-actions">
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
      </template>
    </section>
  </details>
</template>

<style scoped>
.intake-assist{grid-column:1/-1;border:1px solid var(--line);border-radius:.35rem;padding:.7rem;overflow-wrap:anywhere}
.intake-assist summary{cursor:pointer;font-weight:600}.intake-assist section,.intake-assist p,.intake-assist button{margin:.4rem 0}
.intake-assist label{display:grid;gap:.25rem;max-width:23rem}.intake-actions,.intake-weights{display:flex;flex-wrap:wrap;align-items:end;gap:.55rem}
</style>
