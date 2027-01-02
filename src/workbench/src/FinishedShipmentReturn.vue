<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { api, explain } from './api'
import { capacityLabel } from './binCapacity'
import { sameLabel, validLabel } from './binLabels'
import { recordedContents, type Presence } from './setContents'
import type { Custody, CustodyCommand, Parcel, ShippedBuild } from './fulfillmentCustody'

const props = defineProps<{ page: Custody; parcel: Parcel; unit: ShippedBuild; disabled: boolean }>()
const emit = defineEmits<{ cancel: []; confirm: [CustodyCommand] }>()
const heading = ref<HTMLElement>()
onMounted(() => heading.value?.focus())

const order = ref(''), tracking = ref(''), item = ref(''), color = ref(''), condition = ref('')
const box = ref<Presence>(''), instructions = ref<Presence>('')
const contents = computed(() => recordedContents(box.value, instructions.value))
const bin = ref(''), lookupError = ref(''), looking = ref(false)
const destination = shallowRef<Awaited<ReturnType<typeof api.lookupLabel>>>()
const reason = ref(''), evidence = ref(''), confirmed = ref(false)
let lookupVersion = 0
onBeforeUnmount(() => { ++lookupVersion })
watch(bin, () => {
  ++lookupVersion
  destination.value = undefined
  looking.value = false
  lookupError.value = ''
}, { flush: 'sync' })
watch([order, tracking, item, color, condition, box, instructions, bin, destination, reason, evidence],
  () => { confirmed.value = false }, { flush: 'sync' })

const canCheck = computed(() => validLabel(bin.value) && !props.disabled && !looking.value)
async function checkBin() {
  if (!canCheck.value) return
  const version = ++lookupVersion
  destination.value = undefined
  lookupError.value = ''
  looking.value = true
  try {
    const result = await api.lookupLabel(bin.value)
    if (version !== lookupVersion) return
    if (result.complete && !result.bin.archived) destination.value = result
    else lookupError.value = 'Scan an active registered quarantine bin.'
  } catch (error) {
    if (version === lookupVersion) lookupError.value = explain(error)
  } finally { if (version === lookupVersion) looking.value = false }
}
const ready = computed(() => !props.disabled && props.page.finishedReturns && !props.unit.returned &&
  order.value === props.page.orderId && tracking.value === props.unit.trackingNumber &&
  item.value === props.unit.itemNumber && (props.unit.colorId == null || color.value === String(props.unit.colorId)) &&
  !!condition.value && (!props.unit.setContents || !!contents.value) &&
  !!destination.value && sameLabel(bin.value, destination.value.matchedLabel) &&
  !!reason.value.trim() && !!evidence.value.trim() && !/\p{Cc}/u.test(reason.value + evidence.value))
function receive() {
  if (!ready.value || !confirmed.value || !destination.value) return
  const { page, parcel, unit } = props
  emit('confirm', { action: 'finished-return', expectedOrderRevision: page.orderRevision, expectedVersion: page.version,
    finishedPackId: unit.packId, finishedEventId: unit.handoffId, positionId: unit.positionId,
    inventoryId: unit.inventoryId, parcelId: parcel.id, parcelLabel: parcel.label, itemNumber: item.value,
    trackingNumber: tracking.value, ...(unit.colorId != null ? { colorId: unit.colorId } : {}),
    quantity: 1, destinationLocationId: destination.value.bin.location.id,
    binCode: bin.value, condition: condition.value, ...(unit.setContents ? { finishedSetContents: contents.value } : {}),
    reason: reason.value.trim(), evidence: evidence.value.trim() })
}
</script>

<template>
  <form class="receipt" aria-label="Receive finished return" @submit.prevent="receive">
    <h4 ref="heading" tabindex="-1">Receive finished return</h4>
    <p>Match one physical item to this parcel. Keep it in quarantine for inspection. Refunds and marketplace restock are separate.</p>
    <fieldset :disabled="disabled">
      <legend>Match the shipment</legend>
      <label>Confirm order number<input v-model="order" required inputmode="numeric" autocomplete="off"></label>
      <p v-if="order && order !== page.orderId">Check the order number.</p>
      <p>Use the tracking number from the original outbound parcel.</p>
      <label>Confirm tracking number<input v-model="tracking" required maxlength="150" autocomplete="off" spellcheck="false"></label>
      <p v-if="tracking && tracking !== unit.trackingNumber">Tracking must match this parcel.</p>
      <label>Confirm item number<input v-model="item" required maxlength="128" autocomplete="off" spellcheck="false"></label>
      <p v-if="item && item !== unit.itemNumber">Check the item number against the original shipment.</p>
      <template v-if="unit.colorId != null">
        <label>Confirm color ID<input v-model="color" required inputmode="numeric" autocomplete="off"></label>
        <p v-if="color && color !== String(unit.colorId)">Check the color against the original shipment.</p>
      </template>
    </fieldset>
    <fieldset :disabled="disabled">
      <legend>Record what arrived</legend>
      <label>Observed condition<select v-model="condition" required>
        <option value="">Select condition</option><option value="N">New</option><option value="U">Used</option>
        <option value="damaged">Damaged</option><option value="unverified">Unable to verify condition</option>
      </select></label>
      <template v-if="unit.setContents">
        <label>Original box observed<select v-model="box" required>
          <option value="">Select</option><option value="yes">Present</option><option value="no">Absent</option>
        </select></label>
        <label>Printed instructions observed<select v-model="instructions" required>
          <option value="">Select</option><option value="yes">Present</option><option value="no">Absent</option>
        </select></label>
      </template>
      <label>Return reason<input v-model="reason" required maxlength="240"></label>
      <label>Receipt evidence<input v-model="evidence" required maxlength="500"></label>
    </fieldset>
    <fieldset :disabled="disabled">
      <legend>Quarantine location</legend>
      <label>Scan quarantine bin label<input v-model="bin" required maxlength="48" autocomplete="off"
        spellcheck="false" @keydown.enter.prevent="checkBin"></label>
      <button type="button" :disabled="!canCheck" @click="checkBin">Check bin</button>
      <p v-if="lookupError" role="alert">{{ lookupError }}</p>
      <p v-else-if="looking" role="status">Looking up bin…</p>
      <p v-else-if="destination" role="status">{{ destination.bin.location.code }} · {{ destination.bin.location.name }}
        <template v-if="!destination.isCanonical"> · Matched label {{ destination.matchedLabel }}</template>
        · {{ capacityLabel(destination.bin) }}</p>
      <label class="confirm"><input type="checkbox" v-model="confirmed" required :disabled="!ready">
        I matched this unit to the shipment, including its variant and color, and placed it in the checked quarantine bin.</label>
    </fieldset>
    <div class="actions">
      <button type="button" @click="emit('cancel')">Cancel</button>
      <button type="submit" :disabled="!ready || !confirmed">Receive into quarantine</button>
    </div>
  </form>
</template>

<style scoped>
.receipt,fieldset,label{display:grid;gap:.5rem;min-width:0}
.receipt{margin-top:.8rem;border-top:1px solid var(--line);padding-top:.8rem;max-width:32rem;overflow-wrap:anywhere}
.receipt p,.receipt h4,fieldset{margin:0}
fieldset,legend{padding:0;border:0}
input:not([type=checkbox]),select{width:100%;min-width:0}
legend{font-weight:600;padding:.5rem 0}
.confirm,.actions{display:flex;gap:.5rem;align-items:center}
.actions{flex-wrap:wrap}
.confirm input{height:1.15rem;width:1.15rem;min-height:0;flex:none}
</style>
