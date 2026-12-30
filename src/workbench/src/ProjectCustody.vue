<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import type { Catalog, Location, TransferControls } from './api'
import { partDescription, type Project, type Requirement } from './buildProjects'
import { capacityPreview, exceedsCapacity } from './binCapacity'
import { useBinRegistry } from './useBinRegistry'
import { useDestinationLock } from './useDestinationLock'
import { useStoragePlacement } from './useStoragePlacement'
import StoragePlacementStatus from './StoragePlacementStatus.vue'

const props = defineProps<{
  hold: Requirement['holds'][number]; source: Location; project: Project; line: Requirement
  reviewedCatalog?: Catalog
  controls: TransferControls; ready: boolean
}>()
const emit = defineEmits<{ close: []; failure: [unknown] }>()
const { hold, project, source, reviewedCatalog } = props
const item = props.line.catalog
const returning = hold.checkedOut === true
const title = returning ? 'Return pieces' : 'Check out pieces'
const dialog = ref<HTMLDialogElement>()
const count = ref<number | ''>(hold.remainingQuantity)
const destinationId = ref(''), sourceLabel = ref(''), destinationLabel = ref('')
const inspected = ref(false), sending = ref(false), rejected = ref(false)
const bins = useBinRegistry(() => [sourceLabel.value, destinationLabel.value])
const destinations = computed(() => bins.destinations.value.filter(bin => bin.id !== source.id))
const destination = computed(() => destinations.value.find(bin => bin.id === destinationId.value))
const row = computed(() => bins.rows.value.get(destinationId.value))
const tooFull = computed(() => exceedsCapacity(row.value, count.value || 0))
const lock = useDestinationLock(() => props.controls.workspaceId, () => props.ready, reason => emit('failure', reason),
  () => destinationId.value, () => reviewedCatalog ?? item, () => hold.purchaseRevision, () => item.revision)
const placement = useStoragePlacement(() => props.controls.workspaceId, () => props.ready,
  () => destinationId.value, () => item.id, () => item.revision, () => count.value || undefined,
  () => [hold.purchaseRevision, row.value], reason => emit('failure', reason))
const stale = computed(() => props.project.id !== project.id || props.project.revision !== project.revision ||
  props.line.catalog.id !== item.id || props.line.catalog.revision !== item.revision ||
  props.line.currentRevision !== (reviewedCatalog ?? item).revision ||
  props.reviewedCatalog?.revision !== reviewedCatalog?.revision || props.reviewedCatalog?.name !== reviewedCatalog?.name ||
  !props.line.holds.some(current => current.holdId === hold.holdId && !current.shortageId &&
    (reviewedCatalog ? returning && !current.credited : current.credited) &&
    current.checkedOut === returning && current.locationId === source.id && current.code === source.code &&
    current.positionId === hold.positionId && current.purchaseId === hold.purchaseId &&
    current.purchaseRevision === hold.purchaseRevision && current.remainingQuantity === hold.remainingQuantity))
const sourceMismatch = computed(() => !!sourceLabel.value && !bins.pending(sourceLabel.value) && !bins.matches(source, sourceLabel.value))
const destinationMismatch = computed(() => !!destinationLabel.value && !!destination.value &&
  !bins.pending(destinationLabel.value) && !bins.matches(destination.value, destinationLabel.value))
const canMove = computed(() => props.ready && props.controls.enabled && !props.controls.pending && !stale.value && !sending.value && !rejected.value &&
  !!count.value && Number.isSafeInteger(count.value) && count.value > 0 && count.value <= hold.remainingQuantity &&
  !!destination.value && bins.confirmed.value && lock.allowed.value && placement.allowed.value && !tooFull.value &&
  !!sourceLabel.value && !bins.pending(sourceLabel.value) && !sourceMismatch.value &&
  !!destinationLabel.value && !bins.pending(destinationLabel.value) && !destinationMismatch.value &&
  (!returning || inspected.value))
watch(destinationId, () => { destinationLabel.value = '' })
watch([destinationId, sourceLabel, destinationLabel, count], () => { inspected.value = false })
onMounted(() => dialog.value?.showModal())

async function submit() {
  if (!canMove.value || !count.value || !hold.purchaseRevision || !destination.value) return
  sending.value = true
  try {
    const receipt = await props.controls.dispatch({ kind: 'project-custody', workspaceId: props.controls.workspaceId, body: {
      commandId: crypto.randomUUID(), projectId: project.id, projectRevision: project.revision,
      purchaseId: hold.purchaseId, expectedRevision: hold.purchaseRevision, holdId: hold.holdId,
      sourcePlacementId: hold.positionId, sourceLocationId: source.id, confirmedSourceLocationCode: sourceLabel.value,
      destinationLocationId: destination.value.id, confirmedDestinationLocationCode: destinationLabel.value,
      quantity: count.value, action: returning ? 'return' : 'checkout', inspected: inspected.value,
      ...(reviewedCatalog ? { reviewedCatalogRevision: reviewedCatalog.revision } : {})
    } })
    if (receipt || props.controls.pending) emit('close')
    else rejected.value = true
  } finally { sending.value = false }
}
</script>

