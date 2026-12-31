<script setup lang="ts">
import { computed, nextTick, ref, shallowRef } from 'vue'
import type { TransferControls } from './api'
import { openPlan, openingReservedFor, type OpeningReservation, type Project, type Requirement } from './buildProjects'
import ProjectOpeningReservationForm from './ProjectOpeningReservationForm.vue'

const props = defineProps<{ project: Project; line: Requirement; controls: TransferControls; ready: boolean }>()
const emit = defineEmits<{ refresh: [] }>()
const draft = shallowRef<{ project: Project; line: Requirement; hold: OpeningReservation }>()
const panel = ref<HTMLElement>(), opener = ref<HTMLButtonElement>()
const saved = ref(false), pending = ref(false)
const holds = computed(() => props.line.openingReservations ?? [])
const enabled = computed(() => props.ready && props.controls.enabled && !props.controls.pending && openPlan(props.project))
const current = computed(() => {
  const reviewed = draft.value
  if (!enabled.value || !reviewed || reviewed.project.id !== props.project.id || reviewed.project.revision !== props.project.revision ||
      reviewed.line.catalog.id !== props.line.catalog.id || reviewed.line.catalog.revision !== props.line.catalog.revision) return false
  const hold = reviewed.hold
  return holds.value.some(live => live.holdId === hold.holdId && live.revision === hold.revision &&
    live.runId === hold.runId && live.positionId === hold.positionId && live.locationId === hold.locationId &&
    live.binCode === hold.binCode && live.inventoryId === hold.inventoryId && live.remainingQuantity === hold.remainingQuantity)
})

function open(hold: OpeningReservation, event: Event) {
  if (!enabled.value) return
  opener.value = event.currentTarget as HTMLButtonElement
  saved.value = pending.value = false
  draft.value = { project: props.project, line: props.line, hold }
}
async function close() {
  draft.value = undefined
  await nextTick()
  if (opener.value?.isConnected && !opener.value.disabled) opener.value.focus()
  else (panel.value ?? document.getElementById('requirement-' + props.line.catalog.id))?.focus()
}
function released() {
  saved.value = true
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
    <p v-if="saved" role="status">Opening pieces released from this project.</p>
    <p v-if="pending && controls.pending" role="status">This release is pending confirmation. Use Pending confirmations to retry the original command.</p>
    <ul v-if="holds.length" role="list">
      <li v-for="hold in holds" :key="hold.holdId">
        <div>
          <strong>{{ hold.binCode }} · {{ hold.remainingQuantity }} reserved</strong>
          <small v-if="holds.length > 1">Reservation {{ hold.holdId }}</small>
          <small>Listing {{ hold.inventoryId }} · {{ hold.credited ? 'Counted toward coverage' : 'Review required' }}</small>
        </div>
        <button type="button" :disabled="!enabled" @click="open(hold, $event)">Release opening pieces</button>
      </li>
    </ul>
    <ProjectOpeningReservationForm v-if="draft" action="release" :project="draft.project" :line="draft.line" :position="draft.hold"
      :hold="draft.hold" :maximum="draft.hold.remainingQuantity" :controls="controls" :current="current" :reading="!ready"
      @close="close" @saved="released" @pending="awaiting" />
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
