<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { type FinishedTransferCommand, type StockPage, type TransferControls } from './api'
import { partDescription } from './buildProjects'
import { capacityLabel, exceedsCapacity } from './binCapacity'
import { useBinRegistry } from './useBinRegistry'

type FinishedPosition = NonNullable<StockPage['finished']>['rows'][number]
const props = defineProps<{
  position: FinishedPosition; revision: number; inspectionVersion: number; controls: TransferControls
  connected: boolean; current: boolean; checking: boolean
}>()
const emit = defineEmits<{
  close: []; saved: [result: { code: string; revision: number; correlationId: string }]; pending: []
}>()
const { position, revision, inspectionVersion } = props
const dialog = ref<HTMLDialogElement>()
const destinationId = ref(''), sourceLabel = ref(''), destinationLabel = ref(''), reason = ref('')
const sending = ref(false), rejected = ref(false)
const labels = computed(() => [sourceLabel.value.trim(), destinationLabel.value.trim()])
const bins = useBinRegistry(() => labels.value)
const source = computed(() => bins.rows.value.get(position.locationId)?.location)
const destinations = computed(() => bins.destinations.value.filter(bin => bin.id !== position.locationId))
const destination = computed(() => destinations.value.find(bin => bin.id === destinationId.value))
const destinationBin = computed(() => bins.rows.value.get(destinationId.value))
const full = computed(() => exceedsCapacity(destinationBin.value, 1))
const sourceMatching = computed(() => bins.matches(source.value, labels.value[0]))
const destinationMatching = computed(() => bins.matches(destination.value, labels.value[1]))
const labelsPending = computed(() => labels.value.some(value => bins.pending(value)))
const validReason = computed(() => !!reason.value.trim() && reason.value.trim().length <= 240 &&
  !/\p{Cc}/u.test(reason.value.trim()))
const fieldsDisabled = computed(() => sending.value || rejected.value || !props.current ||
  !props.controls.enabled || props.controls.pending)
const canSubmit = computed(() => !fieldsDisabled.value && !!destination.value && !full.value &&
  sourceMatching.value && destinationMatching.value && !labelsPending.value && validReason.value)

watch([destinationId, () => destination.value?.code], () => { destinationLabel.value = '' })
onMounted(() => dialog.value?.showModal())

async function submit() {
  const target = destination.value
  if (!canSubmit.value || !target) return
  const body: FinishedTransferCommand = {
    commandId: crypto.randomUUID(), positionId: position.positionId, expectedRevision: revision,
    sourceLocationId: position.locationId, confirmedSourceLocationCode: labels.value[0],
    destinationLocationId: target.id, confirmedDestinationLocationCode: labels.value[1], reason: reason.value.trim(),
    ...(inspectionVersion > 0 ? { expectedInspectionVersion: inspectionVersion } : {})
  }
  sending.value = true
  try {
    const receipt = await props.controls.dispatch({ kind: 'finished-transfer', workspaceId: props.controls.workspaceId, body })
    if (receipt?.kind === 'finished-transfer') {
      emit('saved', { code: target.code, revision: receipt.revision, correlationId: receipt.correlationId })
    } else if (props.controls.pending) {
      emit('pending')
    } else {
      rejected.value = true
    }
  } finally { sending.value = false }
}
</script>

<template>
  <dialog ref="dialog" aria-labelledby="finished-transfer-title" @cancel.stop.prevent="!sending && emit('close')" @keydown.esc.stop>
    <header class="panel-head">
      <h2 id="finished-transfer-title">Transfer finished item</h2>
      <button type="button" aria-label="Close transfer" :disabled="sending" @click="emit('close')">×</button>
    </header>
    <form class="form-body" @submit.prevent="submit">
      <div class="identity">
        <strong>{{ position.catalog.name }} · {{ position.catalog.itemNumber }}</strong>
        <p>{{ partDescription(position.catalog) }}</p>
        <p>1 unlisted unit in <b>{{ position.binCode }}</b> · Position revision {{ revision }}</p>
      </div>
      <p>Check the physical labels on both bins before confirming the move.</p>
      <p v-if="rejected" class="warning" role="alert">
        {{ controls.feedback || 'The move could not be confirmed.' }} Close this form and review the current position before trying again.
      </p>
      <p v-else-if="!connected" role="status">Connect to verify this position and its bins.</p>
      <p v-else-if="!current && checking" role="status">Checking the position and registered bins…</p>
      <p v-else-if="!current" class="warning" role="alert">The position or inspection changed. Close this form and verify the current records.</p>
      <fieldset :disabled="fieldsDisabled">
        <label>Destination bin
          <select v-model="destinationId" required>
            <option value="">Select a bin</option>
            <option v-for="bin in destinations" :key="bin.id" :value="bin.id">{{ bin.code }} · {{ bin.name }}</option>
          </select>
        </label>
        <p v-if="destination" :class="{ warning: full }" role="status">{{ capacityLabel(destinationBin) }}<span v-if="full">. Choose another bin for this item.</span></p>
        <label>Confirm source bin label
          <input v-model="sourceLabel" required maxlength="48" autocomplete="off" spellcheck="false" />
        </label>
        <label>Confirm destination bin label
          <input v-model="destinationLabel" required maxlength="48" autocomplete="off" spellcheck="false" />
        </label>
        <p v-if="bins.error.value" class="warning" role="status">
          {{ bins.error.value }} <button type="button" @click="bins.attempt.value++">Retry bin label check</button>
        </p>
        <p v-else-if="labelsPending" role="status">Checking bin labels…</p>
        <p v-else-if="(labels[0] && !sourceMatching) || (destination && labels[1] && !destinationMatching)" class="warning" role="status">
          Check the {{ labels[0] && !sourceMatching ? 'source' : 'destination' }} bin label.
        </p>
        <label>Reason for transfer
          <input v-model="reason" required maxlength="240" />
        </label>
      </fieldset>
      <footer>
        <button type="button" :disabled="sending" @click="emit('close')">Cancel</button>
        <button type="submit" class="primary" :disabled="!canSubmit">{{ sending ? 'Confirming transfer…' : 'Confirm transfer' }}</button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
dialog { width: min(31rem, 96vw); overflow-wrap: anywhere }
p { margin: 0 }
.identity { display: grid; gap: .3rem }
fieldset { display: grid; gap: .8rem; border: 0; padding: 0; margin: 0; min-width: 0 }
footer { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: .6rem }
</style>
