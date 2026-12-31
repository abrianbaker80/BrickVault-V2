<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ApiFailure, ContractFailure, explain, type Catalog, type Location, type ProjectUseCommand, type TransferControls } from './api'
import { partDescription, type Project } from './buildProjects'
import { materialHoldsMatch, readProjectMaterialCosts } from './projectCosts'
import { time } from './presentation'
import { money } from './receiving'
import { useBinRegistry } from './useBinRegistry'
import ProjectUseCosts from './ProjectUseCosts.vue'
import ProjectOutputFields from './ProjectOutputFields.vue'

const props = defineProps<{ project: Project; catalog: Catalog[]; locations: Location[]; controls: TransferControls; reviewable: boolean; enabled: boolean; openingUse: boolean; openingFinished: boolean }>()
const emit = defineEmits<{ failure: [unknown] }>()
const dialog = ref<HTMLDialogElement>(), reviewButton = ref<HTMLButtonElement>(), title = ref<HTMLElement>()
const labels = ref<Record<string, string>>({}), counts = ref<Record<string, number | ''>>({})
const confirmed = ref(false), sending = ref(false), loading = ref(false), rejected = ref(false), error = ref('')
const bins = useBinRegistry(() => Object.values(labels.value))
const purpose = computed(() => {
  const { archived, useCommandId, workflow } = props.project
  if (!archived && !useCommandId && workflow?.status === 'in-progress' && workflow.permanentUse !== 'undecided')
    return workflow.permanentUse
})
const hasOpening = computed(() => props.project.lines.some(line => line.openingReservations?.length))
const archivedOpeningBin = computed(() => bins.confirmed.value && props.project.lines.some(line =>
  line.openingReservations?.some(hold => hold.projectLocationId && bins.rows.value.get(hold.projectLocationId)?.archived)))
const overPositionLimit = computed(() => props.project.lines.reduce((count, line) =>
  count + line.holds.filter(hold => hold.checkedOut).length +
  (line.openingReservations ?? []).filter(hold => hold.checkedOut).length, 0) > 2000)
const candidate = computed(() => {
  const project = props.project
  const use = purpose.value
  if (!use || overPositionLimit.value || !project.lines.length || (hasOpening.value && (!props.openingUse || (use === 'resale' && !props.openingFinished)))) return
  const locations = new Map(props.locations.map(location => [location.id, location]))
  const inputs = []
  for (const line of project.lines) {
    const opening = line.openingReservations ?? []
    if (line.catalog.revision !== line.currentRevision || line.linkedOpeningQuantity ||
        [...line.holds, ...opening].reduce((total, hold) => total + hold.remainingQuantity, 0) !== line.quantity) return
    for (const hold of line.holds) {
      const location = locations.get(hold.locationId)
      if (!hold.checkedOut || !hold.credited || !hold.purchaseRevision || location?.code !== hold.code) return
      inputs.push({ hold, location, item: line.catalog, revision: hold.purchaseRevision,
        source: hold.purchaseReference + ' · ' + hold.deliveryReference })
    }
    for (const hold of opening) {
      const location = hold.projectLocationId && locations.get(hold.projectLocationId)
      if (!location || location.code !== hold.projectBinCode || !hold.credited ||
          hold.checkedOut !== hold.remainingQuantity || bins.rows.value.get(location.id)?.archived !== false) return
      inputs.push({ hold, location, item: line.catalog, revision: hold.revision, source: 'Opening listing ' + hold.inventoryId })
    }
  }
  if (!inputs.length) return
  inputs.sort((left, right) => left.hold.holdId < right.hold.holdId ? -1 : 1)
  const key = JSON.stringify([props.controls.workspaceId, project.id, project.revision, use, inputs])
  return { project, inputs, key, use }
})
const draft = shallowRef<NonNullable<typeof candidate.value>>()
const output = shallowRef<ProjectUseCommand['output']>()
const finishing = computed(() => draft.value?.use === 'resale')
const preview = shallowRef<Awaited<ReturnType<typeof readProjectMaterialCosts>>>()
const previewRows = computed(() => preview.value?.receipts.map(row => ({ ...row, key: row.deliveryId,
  purchaseReference: row.holds[0].purchaseReference, deliveryReference: row.holds[0].deliveryReference })) ?? [])
