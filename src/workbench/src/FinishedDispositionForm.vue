<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import type { FinishedDispositionCommand, StockPage, TransferControls } from './api'
import { capacityLabel, exceedsCapacity } from './binCapacity'
import { partDescription } from './buildProjects'
import { contentKey, contentLabel, recordedContents, type Presence } from './setContents'
import SetContentsFields from './SetContentsFields.vue'
import { useBinRegistry } from './useBinRegistry'

type FinishedPosition = NonNullable<StockPage['finished']>['rows'][number]
type Action = FinishedDispositionCommand['action']
const props = defineProps<{
  position: FinishedPosition; revision: number; inspectionVersion: number; action: Action; referenceId: string
  controls: TransferControls; connected: boolean; current: boolean; checking: boolean
}>()
const emit = defineEmits<{ close: []; pending: []; saved: [correlationId: string] }>()
const { position, revision, inspectionVersion, action, referenceId } = props
const titles = { loss: 'Post finished item loss', recover: 'Recover finished item', release: 'Release finished item from quarantine' }
const confirmations = { loss: 'Confirm loss', recover: 'Confirm recovery', release: 'Confirm release' }
const confirmationText = {
  loss: 'I confirm the item is missing and one recorded unit should be removed',
  recover: 'I inspected the recovered item and confirmed where it will be stored',
  release: 'I inspected the exact item and confirmed its recorded condition, completeness and contents'
}
const dialog = ref<HTMLDialogElement>()
const destinationId = ref(''), sourceLabel = ref(''), destinationLabel = ref(''), reason = ref('')
const assessment = ref<FinishedDispositionCommand['assessment'] | ''>(action === 'loss' ? 'missing' : action === 'release' ? 'match' : '')
const box = ref<Presence>(''), instructions = ref<Presence>('')
const confirmed = ref(false), saving = ref(false), rejected = ref(false)
const activeDraft = action === 'loss' && position.draft?.action === 'create' ? position.draft : undefined
const reduceDraft = ref(false)
const trimmedReason = computed(() => reason.value.trim())
const sourceCode = computed(() => sourceLabel.value.trim())
const destinationCode = computed(() => action === 'recover' ? destinationLabel.value.trim() : sourceCode.value)
const bins = useBinRegistry(() => [sourceCode.value, destinationCode.value])
const source = computed(() => bins.rows.value.get(position.locationId)?.location)
const destination = computed(() => action === 'recover' ? bins.destinations.value.find(bin => bin.id === destinationId.value) : source.value)
const destinationRecord = computed(() => bins.rows.value.get(destinationId.value))
const full = computed(() => action === 'recover' && exceedsCapacity(destinationRecord.value, 1))
const sourceMatches = computed(() => bins.matches(source.value, sourceCode.value))
const destinationMatches = computed(() => bins.matches(destination.value, destinationCode.value))
const pendingLabels = computed(() => bins.pending(sourceCode.value) || bins.pending(destinationCode.value))
const needsContents = computed(() => position.catalog.itemType === 'set' && assessment.value === 'match')
const observedContents = computed(() => needsContents.value ? recordedContents(box.value, instructions.value) : undefined)
const differentContents = computed(() => !!observedContents.value && contentKey(observedContents.value) !== contentKey(position.setContents))
const quarantine = computed(() => action === 'recover' && (!!assessment.value && assessment.value !== 'match' || differentContents.value))
const disabled = computed(() => saving.value || rejected.value || !props.current || !props.controls.enabled || props.controls.pending)
const canSave = computed(() => !disabled.value && !!assessment.value && confirmed.value && !!destination.value && !full.value &&
  sourceMatches.value && destinationMatches.value && !pendingLabels.value && (!activeDraft || reduceDraft.value) &&
  (!needsContents.value || !!observedContents.value) && (action !== 'release' || !differentContents.value) &&
  !!trimmedReason.value && trimmedReason.value.length <= 240 && !/\p{Cc}/u.test(trimmedReason.value))

watch([destinationId, () => destination.value?.code], () => { destinationLabel.value = '' }, { flush: 'sync' })
watch(assessment, () => { box.value = ''; instructions.value = '' }, { flush: 'sync' })
watch([destinationId, sourceLabel, destinationLabel, assessment, box, instructions, reason, reduceDraft],
  () => { confirmed.value = false }, { flush: 'sync' })
onMounted(() => dialog.value?.showModal())

async function submit() {
  if (!canSave.value || !assessment.value || !destination.value) return
  const body: FinishedDispositionCommand = {
    commandId: crypto.randomUUID(), positionId: position.positionId, expectedRevision: revision,
    expectedInspectionVersion: inspectionVersion, action, referenceId, sourceLocationId: position.locationId,
    confirmedSourceLocationCode: sourceCode.value, destinationLocationId: destination.value.id,
    confirmedDestinationLocationCode: destinationCode.value, assessment: assessment.value, reason: trimmedReason.value,
    ...(activeDraft ? { reducedOfferId: activeDraft.offerId, reducedDraftVersion: activeDraft.version } : {}),
    confirmed: true, ...(observedContents.value ? { observedContents: observedContents.value } : {})
  }
  saving.value = true
  try {
    const result = await props.controls.dispatch({ kind: 'finished-disposition', workspaceId: props.controls.workspaceId, body })
    if (result?.kind === 'finished-disposition') emit('saved', result.correlationId)
    else if (props.controls.pending) emit('pending')
    else rejected.value = true
  } finally { saving.value = false }
}
</script>

