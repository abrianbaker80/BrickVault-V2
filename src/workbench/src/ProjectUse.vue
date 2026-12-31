<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ApiFailure, ContractFailure, explain, type Catalog, type Location, type ProjectUseCommand, type TransferControls } from './api'
import { partDescription, type Project } from './buildProjects'
import { materialHoldsMatch, readProjectMaterialCosts } from './projectCosts'
import { time } from './presentation'
import { useBinRegistry } from './useBinRegistry'
import ProjectUseCosts from './ProjectUseCosts.vue'
import ProjectOutputFields from './ProjectOutputFields.vue'

const props = defineProps<{ project: Project; catalog: Catalog[]; locations: Location[]; controls: TransferControls; reviewable: boolean; enabled: boolean }>()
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
const overPositionLimit = computed(() => props.project.lines.reduce((count, line) =>
  count + line.holds.filter(hold => hold.checkedOut).length, 0) > 2000)
const candidate = computed(() => {
  const project = props.project
  const use = purpose.value
  if (!use || overPositionLimit.value || !project.lines.length) return
  const locations = new Map(props.locations.map(location => [location.id, location]))
  const inputs = []
  for (const line of project.lines) {
    if (line.catalog.revision !== line.currentRevision ||
        line.holds.reduce((total, hold) => total + hold.remainingQuantity, 0) !== line.quantity) return
    for (const hold of line.holds) {
      const location = locations.get(hold.locationId)
      if (!hold.checkedOut || !hold.credited || !hold.purchaseRevision || location?.code !== hold.code) return
      inputs.push({ hold, location, item: line.catalog, revision: hold.purchaseRevision })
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
  if (!props.reviewable || !candidate.value || draft.value) return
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
  const body: ProjectUseCommand = { commandId: crypto.randomUUID(), projectId: project.id, projectRevision: project.revision,
    ...(use === 'resale' && output.value ? { output: output.value } : {}),
    confirmed: true, inputs: inputs.map(({ hold, revision }) => ({ holdId: hold.holdId, positionId: hold.positionId,
      locationId: hold.locationId, confirmedLocationCode: labels.value[hold.locationId], purchaseId: hold.purchaseId,
      expectedRevision: revision, quantity: hold.remainingQuantity })) }
  sending.value = true
  try {
    const saved = await props.controls.dispatch({ kind: 'project-use', workspaceId: props.controls.workspaceId, body })
    if (saved || props.controls.pending) await close(false)
    else rejected.value = true
  } finally { sending.value = false }
}
</script>

<template>
  <button v-if="candidate" ref="reviewButton" type="button" :disabled="!reviewable || !!draft" @click="open">
    {{ purpose === 'resale' ? 'Review finished item' : 'Review personal use' }}
  </button>
  <small v-else-if="purpose && !draft && overPositionLimit">{{ purpose === 'resale' ? 'Recording a finished item' : 'Recording personal use' }} supports up to 2,000 checked-out positions per build.</small>
  <small v-else-if="purpose && !draft">Check out every required piece before {{ purpose === 'resale' ? 'recording the finished item' : 'recording personal use' }}.</small>
  <dialog v-if="draft" ref="dialog" aria-labelledby="project-use-title" @cancel.prevent="!sending && close()" @keydown.esc.stop>
    <header class="panel-head">
      <h2 id="project-use-title" ref="title" tabindex="-1">{{ finishing ? 'Record finished item' : 'Record personal use' }}</h2>
      <button type="button" class="close" :disabled="sending" :aria-label="finishing ? 'Close finished item review' : 'Close personal use'" @click="close()">×</button>
    </header>
    <form class="use-form" @submit.prevent="submit">
      <p><strong>{{ draft.project.name }}</strong> · {{ total }} checked-out {{ total === 1 ? 'piece' : 'pieces' }}</p>
      <p>Confirm each bin label and the quantity from each receipt. Posting completes this build and permanently records these pieces as used.</p>
      <p v-if="finishing">One finished item will be recorded as an unlisted unit in the bin you confirm.</p>
      <p v-if="stale || rejected" role="alert" class="warning">{{ controls.feedback }} Close this review and refresh the project before confirming again.</p>
      <p v-else-if="loading" role="status">Reading current receipt costs…</p>
      <p v-else-if="error" role="alert" class="warning">{{ error }}</p>
      <p v-if="preview && !stale && !rejected && !enabled && !sending" role="status">
        Confirmation is paused until the current project and checked-out pieces are verified.
      </p>
      <p v-if="bins.error.value" role="alert" class="warning">{{ bins.error.value }}</p>
      <template v-if="preview && !stale && !rejected">
        <section :aria-label="finishing ? 'Finished item cost preview' : 'Personal use cost preview'">
          <h3>Material costs</h3>
          <p class="hint">Estimated from the exact checked-out receipts · {{ time(preview.asOf) }}</p>
          <ProjectUseCosts :rows="previewRows" />
        </section>
        <fieldset v-for="{ location, inputs } in groups" :key="location.id" :disabled="sending || controls.pending">
          <legend>{{ location.code }} · {{ location.name }}</legend>
          <label>Confirm bin label for {{ location.code }}
            <input v-model="labels[location.id]" required maxlength="48" autocomplete="off" spellcheck="false" />
          </label>
          <p v-if="labels[location.id] && !bins.pending(labels[location.id]) && !bins.matches(location, labels[location.id])"
            class="warning" role="status">Check the label on this bin.</p>
          <div v-for="{ hold, item } in inputs" :key="hold.holdId" class="material">
            <strong>{{ item.itemNumber }} · {{ item.name }}</strong>
            <small>{{ partDescription(item) }}</small>
            <span>{{ hold.purchaseReference }} · {{ hold.deliveryReference }} · {{ hold.remainingQuantity }} expected</span>
            <label>Count used
              <input v-model.number="counts[hold.holdId]" type="number" inputmode="numeric" min="1" :max="hold.remainingQuantity" required
                :aria-label="'Count used from ' + location.code + ' · ' + hold.purchaseReference + ' · ' + hold.deliveryReference + ' · ' + hold.holdId" />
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
