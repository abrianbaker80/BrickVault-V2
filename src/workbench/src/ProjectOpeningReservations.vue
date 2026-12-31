<script setup lang="ts">
import { computed, nextTick, ref, shallowRef } from 'vue'
import type { Catalog, TransferControls } from './api'
import { reviewedName, openPlan, openingReservedFor, type OpeningReservation, type Project, type Requirement } from './buildProjects'
import ProjectOpeningReservationForm from './ProjectOpeningReservationForm.vue'
import ProjectOpeningCustody from './ProjectOpeningCustody.vue'
import { useBinRegistry } from './useBinRegistry'

const props = defineProps<{ project: Project; line: Requirement; controls: TransferControls; ready: boolean; custody: boolean; catalog: Catalog[] }>()
const emit = defineEmits<{ refresh: []; failure: [unknown] }>()
type Action = 'checkout' | 'return' | 'release'
const draft = shallowRef<{ project: Project; line: Requirement; hold: OpeningReservation; action: Action; reviewedCatalog?: Catalog }>()
const bins = useBinRegistry()
const panel = ref<HTMLElement>(), opener = ref<HTMLButtonElement>()
const saved = ref(''), pending = ref(false)
const holds = computed(() => props.line.openingReservations ?? [])
const renamed = computed(() => reviewedName(props.line, props.catalog.find(c => c.id === props.line.catalog.id)))
const identityBlocked = computed(() => props.line.catalog.revision !== props.line.currentRevision && !renamed.value)
const enabled = computed(() => props.ready && props.controls.enabled && !props.controls.pending && openPlan(props.project))
const current = computed(() => {
  const reviewed = draft.value
  if (!enabled.value || !reviewed || reviewed.project.id !== props.project.id || reviewed.project.revision !== props.project.revision ||
      reviewed.line.catalog.id !== props.line.catalog.id || reviewed.line.catalog.revision !== props.line.catalog.revision) return false
  if (reviewed.action !== 'release' && (reviewed.line.currentRevision !== props.line.currentRevision ||
      reviewed.reviewedCatalog?.revision !== renamed.value?.revision || renamed.value?.name !== reviewed.reviewedCatalog?.name)) return false
  const hold = reviewed.hold
  return holds.value.some(live => live.holdId === hold.holdId && live.revision === hold.revision &&
    live.runId === hold.runId && live.positionId === hold.positionId && live.locationId === hold.locationId &&
    live.binCode === hold.binCode && live.inventoryId === hold.inventoryId && live.remainingQuantity === hold.remainingQuantity &&
    live.checkedOut === hold.checkedOut && live.projectLocationId === hold.projectLocationId && live.projectBinCode === hold.projectBinCode &&
    (reviewed.action === 'release' || (props.custody && (reviewed.action === 'return' || live.credited))))
})

function open(hold: OpeningReservation, action: Action, event: Event) {
  if (!enabled.value) return
  opener.value = event.currentTarget as HTMLButtonElement
  saved.value = ''; pending.value = false
  draft.value = { project: props.project, line: props.line, hold, action, reviewedCatalog: renamed.value }
}
async function close() {
  draft.value = undefined
  await nextTick()
  if (opener.value?.isConnected && !opener.value.disabled) opener.value.focus()
  else (panel.value ?? document.getElementById('requirement-' + props.line.catalog.id))?.focus()
}
function confirmed() {
  saved.value = draft.value?.action === 'checkout' ? 'Opening pieces checked out to the project bin.' :
    draft.value?.action === 'return' ? 'Inspected opening pieces returned and released.' : 'Opening pieces released from this project.'
  void close()
  emit('refresh')
}
function awaiting() {
  pending.value = true
  void close()
}
</script>

<template>
  <section v-if="holds.length || draft || saved || (pending && controls.pending)" ref="panel" class="opening-reservations"
    tabindex="-1" :aria-label="'Opening reservations for ' + line.catalog.itemNumber">
    <h4>Opening reservations</h4>
    <p v-if="holds.length">{{ openingReservedFor(line) }} reserved from opening stock</p>
    <p v-if="saved" role="status">{{ saved }}</p>
    <p v-if="pending && controls.pending" role="status">Use Pending confirmations to retry the original reservation decision.</p>
    <ul v-if="holds.length" role="list">
      <li v-for="hold in holds" :key="hold.holdId">
        <div>
          <strong>{{ hold.binCode }} · {{ hold.remainingQuantity - (hold.checkedOut ?? 0) }} reserved</strong>
          <small v-if="hold.checkedOut">{{ hold.projectBinCode }} · {{ hold.checkedOut }} checked out</small>
          <small v-if="holds.length > 1">Reservation {{ hold.holdId }}</small>
          <small>Listing {{ hold.inventoryId }} · {{ hold.credited ? 'Counted toward coverage' : 'Review required' }}</small>
        </div>
        <button v-if="custody && hold.credited && (hold.checkedOut ?? 0) < hold.remainingQuantity"
          type="button" :disabled="!enabled || !bins.confirmed.value" @click="open(hold, 'checkout', $event)">Check out opening pieces</button>
        <small v-if="custody && hold.checkedOut && identityBlocked" role="status">Resolve the catalog identity change before returning these pieces.</small>
        <button v-if="custody && hold.checkedOut && !identityBlocked" type="button" :disabled="!enabled || !bins.confirmed.value"
          @click="open(hold, 'return', $event)">Return opening pieces</button>
        <button v-if="(hold.checkedOut ?? 0) < hold.remainingQuantity" type="button" :disabled="!enabled"
          @click="open(hold, 'release', $event)">Release opening pieces</button>
      </li>
    </ul>
    <ProjectOpeningReservationForm v-if="draft?.action === 'release'" action="release" :project="draft.project" :line="draft.line" :position="draft.hold"
      :hold="draft.hold" :maximum="draft.hold.remainingQuantity - (draft.hold.checkedOut ?? 0)" :controls="controls" :current="current" :reading="!ready"
      @close="close" @saved="confirmed" @pending="awaiting" />
    <ProjectOpeningCustody v-if="draft && draft.action !== 'release'" :action="draft.action" :reviewed-catalog="draft.reviewedCatalog" :project="draft.project" :line="draft.line" :hold="draft.hold"
      :controls="controls" :current="current" :reading="!ready" @failure="emit('failure', $event)"
      @close="close" @saved="confirmed" @pending="awaiting" />
  </section>
</template>

<style scoped>
.opening-reservations { display: grid; gap: .55rem; padding: .65rem; border: 1px solid var(--line); border-radius: .5rem; overflow-wrap: anywhere }
h4, p, ul { margin: 0 }
ul { padding: 0; list-style: none }
li { display: flex; align-items: center; flex-wrap: wrap; gap: .55rem; border-top: 1px solid var(--line); padding: .55rem 0 }
li div { flex: 1 1 13rem; min-width: 0 }
small { display: block; color: var(--muted) }
</style>
