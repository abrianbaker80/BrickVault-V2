<script setup lang="ts">
import { computed, onMounted, ref, shallowRef, watch } from 'vue'
import { api, explain } from './api'
import { validLabel } from './binLabels'
import { capacityLabel } from './binCapacity'
import { custodyActions, type Custody, type CustodyCommand, type CustodyTarget } from './fulfillmentCustody'

const props = defineProps<{ page: Custody; target: CustodyTarget; disabled: boolean }>()
const emit = defineEmits<{ confirm: [CustodyCommand]; cancel: [] }>()
// Pin both versions when the operator opens the form. A background refresh must never rebase their decision.
const revision = props.page.orderRevision
const version = props.page.version
const originalOrder = props.page.orderId
const handoff = props.target.action === 'handoff' ? props.target.parcel : undefined
const currentParcel = computed(() => handoff && props.page.parcels.find(p => p.id === handoff.id))
const stale = computed(() => props.page.orderRevision !== revision || props.page.version !== version || props.page.orderId !== originalOrder ||
  (handoff && (!currentParcel.value || currentParcel.value.packVersion !== handoff.packVersion ||
    currentParcel.value.label !== handoff.label || currentParcel.value.toteCode !== handoff.toteCode ||
    currentParcel.value.packedQuantity !== handoff.packedQuantity || !!currentParcel.value.handoffEventId)))
function displayField(value: string) {
  return /[^\p{White_Space}\p{Cf}]/u.test(value) ? value : 'No visible text'
}
const postageId = ref('')
const candidates = computed(() => {
  const current = new Map(currentParcel.value?.handoffLabels?.map(label => [label.documentId, label]))
  return (handoff?.handoffLabels ?? []).filter(saved => {
    const row = current.get(saved.documentId)
    return row && row.carrier === saved.carrier && row.service === saved.service &&
      row.trackingNumber === saved.trackingNumber && row.purchaseReference === saved.purchaseReference
  })
})
const postage = computed(() => candidates.value.find(row => row.documentId === postageId.value))
const labelChanged = ref(false)
watch(candidates, () => {
  if (postageId.value && !postage.value) {
    postageId.value = ''
    labelChanged.value = true
  }
}, { flush: 'sync' })
const subject = computed(() => 'source' in props.target ? props.target.source : 'balance' in props.target ? props.target.balance : undefined)
const balance = computed(() => 'balance' in props.target ? props.target.balance : undefined)
const shipping = computed(() => props.target.action === 'pack' || props.target.action === 'handoff')
const parcels = computed(() => props.page.parcels.filter(p => !p.handoffEventId && p.toteCode === balance.value?.toteCode))
const quantityLimit = computed(() => {
  const row = subject.value
  if (!row) return 0
  if (props.target.action === 'recover' && 'state' in row && row.state !== 'recovery') {
    const amendment = props.page.amendments.find(a => a.inventoryId === row.inventoryId)
    return Math.min(row.quantity,amendment?.excessQuantity ?? 0)
  }
  return props.target.action === 'short' && 'shortQuantity' in row ? row.quantity - row.shortQuantity : row.quantity
})
const title = ref<HTMLElement>()
const order = ref(''), tote = ref(''), bin = ref(''), item = ref(''), color = ref(''), condition = ref('')
const quantity = ref<number | null>(null), parcelChoice = ref(''), label = ref(''), reason = ref(''), evidence = ref('')
const inspection = ref(''), message = ref('')
const mixed = ref(false)
const quarantineIntake = computed(() => props.target.action === 'return' ||
  (props.target.action === 'recover' && inspection.value === 'quarantine'))