const openingCosts = computed(() => {
  const costs = new Map(preview.value?.openingMaterials?.map(row => [row.holdId, row]))
  return (draft.value?.inputs ?? []).flatMap(({ hold, item, location }) => {
    const cost = costs.get(hold.holdId)
    return cost && 'inventoryId' in hold ? [{ ...cost, item, bin: location.code, inventoryId: hold.inventoryId }] : []
  })
})
const natural = new Intl.Collator(undefined, { numeric: true })
const groups = computed(() => {
  const byBin = new Map<string, { location: Location; inputs: NonNullable<typeof draft.value>['inputs'] }>()
  for (const input of draft.value?.inputs ?? []) {
    const { location } = input
    const group = byBin.get(location.id) ?? { location, inputs: [] }
    group.inputs.push(input)
    byBin.set(location.id, group)
  }
  return [...byBin.values()].sort((left, right) => natural.compare(left.location.code, right.location.code))
})
const total = computed(() => draft.value?.inputs.reduce((sum, row) => sum + row.hold.remainingQuantity, 0) ?? 0)
const stale = computed(() => draft.value?.key !== candidate.value?.key)
// Refreshing the registry temporarily suspends confirmation. Keep the draft and
// destination mounted until a changed identity, revision or archive is confirmed.
const canReview = computed(() => props.reviewable && (!hasOpening.value || bins.confirmed.value))
const physicalConfirmed = computed(() => !!draft.value && bins.confirmed.value && groups.value.every(({ location, inputs }) => {
  const label = labels.value[location.id] ?? ''
  return bins.rows.value.get(location.id)?.location.revision === location.revision &&
    !bins.pending(label) && bins.matches(location, label) && inputs.every(({ hold }) => counts.value[hold.holdId] === hold.remainingQuantity)
}))
const canConfirm = computed(() => physicalConfirmed.value && (!finishing.value || !!output.value))
const canPost = computed(() => props.enabled && !props.controls.pending && !stale.value && !loading.value && !sending.value &&
  !rejected.value && !!preview.value && canConfirm.value && confirmed.value)
watch([labels, counts], () => { confirmed.value = false }, { deep: true, flush: 'sync' })

let request = 0
onBeforeUnmount(() => ++request)
async function close(restoreFocus = true) {
  ++request
  draft.value = preview.value = undefined
  output.value = undefined
  loading.value = false
  await nextTick()
  if (restoreFocus) reviewButton.value?.focus()
}

async function open() {
  if (!canReview.value || !candidate.value || draft.value) return
  const selected = candidate.value, reading = ++request
  const workspace = props.controls.workspaceId
  labels.value = {}; counts.value = {}; confirmed.value = false; output.value = undefined
  rejected.value = false; error.value = ''; loading.value = true
  draft.value = selected
  await nextTick()
  if (reading !== request) return
  dialog.value?.showModal()
  title.value?.focus()
  try {
    const result = await readProjectMaterialCosts(workspace, selected.project.id, selected.project.revision)
    if (reading !== request || stale.value) return
    if (result.resale) throw new ContractFailure()
    if (!materialHoldsMatch(selected.project, result, true)) rejected.value = true
    else preview.value = result
  } catch (reason) {
    if (reading === request) {
      if (reason instanceof ApiFailure && reason.status === 409) rejected.value = true
      else { error.value = explain(reason); emit('failure', reason) }
    }
  } finally { if (reading === request) loading.value = false }
}

async function submit() {
  if (!canPost.value || !draft.value) return
  const { inputs, project, use } = draft.value
  const receiptInputs: ProjectUseCommand['inputs'] = []
  const openingInputs: NonNullable<ProjectUseCommand['openingInputs']> = []
  for (const { hold, location, revision } of inputs) {
    const row = { holdId: hold.holdId, positionId: hold.positionId, locationId: location.id,
      expectedRevision: revision, confirmedLocationCode: labels.value[location.id], quantity: hold.remainingQuantity }
    if ('purchaseId' in hold) receiptInputs.push({ ...row, purchaseId: hold.purchaseId })
    else openingInputs.push({ ...row, runId: hold.runId, locationRevision: location.revision })
  }
  const body: ProjectUseCommand = { commandId: crypto.randomUUID(), projectId: project.id, projectRevision: project.revision,
    ...(use === 'resale' && output.value ? { output: output.value } : {}),
    confirmed: true, inputs: receiptInputs, ...(openingInputs.length ? { openingInputs } : {}) }
  sending.value = true
  try {
    const saved = await props.controls.dispatch({ kind: 'project-use', workspaceId: props.controls.workspaceId, body })
    if (saved || props.controls.pending) await close(false)
    else rejected.value = true
  } finally { sending.value = false }
}
</script>

