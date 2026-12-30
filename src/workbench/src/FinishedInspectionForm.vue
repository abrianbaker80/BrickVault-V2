<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import type { FinishedInspectionCommand, StockPage, TransferControls } from './api'
import { partDescription } from './buildProjects'
import { contentKey, contentLabel } from './setContents'
import { useBinRegistry } from './useBinRegistry'

type FinishedPosition = NonNullable<StockPage['finished']>['rows'][number]
type Assessment = FinishedInspectionCommand['assessment']
type SingleAssessment = Exclude<Assessment, 'missing' | 'extra'>
const props = defineProps<{
  position: FinishedPosition; revision: number; inspectionVersion: number; reviewRequired: boolean
  controls: TransferControls; connected: boolean; current: boolean; checking: boolean
}>()
const emit = defineEmits<{
  close: []; saved: [result: { version: number; correlationId: string }]; pending: []
}>()
const { position, revision, inspectionVersion } = props
const dialog = ref<HTMLDialogElement>()
const countedQuantity = ref<number | ''>(''), assessment = ref<SingleAssessment | ''>('')
const includesBox = ref<boolean | ''>(''), includesInstructions = ref<boolean | ''>('')
const binLabel = ref(''), reason = ref(''), closeReview = ref(false)
const saving = ref(false), rejected = ref(false)
const isSet = position.catalog.itemType === 'set'
const confirmedLabel = computed(() => binLabel.value.trim())
const trimmedReason = computed(() => reason.value.trim())
const bins = useBinRegistry(() => [confirmedLabel.value])
const source = computed(() => bins.rows.value.get(position.locationId)?.location)
const labelPending = computed(() => bins.pending(confirmedLabel.value))
const labelMatches = computed(() => bins.matches(source.value, confirmedLabel.value))
const quantityValid = computed(() => typeof countedQuantity.value === 'number' &&
  Number.isInteger(countedQuantity.value) && countedQuantity.value >= 0 && countedQuantity.value <= 1_000_000)
const observation = computed<Assessment | ''>(() => {
  if (!quantityValid.value || typeof countedQuantity.value !== 'number') return ''
  if (countedQuantity.value === 0) return 'missing'
  return countedQuantity.value > 1 ? 'extra' : assessment.value
})
const needsContents = computed(() => isSet && observation.value === 'match')
const observedContents = computed(() => {
  if (!needsContents.value || includesBox.value === '' || includesInstructions.value === '') return
  return { includesBox: includesBox.value, includesInstructions: includesInstructions.value }
})
const contentsMatch = computed(() => !needsContents.value || (!!observedContents.value &&
  contentKey(observedContents.value) === contentKey(position.setContents)))
const clean = computed(() => observation.value === 'match' && contentsMatch.value)
const canCloseReview = computed(() => props.reviewRequired && clean.value)
const fieldsDisabled = computed(() => saving.value || rejected.value || !props.current ||
  !props.controls.enabled || props.controls.pending)
const canSave = computed(() => !fieldsDisabled.value && !!observation.value && (!needsContents.value || !!observedContents.value) &&
  labelMatches.value && !labelPending.value && !!trimmedReason.value && trimmedReason.value.length <= 240 &&
  !/\p{Cc}/u.test(trimmedReason.value))

watch(countedQuantity, () => { assessment.value = '' }, { flush: 'sync' })
watch(needsContents, required => {
  if (!required) { includesBox.value = ''; includesInstructions.value = '' }
}, { flush: 'sync' })
watch([countedQuantity, assessment, includesBox, includesInstructions, binLabel, reason],
  () => { closeReview.value = false }, { flush: 'sync' })
onMounted(() => dialog.value?.showModal())

async function submit() {
  const quantity = countedQuantity.value, result = observation.value
  if (!canSave.value || typeof quantity !== 'number' || !result) return
  const body: FinishedInspectionCommand = {
    commandId: crypto.randomUUID(), positionId: position.positionId, expectedRevision: revision,
    expectedInspectionVersion: inspectionVersion, locationId: position.locationId, confirmedLocationCode: confirmedLabel.value,
    countedQuantity: quantity, assessment: result, reason: trimmedReason.value,
    closeReview: canCloseReview.value && closeReview.value,
    ...(observedContents.value ? { observedContents: observedContents.value } : {})
  }
  saving.value = true
  try {
    const receipt = await props.controls.dispatch({ kind: 'finished-inspection', workspaceId: props.controls.workspaceId, body })
    if (receipt?.kind === 'finished-inspection') {
      emit('saved', { version: receipt.revision, correlationId: receipt.correlationId })
    } else if (props.controls.pending) {
      emit('pending')
    } else {
      rejected.value = true
    }
  } finally { saving.value = false }
}
</script>