<template>
  <dialog ref="dialog" aria-labelledby="finished-disposition-title" @cancel.stop.prevent="!saving && emit('close')" @keydown.esc.stop>
    <header class="panel-head">
      <h2 id="finished-disposition-title">{{ titles[action] }}</h2>
      <button type="button" aria-label="Close action" :disabled="saving" @click="emit('close')">×</button>
    </header>
    <form class="form-body" @submit.prevent="submit">
      <div>
        <strong>{{ position.catalog.name }} · {{ position.catalog.itemNumber }}</strong>
        <p>{{ partDescription(position.catalog) }}</p>
        <p v-if="position.catalog.itemType === 'set'">Recorded contents · {{ contentLabel(position.setContents) }}</p>
        <p>{{ action === 'recover' ? 'Last recorded bin' : 'Recorded bin' }} <b>{{ position.binCode }}</b> · Position revision {{ revision }}</p>
      </div>
      <p v-if="action === 'loss'">This posts the verified loss of one unit from stock.</p>
      <p v-else-if="action === 'recover'">Confirm the last recorded bin and the bin where you will store the recovered item. Check the item, color, condition and completeness. Damage, uncertainty or a difference in the recorded contents places the item in quarantine.</p>
      <p v-else>Release one unit after inspection confirms the recorded item. The unit stays in this bin.</p>
      <p v-if="rejected" class="warning" role="alert">
        {{ controls.feedback || 'The action could not be confirmed.' }} Close this form and review the current records.
      </p>
      <p v-else-if="!connected" role="status">Connect to verify the position and bin labels.</p>
      <p v-else-if="!current && checking" role="status">Checking the position and registered bins…</p>
      <p v-else-if="!current" class="warning" role="alert">The position, inspection or disposition changed. Close this form and verify the current records.</p>
      <fieldset :disabled="disabled">
        <label>Confirm source bin label<input v-model="sourceLabel" required maxlength="48" autocomplete="off" spellcheck="false" /></label>
        <template v-if="action === 'recover'">
          <label>Destination bin
            <select v-model="destinationId" required>
              <option value="">Select a bin</option>
              <option v-for="bin in bins.destinations.value" :key="bin.id" :value="bin.id">{{ bin.code }} · {{ bin.name }}</option>
            </select>
          </label>
          <p v-if="destination" :class="{ warning: full }" role="status">{{ capacityLabel(destinationRecord) }}<span v-if="full">. Choose another bin.</span></p>
          <label>Confirm destination bin label<input v-model="destinationLabel" required maxlength="48" autocomplete="off" spellcheck="false" /></label>
        </template>
        <p v-if="bins.error.value" class="warning" role="status">
          {{ bins.error.value }} <button type="button" @click="bins.attempt.value++">Retry bin label check</button>
        </p>
        <p v-else-if="pendingLabels" role="status">Checking bin labels…</p>
        <p v-else-if="(sourceCode && !sourceMatches) || (action === 'recover' && destination && destinationCode && !destinationMatches)" class="warning" role="status">
          Check the {{ sourceCode && !sourceMatches ? 'source' : 'destination' }} bin label.
        </p>
        <label v-if="action === 'recover'">Recovery assessment
          <select v-model="assessment" required>
            <option value="">Choose after inspection</option>
            <option value="match">Exact match, no damage</option>
            <option value="damaged">Damaged</option><option value="uncertain">Uncertain</option>
          </select>
        </label>
        <fieldset v-if="needsContents" class="contents"><legend>Observed set contents</legend>
          <SetContentsFields v-model:box="box" v-model:instructions="instructions" />
        </fieldset>
        <p v-if="quarantine" class="warning" role="status"><span v-if="differentContents">Box or instructions differ. </span>The recovered item will be held in quarantine.</p>
        <p v-if="action === 'release' && differentContents" class="warning" role="status">The observed contents differ from the record. The item must stay in quarantine.</p>
        <label v-if="activeDraft" class="confirm"><input v-model="reduceDraft" type="checkbox" required />
          Reduce draft offer {{ activeDraft.offerId }} by one unit and close its backing.
        </label>
        <label>Reason<input v-model="reason" required maxlength="240" /></label>
        <label class="confirm"><input v-model="confirmed" type="checkbox" required /> {{ confirmationText[action] }}</label>
      </fieldset>
      <footer>
        <button type="button" :disabled="saving" @click="emit('close')">Cancel</button>
        <button class="primary" type="submit" :disabled="!canSave">{{ saving ? 'Saving…' : confirmations[action] }}</button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
dialog { width: min(31rem, 96vw); overflow-wrap: anywhere }
p { margin: .25rem 0 }
fieldset { display: grid; gap: .7rem; border: 0; padding: 0; margin: 0; min-width: 0 }
.contents { border-radius: 6px; padding: .55rem; background: var(--soft) }
.confirm { display: flex; gap: .5rem; align-items: center }
.confirm input[type=checkbox] { width: 1rem; min-height: 1rem; flex-shrink: 0 }
footer { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: .6rem }
</style>