watch(quarantineIntake, allowed => {
  if (!allowed && ['damaged','unverified'].includes(condition.value)) condition.value = ''
})
const alternate = ref(false), search = ref(''), looking = ref(false), lookupMessage = ref('')
const destination = shallowRef<Awaited<ReturnType<typeof api.lookupLabel>>>()
let lookupVersion = 0
watch([alternate,search], () => {
  ++lookupVersion
  destination.value=undefined; lookupMessage.value=''; looking.value=false; bin.value=''
}, {flush:'sync'})
async function findBin() {
  if (!validLabel(search.value) || props.disabled || looking.value) return
  const request = ++lookupVersion
  looking.value=true; lookupMessage.value=''
  try {
    const found=await api.lookupLabel(search.value)
    if (request!==lookupVersion) return
    if (!found.complete || found.bin.archived) { lookupMessage.value='Select an active bin with a complete label match.'; return }
    destination.value=found
  } catch (e) { if(request===lookupVersion) lookupMessage.value=explain(e) }
  finally { if(request===lookupVersion) looking.value=false }
}
onMounted(() => title.value?.focus())

function confirm() {
  if (props.disabled || stale.value) return
  message.value = ''
  const target = props.target
  const action = target.action
  const base = { action, expectedOrderRevision:revision, expectedVersion:version }
  const note = { reason:reason.value.trim(), evidence:evidence.value.trim() }
  if (action === 'substitution' && 'source' in target) {
    emit('confirm', { ...base, inventoryId:target.source.inventoryId, positionId:target.source.positionId, ...note })
    return
  }
  if (shipping.value && order.value !== originalOrder) { message.value = 'The entered order number differs from this order.'; return }
  const expectedTote = balance.value?.toteCode ?? handoff?.toteCode
  if (expectedTote && tote.value !== expectedTote) { message.value = 'The entered tote differs from the recorded tote.'; return }
  if (action === 'handoff' && 'parcel' in target) {
    if (label.value !== target.parcel.label) { message.value = 'The scanned label differs from the selected parcel.'; return }
    if (!postage.value || !handoff) { message.value = 'Select the current postage label attached to this parcel.'; return }
    emit('confirm', { ...base, parcelId:handoff.id, parcelLabel:label.value, toteCode:tote.value,
      postageDocumentId:postage.value.documentId, expectedPackVersion:handoff.packVersion, ...note })
    return
  }
  const row = subject.value
  if (!row || !quantity.value || quantity.value < 1 || quantity.value > quantityLimit.value) {
    message.value = 'Enter a whole quantity within the available balance.'; return
  }
  if (item.value !== row.itemNumber || color.value !== String(row.colorId) || (!quarantineIntake.value && condition.value !== row.condition)) {
    message.value = 'The entered item, color ID or condition differs from the selected lot.'; return
  }
  const destinationBin = alternate.value ? destination.value?.bin.location : undefined
  if (alternate.value && !destinationBin) { message.value = 'Look up the alternate bin before confirming the destination.'; return }
  if (action !== 'pack' && bin.value !== (destinationBin?.code ?? row.binCode)) { message.value = 'The entered bin differs from the selected physical destination or pick position.'; return }
  const fields = { ...base, inventoryId:row.inventoryId, positionId:row.positionId, toteCode:tote.value, itemNumber:item.value,
    colorId:row.colorId, condition:condition.value, quantity:quantity.value }
  if ('source' in target) {
    emit('confirm', { ...fields, binCode:bin.value, ...(action === 'short' ? { reason:note.reason } : {}),
      ...(action === 'pick' && mixed.value ? { basisMode:'fifo', evidence:note.evidence } : {}) })
    return
  }
  if (!('balance' in target)) return
  if (action === 'pack') {
    const existing = parcels.value.find(p => p.id === parcelChoice.value)
    if (parcelChoice.value !== 'new' && (!existing || label.value !== existing.label)) {
      message.value = 'The scanned label differs from the selected parcel.'; return
    }
    emit('confirm', { ...fields, pickId:target.balance.pickId, parcelId:existing?.id ?? crypto.randomUUID(), parcelLabel:label.value })
    return
  }
  if (target.balance.parcelLabel && label.value !== target.balance.parcelLabel) { message.value = 'The entered label differs from the recorded parcel.'; return }
  emit('confirm', { ...fields, ...note, pickId:target.balance.pickId, binCode:bin.value, parcelId:target.balance.parcelId,
    parcelLabel:target.balance.parcelLabel ? label.value : null, sourceState:target.balance.state, destinationLocationId:destinationBin?.id,
    inspection:action==='return' ? 'quarantine' : action==='inspect' ? 'sellable' : inspection.value })
}
</script>