<template>
  <dialog ref="dialog" aria-labelledby="finished-inspection-title" @cancel.stop.prevent="!saving && emit('close')" @keydown.esc.stop>
    <header class="panel-head">
      <h2 id="finished-inspection-title">Count and inspect finished item</h2>
      <button type="button" aria-label="Close inspection" :disabled="saving" @click="emit('close')">×</button>
    </header>
    <form class="form-body" @submit.prevent="submit">
      <div class="identity">
        <strong>{{ position.catalog.name }} · {{ position.catalog.itemNumber }}</strong>
        <p>{{ partDescription(position.catalog) }}</p>
        <p><b>Recorded stock</b> · 1 unlisted unit in {{ position.binCode }}</p>
        <p v-if="isSet"><b>Recorded contents</b> · {{ contentLabel(position.setContents) }}</p>
        <small>Position revision {{ revision }} · Inspection version {{ inspectionVersion }}</small>
      </div>
      <p>Count what is physically in the bin for this recorded item. The inspection records your observation without changing stock.</p>
      <p v-if="reviewRequired" class="warning">This item is under review. Keep it in the current bin until a clean recheck closes the review.</p>
      <p v-if="rejected" class="warning" role="alert">
        {{ controls.feedback || 'The inspection could not be confirmed.' }} Close this form and review the current records before trying again.
      </p>
      <p v-else-if="!connected" role="status">Connect to verify the position and its bin label.</p>
      <p v-else-if="!current && checking" role="status">Checking the position, inspection history, and registered bin…</p>
      <p v-else-if="!current" class="warning" role="alert">The position or inspection changed. Close this form and verify the current records.</p>
      <fieldset :disabled="fieldsDisabled">
        <label>Confirm bin label
          <input v-model="binLabel" required maxlength="48" autocomplete="off" spellcheck="false" />
        </label>
        <p v-if="bins.error.value" class="warning" role="status">
          {{ bins.error.value }} <button type="button" @click="bins.attempt.value++">Retry bin label check</button>
        </p>
        <p v-else-if="labelPending" role="status">Checking bin label…</p>
        <p v-else-if="confirmedLabel && !labelMatches" class="warning" role="status">Check the physical bin label.</p>
        <label>Counted quantity
          <input v-model.number="countedQuantity" type="number" inputmode="numeric" min="0" max="1000000" step="1" required />
        </label>
        <p v-if="observation === 'missing'">Missing item. Saving this observation requires review before transfer.</p>
        <p v-else-if="observation === 'extra'">Extra units. Saving this observation requires review before transfer.</p>
        <label v-if="countedQuantity === 1">Assessment
          <select v-model="assessment" required>
            <option value="">Select an assessment</option>
            <option value="match">Exact item, condition and completeness verified. No damage found.</option>
            <option value="damaged">Damaged</option>
            <option value="mismatch">Item, color, condition or completeness differs</option>
            <option value="uncertain">Uncertain</option>
          </select>
        </label>
        <fieldset v-if="needsContents" class="observed-contents">
          <legend>Observed set contents</legend>
          <label>Original box observed
            <select v-model="includesBox" required>
              <option value="">Choose yes or no</option><option :value="true">Yes</option><option :value="false">No</option>
            </select>
          </label>
          <label>Printed instructions observed
            <select v-model="includesInstructions" required>
              <option value="">Choose yes or no</option><option :value="true">Yes</option><option :value="false">No</option>
            </select>
          </label>
        </fieldset>
        <p v-if="observedContents && !contentsMatch" class="warning" role="status">
          The observed box or instructions differ from the posted contents. Saving this observation requires review before transfer.
        </p>
        <p v-else-if="countedQuantity === 1 && observation && observation !== 'match'" class="warning" role="status">
          Saving this observation requires review before transfer.
        </p>
        <label>Reason for inspection<input v-model="reason" required maxlength="240" /></label>
        <div v-if="canCloseReview" class="closure">
          <label><input v-model="closeReview" type="checkbox" /> Close review after this recheck</label>
          <p v-if="!closeReview">The inspection can be saved with the review still open.</p>
        </div>
      </fieldset>
      <footer>
        <button type="button" :disabled="saving" @click="emit('close')">Cancel</button>
        <button type="submit" class="primary" :disabled="!canSave">{{ saving ? 'Saving inspection…' : 'Save inspection' }}</button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
dialog { width: min(31rem, 96vw); overflow-wrap: anywhere }
p { margin: 0 }
.identity { display: grid; gap: .3rem }
fieldset { display: grid; gap: .7rem; border: 0; padding: 0; margin: 0; min-width: 0 }
.observed-contents, .closure { padding: .6rem; border-radius: 6px; background: var(--soft) }
.closure label { display: flex; align-items: center; gap: .5rem }
.closure input[type=checkbox] { width: 1rem; min-height: 1rem; flex-shrink: 0 }
.closure p { margin-top: .35rem }
footer { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: .6rem }
</style>
