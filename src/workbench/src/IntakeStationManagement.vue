<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { explain } from './api'
import { time } from './presentation'
import {
  cancelLabel, createStation, jobStates, releaseLabel, revokeStation, stationJobs, stationStates,
  type Station, type StationContext, type StationJob
} from './intakeStation'

const props = defineProps<{
  context: StationContext; ready: boolean; stations: Station[]; references: ReadonlyMap<string, string>; directoryError: string
}>()
const emit = defineEmits<{ refresh: []; failure: [unknown] }>()
const name = ref(''), message = ref(''), working = ref(false), revoke = ref<Station>()
const enrollment = ref<Awaited<ReturnType<typeof createStation>>>()
const selectedId = ref('')
const selected = computed(() => props.stations.find(station => station.id === selectedId.value))
const printStations = computed(() => props.stations.filter(station => station.capabilities.includes('minifig_label')))
const jobs = ref<StationJob[]>([])
const held = computed(() => jobs.value.filter(job => job.kind === 'minifig_label' && job.state === 'held'))
const recent = computed(() => jobs.value.filter(job => job.kind === 'minifig_label' && job.state !== 'held'))
const loaded = ref(false), copies = ref<string[]>([]), media = ref(false), reading = ref(false)
let generation = 0

function failure(error: unknown) { message.value = explain(error); emit('failure', error) }

async function pair() {
  if (!props.ready || !name.value.trim() || working.value) return
  working.value = true
  message.value = ''
  try {
    enrollment.value = await createStation(props.context, name.value.trim())
    name.value = ''
    emit('refresh')
  } catch (error) { failure(error) }
  finally { working.value = false }
}

async function revokeSelected() {
  const station = revoke.value
  if (!props.ready || !station || working.value) return
  working.value = true
  message.value = ''
  try {
    await revokeStation(props.context, station.id)
    if (enrollment.value?.station.id === station.id) enrollment.value = undefined
    revoke.value = undefined
    emit('refresh')
  } catch (error) { failure(error) }
  finally { working.value = false }
}

async function refreshJobs() {
  const station = selectedId.value
  if (!station || !props.ready) return
  const request = ++generation
  reading.value = true
  try {
    const current = await stationJobs(props.context.workspaceId, station)
    if (request !== generation) return
    jobs.value = current
    copies.value = copies.value.filter(id => held.value.some(job => job.id === id))
    loaded.value = true
  } catch (error) {
    if (request === generation) { loaded.value = false; failure(error) }
  } finally {
    if (request === generation) reading.value = false
  }
}

watch([selectedId, () => props.ready], () => {
  ++generation
  jobs.value = []
  copies.value = []
  media.value = false
  loaded.value = false
  reading.value = false
  void refreshJobs()
})

async function changeQueue(action: 'print' | 'cancel', target: StationJob[]) {
  if (!props.ready || !loaded.value || reading.value || working.value) return
  if (action === 'print' && (!media.value || selected.value?.state !== 'online')) return
  const station = selectedId.value
  const context = props.context
  working.value = true
  message.value = ''
  media.value = false
  try {
    for (const job of target) {
      if (!props.ready || selectedId.value !== station || props.context.workspaceId !== context.workspaceId) break
      if (action === 'print') await releaseLabel(context, job)
      else await cancelLabel(context, job)
    }
  } catch (error) { failure(error) }
  finally { await refreshJobs(); working.value = false }
}
</script>

<template>
  <details class="panel station-management">
    <summary>Intake stations</summary>
    <p v-if="directoryError" class="warning" role="status">{{ directoryError }}</p>
    <p v-if="message" class="warning" role="alert">{{ message }}</p>
    <button type="button" :disabled="working" @click="emit('refresh')">Refresh stations</button>
    <ul v-if="stations.length" aria-label="Intake stations">
      <li v-for="station in stations" :key="station.id">
        <strong>{{ station.name }}</strong> · {{ stationStates[station.state] }}
        <small v-if="station.agentVersion">Agent {{ station.agentVersion }} · Protocol {{ station.protocolVersion }}</small>
        <small v-if="station.lastSeenAt">Last seen {{ time(station.lastSeenAt) }}</small>
        <button v-if="station.state !== 'revoked'" type="button" :disabled="!ready || working" @click="revoke = station">Revoke {{ station.name }}</button>
      </li>
    </ul>
    <p v-else-if="ready">No stations paired.</p>
    <div v-if="revoke" class="cluster">
      <p>Revoke {{ revoke.name }}? Pair a new station to restore access.</p>
      <button type="button" :disabled="!ready || working" @click="revokeSelected">Confirm revocation</button>
      <button type="button" :disabled="working" @click="revoke = undefined">Keep station</button>
    </div>
    <form class="cluster" @submit.prevent="pair">
      <label>New station name<input v-model="name" maxlength="80" required :disabled="!ready || working"></label>
      <button type="submit" :disabled="!ready || working">Create pairing code</button>
    </form>
    <div v-if="enrollment" class="cluster" aria-label="Station pairing" role="group">
      <p>Enter this one-time code on {{ enrollment.station.name }} by {{ time(enrollment.expiresAt) }}.</p>
      <code>{{ enrollment.pairingCode }}</code>
      <button type="button" @click="enrollment = undefined">Hide pairing code</button>
    </div>
    <section v-if="printStations.length" aria-label="Minifigure label queue">
      <h3>Minifigure label queue</h3>
      <label>Print queue station<select v-model="selectedId" :disabled="working"><option value="">Choose a station</option>
        <option v-for="station in printStations" :key="station.id" :value="station.id">{{ station.name }} · {{ stationStates[station.state] }}</option>
      </select></label>
      <template v-if="selected">
        <button type="button" :disabled="!ready || working || reading" @click="refreshJobs">Refresh print queue</button>
        <p v-if="reading" role="status">Reading the station queue…</p>
        <p v-if="loaded && !held.length">No labels waiting to print.</p>
        <ul v-if="held.length" aria-label="Held labels">
          <li v-for="job in held" :key="job.id">
            <label class="check"><input v-model="copies" type="checkbox" :value="job.id" :disabled="!ready || working">
              {{ references.get(job.receiptId!) ?? job.receiptId }} · {{ time(job.createdAt) }}
            </label>
            <button type="button" :disabled="!ready || !loaded || working || reading" @click="changeQueue('cancel', [job])">Cancel held label</button>
          </li>
        </ul>
        <div v-if="held.length" class="cluster">
          <label class="check"><input v-model="media" type="checkbox" :disabled="!ready || working"> I verified that 2.25 × 1.25 in labels are loaded.</label>
          <button type="button" :disabled="!ready || !loaded || working || reading || !copies.length || !media || selected.state !== 'online'"
            @click="changeQueue('print', held.filter(job => copies.includes(job.id)))">Print queued labels</button>
        </div>
        <ul v-if="recent.length" aria-label="Recent label results">
          <li v-for="job in recent" :key="job.id">
            {{ references.get(job.receiptId!) ?? job.receiptId }} · {{ jobStates[job.state] }}
          </li>
        </ul>
      </template>
    </section>
  </details>
</template>

<style scoped>
.station-management{padding:1rem;overflow-wrap:anywhere}.station-management summary{cursor:pointer;font-weight:600}
.station-management button,.station-management form,.station-management section,.station-management ul{margin-top:.6rem}
label:not(.check){display:grid;gap:.25rem;max-width:22rem}small{display:block}
.cluster{display:flex;align-items:center;flex-wrap:wrap;gap:.6rem;margin-top:.6rem}
.check{display:flex;align-items:center;gap:.45rem}.check input{width:auto;min-height:0}
</style>
