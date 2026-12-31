<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useId } from 'vue'
import type { TransferControls } from './api'
import { sameLabel } from './binLabels'
import { partDescription, type Project, type Requirement } from './buildProjects'
import type { components } from './schema'

type Command = components['schemas']['ProjectOpeningReservationCommand']
type Position = Pick<Command, 'runId' | 'positionId' | 'locationId' | 'inventoryId'> & { binCode: string }
const props = defineProps<{
  project: Project; line: Requirement; position: Position; action: 'hold' | 'release'; maximum: number
  proof?: components['schemas']['ProjectOpeningReservationProof']; hold?: { holdId: string; revision: number }
  controls: TransferControls; current: boolean; reading: boolean
}>()
const emit = defineEmits<{ close: []; saved: []; pending: [] }>()
const { action, project, line, position, proof, hold } = props
const titleId = useId(), dialog = ref<HTMLDialogElement>()
const title = action === 'hold' ? 'Reserve opening pieces' : 'Release opening pieces'
const quantity = ref<number | ''>(''), binCode = ref(''), reason = ref('')
const saving = ref(false), rejected = ref(false), expired = ref(false)
const deadline = proof ? Date.parse(proof.expiresAt) : undefined
let timeout: number | undefined
onMounted(() => {
  dialog.value?.showModal()
  if (deadline !== undefined) {
    if (!Number.isFinite(deadline) || deadline <= Date.now()) expired.value = true
    else timeout = window.setTimeout(() => { expired.value = true }, Math.min(deadline - Date.now(), 2_147_483_647))
  }
})
onBeforeUnmount(() => { if (timeout !== undefined) window.clearTimeout(timeout) })

const label = computed(() => binCode.value.trim())
const explanation = computed(() => reason.value.trim())
// Retiring a snapshot must gate the write without dropping keyboard input.
const fieldsLocked = computed(() => saving.value || rejected.value || expired.value ||
  props.controls.pending || (!props.reading && !props.current))
const disabled = computed(() => fieldsLocked.value || props.reading || !props.current || !props.controls.enabled)
const canSave = computed(() => !disabled.value && props.maximum > 0 &&
  typeof quantity.value === 'number' && Number.isSafeInteger(quantity.value) && quantity.value >= 1 && quantity.value <= props.maximum &&
  sameLabel(label.value, position.binCode) && !!explanation.value && explanation.value.length <= 200 && !/\p{Cc}/u.test(explanation.value))

async function submit() {
  if (!canSave.value || typeof quantity.value !== 'number' || (action === 'hold' ? !proof : !hold)) return
  if (deadline !== undefined && deadline <= Date.now()) { expired.value = true; return }
  const commandId = crypto.randomUUID()
  const body: Command = {
    commandId, holdId: hold?.holdId ?? commandId, expectedRevision: hold?.revision ?? 0,
    action, projectId: project.id, projectRevision: project.revision, catalogId: line.catalog.id,
    catalogRevision: line.catalog.revision, runId: position.runId, positionId: position.positionId,
    locationId: position.locationId, inventoryId: position.inventoryId, quantity: quantity.value,
    confirmedBinCode: label.value, reason: explanation.value, reviewToken: proof?.reviewToken ?? null
  }
  saving.value = true
  try {
    const receipt = await props.controls.dispatch({ workspaceId: props.controls.workspaceId, kind: 'project-opening-reservation', body })
    if (receipt) emit('saved')
    else if (props.controls.pending) emit('pending')
    else rejected.value = true
  } finally { saving.value = false }
}
</script>

<template>
  <dialog ref="dialog" :aria-labelledby="titleId" @cancel.stop.prevent="!saving && emit('close')" @keydown.esc.stop>
    <header class="panel-head"><h2 :id="titleId">{{ title }}</h2></header>
    <form class="form-body" @submit.prevent="submit">
      <div>
        <strong>{{ line.catalog.itemNumber }} · {{ line.catalog.name }}</strong>
        <p>{{ partDescription(line.catalog) }}</p>
        <p>{{ project.name }} · {{ position.binCode }} · Listing {{ position.inventoryId }}</p>
      </div>
      <p v-if="action === 'hold'">Reserve up to {{ maximum }} verified off-sale pieces for this project. They stay in this bin.</p>
      <p v-else>Release up to {{ maximum }} pieces from this project. They stay in this bin.
        <small v-if="hold">Reservation {{ hold.holdId }}</small>
      </p>
      <p v-if="rejected" class="warning" role="alert">{{ controls.feedback || 'This change could not be confirmed.' }} Close this form and review the current stock.</p>
      <p v-else-if="expired" class="warning" role="alert">The off-sale review expired. Close this form and refresh opening stock.</p>
      <p v-else-if="controls.pending && !saving" role="status">Close this form and resolve Pending confirmations before continuing.</p>
      <p v-else-if="reading" role="status">Checking the current project and opening stock…</p>
      <p v-else-if="!current" class="warning" role="alert">The project or opening stock changed. Close this form and review the latest version.</p>
      <fieldset :disabled="fieldsLocked">
        <label>{{ action === 'hold' ? 'Quantity to reserve' : 'Quantity to release' }}
          <input v-model.number="quantity" required type="number" inputmode="numeric" min="1" :max="maximum" step="1" />
        </label>
        <label>Confirm bin code<input v-model="binCode" required maxlength="48" autocomplete="off" spellcheck="false" /></label>
        <p v-if="label && !sameLabel(label, position.binCode)" class="warning" role="status">Use the code shown on the physical bin.</p>
        <label>Reason<input v-model="reason" required maxlength="200" /></label>
      </fieldset>
      <footer>
        <button type="button" :disabled="saving" @click="emit('close')">Cancel</button>
        <button type="submit" class="primary" :disabled="!canSave">{{ action === 'hold' ? 'Confirm reservation' : 'Confirm release' }}</button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
dialog { width: min(30rem, calc(100vw - 24px)); overflow-wrap: anywhere }
p { margin: .2rem 0 }
fieldset { border: 0; display: grid; gap: .65rem; min-width: 0; margin: 0; padding: 0 }
footer { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: .5rem }
</style>
