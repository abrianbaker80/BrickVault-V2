<script setup lang="ts">
import { computed, onMounted, ref, shallowRef, useId, watch } from 'vue'
import type { Catalog, Location, TransferControls } from './api'
import { capacityPreview, exceedsCapacity } from './binCapacity'
import { partDescription, type OpeningReservation, type Project, type Requirement } from './buildProjects'
import { useBinRegistry } from './useBinRegistry'
import { useDestinationLock } from './useDestinationLock'
import { useStoragePlacement } from './useStoragePlacement'
import StoragePlacementStatus from './StoragePlacementStatus.vue'

const props = defineProps<{
  reviewedCatalog?: Catalog; action: 'checkout' | 'return'; hold: OpeningReservation; project: Project; line: Requirement
  controls: TransferControls; current: boolean; reading: boolean
}>()
const emit = defineEmits<{ close: []; saved: []; pending: []; failure: [unknown] }>()
const { hold, project, line, action, reviewedCatalog } = props
const returning = action === 'return'
const checkedOut = hold.checkedOut ?? 0
const maximum = returning ? checkedOut : hold.remainingQuantity - checkedOut
const quantity = ref<number | ''>(maximum)
const originLabel = ref(''), projectLabel = ref(''), reason = ref(''), inspected = ref(false)
const bins = useBinRegistry(() => [originLabel.value.trim(), projectLabel.value.trim()])
const origin = bins.rows.value.get(hold.locationId)?.location
const projectBin = shallowRef<Location | undefined>(hold.projectLocationId ? bins.rows.value.get(hold.projectLocationId)?.location : undefined)
const destinations = computed(() => bins.destinations.value.filter(bin => bin.id !== hold.locationId))
const destination = computed(() => returning ? origin : projectBin.value)
const destinationRow = computed(() => bins.rows.value.get(destination.value?.id ?? ''))
const titleId = useId(), dialog = ref<HTMLDialogElement>()
const sending = ref(false), rejected = ref(false)
const live = (bin?: Location, source = false) => !!bin && (source || bins.isActive(bin.id)) && bins.rows.value.get(bin.id)?.location.revision === bin.revision
const stale = computed(() => !props.current || (bins.confirmed.value && (!live(origin) || (projectBin.value && !live(projectBin.value, returning)))))
const ready = () => props.current && !props.reading && bins.confirmed.value
const failure = (e: unknown) => emit('failure', e)
const lock = useDestinationLock(() => props.controls.workspaceId, ready, failure, () => destination.value?.id ?? '',
  () => reviewedCatalog ?? line.catalog, () => hold.revision, () => line.catalog.revision)
const fit = useStoragePlacement(() => props.controls.workspaceId, ready, () => destination.value?.id ?? '', () => line.catalog.id,
  () => line.catalog.revision, () => quantity.value || undefined, () => destinationRow.value, failure, reviewedCatalog?.revision)
const canSave = computed(() => ready() && !stale.value && props.controls.enabled && !props.controls.pending && !sending.value && !rejected.value &&
  !!origin && !!projectBin.value && projectBin.value.id !== origin.id && (!hold.projectLocationId || projectBin.value.id === hold.projectLocationId) &&
  bins.matches(origin, originLabel.value.trim()) && bins.matches(projectBin.value, projectLabel.value.trim()) &&
  typeof quantity.value === 'number' && Number.isSafeInteger(quantity.value) && quantity.value > 0 && quantity.value <= maximum &&
  lock.allowed.value && fit.allowed.value && !exceedsCapacity(destinationRow.value, quantity.value) &&
  !!reason.value.trim() && !/\p{Cc}/u.test(reason.value.trim()) && (!returning || inspected.value))
function choose(event: Event) {
  projectBin.value = destinations.value.find(bin => bin.id === (event.target as HTMLSelectElement).value)
  projectLabel.value = ''
}
watch([quantity, originLabel, projectLabel, projectBin], () => { inspected.value = false })
onMounted(() => dialog.value?.showModal())
async function submit() {
  if (!canSave.value || !origin || !projectBin.value || typeof quantity.value !== 'number') return
  sending.value = true
  try {
    const saved = await props.controls.dispatch({
      workspaceId: props.controls.workspaceId, kind: 'project-opening-reservation', body: {
        commandId: crypto.randomUUID(), action, holdId: hold.holdId, expectedRevision: hold.revision,
        projectId: project.id, projectRevision: project.revision, catalogId: line.catalog.id, catalogRevision: line.catalog.revision,
        ...(reviewedCatalog ? { reviewedCatalogRevision: reviewedCatalog.revision } : {}),
        runId: hold.runId, positionId: hold.positionId, inventoryId: hold.inventoryId, quantity: quantity.value,
        locationId: origin.id, locationRevision: origin.revision, confirmedBinCode: originLabel.value.trim(),
        projectLocationId: projectBin.value.id, projectLocationRevision: projectBin.value.revision,
        confirmedProjectBinCode: projectLabel.value.trim(), inspected: inspected.value, reason: reason.value.trim(), reviewToken: null
      }
    })
    if (saved) emit('saved')
    else if (props.controls.pending) emit('pending')
    else rejected.value = true
  } finally { sending.value = false }
}
</script>