<template>
  <button v-if="candidate" ref="reviewButton" type="button" :disabled="!canReview || !!draft" @click="open">
    {{ purpose === 'resale' ? 'Review finished item' : 'Review personal use' }}
  </button>
  <small v-else-if="purpose === 'resale' && hasOpening && (!openingUse || !openingFinished) && !draft">Recording a finished resale item with opening stock is unavailable.</small>
  <small v-else-if="purpose === 'personal' && hasOpening && !openingUse && !draft">This server does not support recording personal use of opening stock.</small>
  <small v-else-if="purpose && archivedOpeningBin && !draft">Opening pieces are in an archived project bin. Inspect and return them before checking them out to an active bin.</small>
  <small v-else-if="purpose && !draft && overPositionLimit">{{ purpose === 'resale' ? 'Recording a finished item' : 'Recording personal use' }} supports up to 2,000 checked-out positions per build.</small>
  <small v-else-if="purpose && !draft">Check out every required piece before {{ purpose === 'resale' ? 'recording the finished item' : 'recording personal use' }}.</small>
  <dialog v-if="draft" ref="dialog" aria-labelledby="project-use-title" @cancel.prevent="!sending && close()" @keydown.esc.stop>
    <header class="panel-head">
      <h2 id="project-use-title" ref="title" tabindex="-1">{{ finishing ? 'Record finished item' : 'Record personal use' }}</h2>
      <button type="button" class="close" :disabled="sending" :aria-label="finishing ? 'Close finished item review' : 'Close personal use'" @click="close()">×</button>
    </header>
    <form class="use-form" @submit.prevent="submit">
      <p><strong>{{ draft.project.name }}</strong> · {{ total }} checked-out {{ total === 1 ? 'piece' : 'pieces' }}</p>
      <p>Confirm each bin label and count the pieces from each source. Posting completes this build and permanently records these pieces as used.</p>
      <p v-if="finishing">One finished item will be recorded as an unlisted unit in the bin you confirm.</p>
      <p v-if="finishing && hasOpening">The finished item keeps the declared opening cost. Its sale amount stays unallocated because opening materials have no source purchase.</p>
      <p v-if="stale || rejected" role="alert" class="warning">{{ controls.feedback }} Close this review and refresh the project before confirming again.</p>
      <p v-else-if="loading" role="status">Reading current material costs…</p>
      <p v-else-if="error" role="alert" class="warning">{{ error }}</p>
      <p v-if="preview && !stale && !rejected && !enabled && !sending" role="status">
        Confirmation is paused until the current project and checked-out pieces are verified.
      </p>
      <p v-if="bins.error.value" role="alert" class="warning">{{ bins.error.value }}</p>
      <template v-if="preview && !stale && !rejected">
        <section :aria-label="finishing ? 'Finished item cost preview' : 'Personal use cost preview'">
          <h3>Material costs</h3>
          <p class="hint">Checked {{ time(preview.asOf) }}</p>
          <ProjectUseCosts v-if="previewRows.length" :rows="previewRows" :receipt-only="!!openingCosts.length" />
          <section v-if="openingCosts.length" aria-label="Opening material costs">
            <h4>Opening materials</h4>
            <div v-for="row in openingCosts" :key="row.holdId">
              <strong>{{ row.item.itemNumber }} · {{ row.bin }} · {{ row.quantity }} from opening listing {{ row.inventoryId }}</strong>
              <p>Owner-declared opening basis · {{ money(row.itemCostMinor, row.currency) }}</p>
            </div>
          </section>
        </section>
        <fieldset v-for="{ location, inputs } in groups" :key="location.id" :disabled="sending || controls.pending">
          <legend>{{ location.code }} · {{ location.name }}</legend>
          <label>Confirm bin label for {{ location.code }}
            <input v-model="labels[location.id]" required maxlength="48" autocomplete="off" spellcheck="false" />
          </label>
          <p v-if="labels[location.id] && !bins.pending(labels[location.id]) && !bins.matches(location, labels[location.id])"
            class="warning" role="status">Check the label on this bin.</p>
          <div v-for="{ hold, item, source } in inputs" :key="hold.holdId" class="material">
            <strong>{{ item.itemNumber }} · {{ item.name }}</strong>
            <small>{{ partDescription(item) }}</small>
            <span>{{ source }} · {{ hold.remainingQuantity }} expected</span>
            <small v-if="'inventoryId' in hold">Original bin {{ hold.binCode }} · Reservation {{ hold.holdId }}</small>
            <label>Count used
              <input v-model.number="counts[hold.holdId]" type="number" inputmode="numeric" min="1" :max="hold.remainingQuantity" required
                :aria-label="'Count used from ' + location.code + ' · ' + source + ' · ' + hold.holdId" />
            </label>
          </div>
        </fieldset>
        <p v-if="!physicalConfirmed" class="hint">Confirm every bin label and enter each expected quantity to continue.</p>
        <ProjectOutputFields v-if="finishing" :catalog="catalog" :disabled="sending || controls.pending"
          @output="output = $event" @change="confirmed = false" />
        <label class="confirm"><input v-model="confirmed" type="checkbox" :disabled="!canConfirm || sending || !enabled" required />
          {{ finishing ? 'I confirm one finished item is in this bin and all listed materials were permanently used' :
            'I confirm these pieces were used and this cannot be undone' }}
        </label>
      </template>
      <footer class="actions">
        <button type="button" :disabled="sending" @click="close()">Cancel</button>
        <button type="submit" class="primary" :disabled="!canPost">{{ finishing ? 'Confirm finished item' : 'Confirm personal use' }}</button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
dialog { width: min(100% - 1rem, 44rem); max-height: 90dvh; overflow: auto; overflow-wrap: anywhere }
.use-form, fieldset, .material, section { display: grid; gap: .65rem; min-width: 0 }
.use-form { padding: 1rem }
.material { padding: .6rem 0; border-top: 1px solid var(--line) }
input:not([type=checkbox]) { display: block; max-width: 100%; width: min(100%, 18rem) }
p, h3 { margin: 0 }
.hint, small { color: var(--muted) }
.warning { color: #854213 }
.confirm { display: flex; align-items: flex-start; gap: .55rem }
.confirm input { flex: none; width: 1rem; height: 1rem; min-height: 0; margin-top: .2rem }
</style>