<template>
  <section class="panel" aria-label="Custody confirmation">
    <header class="panel-head"><h2 ref="title" tabindex="-1">{{ custodyActions[target.action] }}</h2></header>
    <form class="custody-form" autocomplete="off" @submit.prevent="confirm">
      <p v-if="subject"><strong>{{ subject.itemName }}</strong> · Lot {{ subject.inventoryId }} · {{ subject.quantity }} units at {{ subject.binCode }}</p>
      <p v-if="subject?.variantDetails">{{ subject.variantDetails }}</p>
      <p v-if="handoff">Parcel {{ handoff.label }} · {{ handoff.packedQuantity }} packed · tote {{ handoff.toteCode }}</p>
      <ul v-if="target.action === 'handoff' && target.finished.length" aria-label="Finished items in this handoff">
        <li v-for="unit in target.finished" :key="unit.packId">{{ unit.catalog?.name }} · Lot {{ unit.inventoryId }}</li>
      </ul>
      <p v-if="target.action === 'substitution'">Record the proposed item and buyer evidence. Picking a replacement requires an accepted order change and a matching reservation.</p>
      <p v-if="target.action === 'pick' && mixed">For the selected lot and bin, pick from the first eligible receipt in the list.</p>
      <p v-if="target.action === 'return'">Record the condition you actually received. The returned units stay in quarantine for inspection.</p>
      <p v-if="target.action === 'inspect'">Release units after checking their condition, completeness and listed accessories against the original order. Keep any mismatch in quarantine.</p>
      <p v-if="target.action === 'recover'">Inspect units released by the order amendment or cancellation and confirm their physical destination.</p>
      <p v-if="target.action === 'recover'">Up to {{ quantityLimit }} units can be recovered from this position.</p>
      <fieldset :disabled="disabled || stale">
        <div class="fields">
          <label v-if="shipping">Confirm order number<input v-model="order" inputmode="numeric" required maxlength="19"></label>
          <label v-if="target.action !== 'substitution'">Tote code<input v-model="tote" required maxlength="64"></label>
          <template v-if="target.action === 'recover' || target.action === 'return'">
            <label>Return destination<select v-model="alternate"><option :value="false">Original bin</option><option :value="true">Another registered bin</option></select></label>
            <div v-if="alternate" class="lookup">
              <label>Find alternate bin by label<input v-model="search" maxlength="48" spellcheck="false"></label>
              <button type="button" :disabled="!validLabel(search) || looking" @click="findBin">Find return bin</button>
              <p v-if="looking || lookupMessage" role="status">{{ lookupMessage || 'Looking up bin…' }}</p>
              <p v-if="destination" role="status">{{ destination.bin.location.code }} · {{ destination.bin.location.name }} · {{ capacityLabel(destination.bin) }}</p>
            </div>
          </template>
          <template v-if="subject && target.action !== 'substitution'">
            <label v-if="target.action !== 'pack'">{{ alternate ? 'Confirm alternate bin code' : target.action==='inspect' ? 'Confirm quarantine bin' : 'Confirm original bin' }}<input v-model="bin" required maxlength="64"></label>
            <label>Confirm item number<input v-model="item" required maxlength="256"></label>
            <label>Confirm color ID<input v-model="color" inputmode="numeric" required maxlength="10"></label>
            <label>Confirm condition<select v-model="condition" required><option value="">Choose condition</option><option value="N">New</option><option value="U">Used</option>
              <option v-if="quarantineIntake" value="damaged">Damaged</option>
              <option v-if="quarantineIntake" value="unverified">Unable to verify</option>
            </select></label>
            <label>Confirmed quantity<input type="number" v-model.number="quantity" min="1" :max="quantityLimit" step="1" required></label>
          </template>
          <label v-if="target.action === 'pack'">Destination parcel<select required v-model="parcelChoice">
            <option value="">Choose parcel</option><option value="new">Create a new parcel</option>
            <option v-for="p in parcels" :key="p.id" :value="p.id">{{ p.label }} · {{ p.packedQuantity }} packed</option>
          </select></label>
          <label v-if="shipping || balance?.parcelLabel">Confirm parcel label<input required maxlength="64" v-model="label"></label>
          <template v-if="handoff">
            <p v-if="labelChanged && !postage" role="status" class="warning">The selected postage label changed. Check the label attached to the parcel again.</p>
            <label v-if="candidates.length">Postage label on this parcel<select required v-model="postageId">
              <option value="">Choose the label attached to the parcel</option>
              <option v-for="candidate in candidates" :key="candidate.documentId" :value="candidate.documentId">
                {{ displayField(candidate.carrier) }} / {{ displayField(candidate.service) }} / {{ candidate.trackingNumber }} / {{ displayField(candidate.purchaseReference) }}
              </option>
            </select></label>
            <p v-else class="warning">No current postage label is available in this confirmation.
              <a :href="'#fulfillment/' + originalOrder + '/shipping'">Review shipping documents and postage</a>,
              then reopen custody to check the current labels.</p>
            <dl v-if="postage" class="label-details">
              <dt>Carrier and service</dt><dd>{{ displayField(postage.carrier) }} / {{ displayField(postage.service) }}</dd>
              <dt>Tracking number</dt><dd>{{ postage.trackingNumber }}</dd>
              <dt>Purchase reference</dt><dd>{{ displayField(postage.purchaseReference) }}</dd>
            </dl>
          </template>
          <label v-if="target.action === 'recover'">Inspection result<select v-model="inspection" required>
            <option value="">Choose result</option><option value="sellable">Sellable, listed condition and accessories verified in the selected bin</option>
            <option value="quarantine">Quarantine, further inspection required</option>
          </select></label>
          <label v-if="!['pick','pack'].includes(target.action)">Reason<input v-model="reason" required maxlength="500"></label>
          <label v-if="target.action === 'pick'">Receipt identity
            <select v-model="mixed"><option :value="false">Physically identified receipt</option><option :value="true">Indistinguishable mixed-bin stock · FIFO</option></select>
          </label>
          <label v-if="!['pick','pack','short'].includes(target.action) || (target.action === 'pick' && mixed)">
            Observed evidence<input v-model="evidence" required maxlength="500">
          </label>
        </div>
        <p v-if="message" role="alert" class="warning">{{ message }}</p>
        <button class="primary" type="submit" :disabled="!!handoff && !postage">{{ custodyActions[target.action] }}</button>
      </fieldset>
      <p v-if="stale" role="alert" class="warning">Custody or order contents changed. Close this form and review the current quantities.</p>
      <button class="cancel" type="button" @click="emit('cancel')">Close confirmation</button>
    </form>
  </section>
</template>

<style scoped>
.custody-form{display:grid;gap:12px;padding:16px}.fields{display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(min(190px,100%),1fr));margin-bottom:14px}
label{display:grid;gap:4px;font-weight:550}fieldset{min-width:0;padding:0;border:0}.cancel{justify-self:start}input,select{width:100%;min-width:0}
.label-details{margin:0;overflow-wrap:anywhere}.label-details dt{font-weight:550}.label-details dd{margin:0 0 .35rem}
</style>