<template>
  <dialog ref="dialog" aria-labelledby="custody-title" @cancel.prevent="!sending && emit('close')" @keydown.esc.stop>
    <header class="panel-head"><h2 id="custody-title">{{ title }}</h2>
      <button type="button" aria-label="Close movement" :disabled="sending" @click="emit('close')">×</button>
    </header>
    <form class="form-body" @submit.prevent="submit">
      <div>
        <strong>{{ item.itemNumber }} · {{ item.name }}</strong>
        <p>{{ partDescription(item) }}</p>
        <p>{{ hold.purchaseReference }} · {{ hold.deliveryReference }}</p>
        <small v-if="line.holds.length > 1">Hold {{ hold.holdId }}</small>
        <p><b>{{ hold.remainingQuantity }} in {{ source.code }}</b> · {{ project.name }}</p>
      </div>
      <section v-if="reviewedCatalog" class="name-review" aria-label="Catalog name review">
        <p>The catalog name changed. Inspect the physical pieces against this receipt before returning them.</p>
        <dl>
          <dt>Recorded on this receipt</dt><dd>{{ item.name }} · Revision {{ item.revision }}</dd>
          <dt>Current catalog</dt><dd>{{ reviewedCatalog.name }} · Revision {{ reviewedCatalog.revision }}</dd>
        </dl>
        <p>The return keeps the receipt's original catalog revision and lot.</p>
      </section>
      <p v-if="returning">Only inspected pieces will be available again. Leave damaged or uncertain pieces checked out.</p>
      <p v-else>Choose a registered bin for this build. These pieces will stay reserved for {{ project.name }}.</p>
      <p v-if="stale || rejected" class="warning" role="alert">{{ controls.feedback }} Close and review the current hold before moving pieces.</p>
      <fieldset :disabled="sending || stale || rejected">
        <label for="custody-destination">Destination bin</label>
        <select id="custody-destination" v-model="destinationId" required>
          <option value="">Select a bin</option>
          <option v-for="bin in destinations" :key="bin.id" :value="bin.id">{{ bin.code }} · {{ bin.name }}{{ lock.suffix(bin.id) }}</option>
        </select>
        <label>Pieces to move<input v-model.number="count" type="number" min="1" :max="hold.remainingQuantity" required /></label>
        <p v-if="lock.error.value" class="warning" role="status">{{ lock.error.value }} <button type="button" @click="lock.refresh()">Retry bin locks</button></p>
        <p v-if="lock.description.value" :class="lock.blocked.value ? 'warning' : 'field-hint'" role="status">{{ lock.description.value }}</p>
        <StoragePlacementStatus :placement="placement" />
        <p v-if="destination && bins.confirmed.value" :class="tooFull ? 'warning' : 'field-hint'" role="status">{{ capacityPreview(row, count || 0) }}</p>
        <p v-if="bins.error.value || (bins.confirmed.value && !destinations.length)" class="warning">No other active bin confirmed. Close and check Locations.</p>
        <label>Confirm source label<input v-model="sourceLabel" required maxlength="48" autocomplete="off" spellcheck="false" /></label>
        <label>Confirm destination label<input v-model="destinationLabel" required maxlength="48" autocomplete="off" spellcheck="false" /></label>
        <p v-if="sourceMismatch || destinationMismatch" class="warning" role="status">Check the {{ sourceMismatch ? 'source' : 'destination' }} label.</p>
        <label v-if="returning" class="inspect"><input type="checkbox" v-model="inspected" required /> I checked the item, color and condition</label>
      </fieldset>
      <footer>
        <button type="button" :disabled="sending" @click="emit('close')">Cancel</button>
        <button type="submit" class="primary" :disabled="!canMove">{{ returning ? 'Confirm return' : 'Confirm checkout' }}</button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
dialog { width: min(31rem, 96vw); overflow-wrap: anywhere }
fieldset { display: grid; gap: .8rem; border: 0; padding: 0; margin: 0; min-width: 0 }
p { margin: .25rem 0 }
.name-review { padding: .65rem; background: var(--soft); border-radius: .45rem }
.name-review dl { display: grid; gap: .25rem; margin: .6rem 0 }
.name-review dt { font-weight: 600 }
.name-review dd { margin: 0 0 .3rem }
.inspect, footer { display: flex; align-items: center; gap: .6rem }
.inspect input { width: auto }
footer { justify-content: flex-end; flex-wrap: wrap }
</style>