<template>
  <dialog ref="dialog" :aria-labelledby="titleId" @cancel.stop.prevent="!sending && emit('close')" @keydown.esc.stop>
    <header class="panel-head"><h2 :id="titleId">{{ returning ? 'Return opening pieces' : 'Check out opening pieces' }}</h2></header>
    <form class="form-body" @submit.prevent="submit">
      <strong>{{ line.catalog.itemNumber }} · {{ line.catalog.name }}</strong>
      <p>{{ partDescription(line.catalog) }} · Listing {{ hold.inventoryId }}</p>
      <p v-if="returning">Inspect up to {{ maximum }} pieces from {{ hold.projectBinCode }}. Returning them to {{ hold.binCode }} releases them from {{ project.name }}.</p>
      <p v-else>Move up to {{ maximum }} pieces from {{ hold.binCode }} to the bin for {{ project.name }}. They stay reserved.</p>
      <p v-if="rejected" class="warning" role="alert">{{ controls.feedback || 'Unable to confirm the movement.' }} Close and review the reservation.</p>
      <p v-else-if="reading" role="status">Refreshing the project and bins…</p>
      <p v-else-if="stale" class="warning" role="alert">The reservation or bin changed. Close and review the current stock.</p>
      <p v-if="bins.error.value" class="warning" role="alert">{{ bins.error.value }}</p>
      <fieldset :disabled="sending || rejected || controls.pending || (!reading && stale)">
        <label>Quantity to {{ returning ? 'return' : 'check out' }}<input v-model.number="quantity" required type="number" min="1" :max="maximum" step="1" /></label>
        <label v-if="!hold.projectLocationId">Project bin<select :value="projectBin?.id ?? ''" required @change="choose">
          <option value="">Choose an active bin</option>
          <option v-for="bin in destinations" :key="bin.id" :value="bin.id">{{ bin.code }} · {{ bin.name }}</option>
        </select></label>
        <p v-else>Project bin · {{ hold.projectBinCode }}</p>
        <p v-if="!hold.projectLocationId && bins.confirmed.value && !destinations.length" role="status">Register another active bin in Locations before checking out these pieces.</p>
        <label>Confirm original bin label<input v-model="originLabel" required maxlength="48" autocomplete="off" spellcheck="false" /></label>
        <label>Confirm project bin label<input v-model="projectLabel" required maxlength="48" autocomplete="off" spellcheck="false" /></label>
        <p v-if="(originLabel && !bins.pending(originLabel.trim()) && !bins.matches(origin, originLabel.trim())) ||
          (projectBin && projectLabel && !bins.pending(projectLabel.trim()) && !bins.matches(projectBin, projectLabel.trim()))" class="warning" role="status">Check the labels on both physical bins.</p>
        <p v-if="destination && bins.confirmed.value">{{ capacityPreview(destinationRow, quantity || 0) }}</p>
        <p v-if="lock.description.value || lock.error.value" role="status">{{ lock.description.value || lock.error.value }}</p>
        <StoragePlacementStatus :placement="fit" />
        <section v-if="reviewedCatalog" aria-label="Catalog name review">
          <p>Recorded name · {{ line.catalog.name }} (revision {{ line.catalog.revision }})</p>
          <p>Current name · {{ reviewedCatalog.name }} (revision {{ reviewedCatalog.revision }})</p>
          <p>Check the physical pieces against the original requirement. The return keeps the original lot and revision.</p>
        </section>
        <label v-if="returning" class="inspection"><input v-model="inspected" type="checkbox" required />I checked the item, color and condition</label>
        <label>Reason<input v-model="reason" required maxlength="200" /></label>
      </fieldset>
      <footer><button type="button" :disabled="sending" @click="emit('close')">Cancel</button>
        <button type="submit" class="primary" :disabled="!canSave">{{ returning ? 'Confirm return' : 'Confirm checkout' }}</button></footer>
    </form>
  </dialog>
</template>

<style scoped>
dialog { width: min(31rem, calc(100vw - 24px)); overflow-wrap: anywhere }
fieldset { border: 0; display: grid; gap: .65rem; min-width: 0; padding: 0 }
select { max-width: 100% } p { margin: .2rem 0 }
.inspection, footer { display: flex; align-items: center; gap: .5rem }
.inspection input { width: auto } footer { flex-wrap: wrap; justify-content: flex-end }
</style>
