<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { components } from './schema'
import { time } from './presentation'

type Page = components['schemas']['FulfillmentShippingPage']
type Command = Omit<components['schemas']['OpeningHandoffCommand'], 'commandId'>
const props = defineProps<{ page: Page; parcelId: string; disabled: boolean }>()
const emit = defineEmits<{ confirm: [Command] }>()
const completed = computed(() => props.page.openingParcels.filter(p => p.handoffId))
const current = computed(() => {
  const { page, parcelId } = props
  if (!page.openingStock || !page.shippingEligible || !page.destination) return
  const parcel = page.openingParcels.find(p => p.id === parcelId)
  const packed = page.parcels.find(p => p.id === parcelId)
  if (!parcel || !packed || parcel.handoffId || packed.handoffEventId || !parcel.quantity ||
      packed.packedQuantity !== parcel.quantity || packed.packVersion !== parcel.packVersion ||
      packed.label !== parcel.label || packed.toteCode !== parcel.toteCode) return
  return parcel
})
// The server identifies the current document even if it falls outside the visible history page.
const eligible = computed(() => {
  const parcel = current.value
  if (parcel?.documentId && parcel.trackingNumber && parcel.carrier) return parcel
})
const inspecting = ref(false)
const trigger = ref<HTMLButtonElement>()
const first = ref<HTMLInputElement>()
const message = ref('')
watch([() => props.page, () => props.parcelId, () => props.disabled], () => {
  inspecting.value = false
}, { flush: 'sync' })

function inspect() {
  if (props.disabled || !eligible.value) return
  inspecting.value = true
  message.value = ''
  nextTick(() => first.value?.focus())
}
function cancel() {
  inspecting.value = false
  nextTick(() => trigger.value?.focus())
}
function confirm(event: Event) {
  const { page } = props
  const parcel = eligible.value
  if (!inspecting.value || props.disabled || !parcel?.documentId) return
  const form = event.currentTarget as HTMLFormElement
  const data = new FormData(form)
  const field = (name: string) => String(data.get(name) ?? '')
  function invalid(name: string, reason: string) {
    message.value = reason
    const input = form.elements.namedItem(name)
    if (input instanceof HTMLElement) input.focus()
  }
  const confirmedOrder = field('confirmedOrder'), parcelLabel = field('parcelLabel')
  const toteCode = field('toteCode'), trackingNumber = field('trackingNumber')
  const quantity = Number(field('quantity')), evidence = field('evidence').trim()
  if (confirmedOrder !== page.orderId) return invalid('confirmedOrder', 'The order number differs from this order.')
  if (parcelLabel !== parcel.label) return invalid('parcelLabel', 'The label differs from the selected parcel.')
  if (toteCode !== parcel.toteCode) return invalid('toteCode', 'The tote differs from the packed tote.')
  if (trackingNumber !== parcel.trackingNumber) return invalid('trackingNumber', 'The tracking number differs from the current postage record.')
  if (quantity !== parcel.quantity) return invalid('quantity', 'Confirm the full count for this parcel.')
  if (!evidence || /\p{Cc}/u.test(evidence)) return invalid('evidence', 'Enter the carrier receipt or collection evidence.')
  if (!data.has('handoffConfirmed')) return
  inspecting.value = false
  emit('confirm', {
    orderId: page.orderId, expectedOrderRevision: page.revision, expectedVersion: page.openingVersion,
    expectedPackVersion: parcel.packVersion, expectedAddressReviewId: page.addressReviewId,
    parcelId: parcel.id, documentId: parcel.documentId, confirmedOrder, parcelLabel, toteCode,
    trackingNumber, quantity, evidence, handoffConfirmed: true,
  })
}
</script>

<template>
  <section v-if="current || completed.length" class="panel handoff" aria-label="Carrier handoff">
    <h2>Carrier handoff</h2>
    <div v-if="eligible" class="current">
      <p><strong>Parcel {{ eligible.label }}</strong> · Tote {{ eligible.toteCode }} · {{ eligible.quantity }} packed · ${{ eligible.itemCostUsd }} item cost</p>
      <p>{{ eligible.carrier }} · {{ eligible.trackingNumber }}</p>
      <button v-if="!inspecting" ref="trigger" type="button" :disabled="disabled" @click="inspect">Review carrier handoff</button>
      <form v-else aria-label="Inspect carrier handoff" autocomplete="off" @submit.prevent="confirm"
        @input="message = ''" @keydown.esc.prevent="cancel">
        <p>Check order {{ page.orderId }} and scan or enter the codes from the parcel and tote. This records the entire parcel as shipped and reduces stock and reservations by {{ eligible.quantity }}.</p>
        <fieldset :disabled="disabled">
          <legend class="sr">Confirm parcel and carrier evidence</legend>
          <label>Confirm order number<input ref="first" name="confirmedOrder" inputmode="numeric" required maxlength="19"></label>
          <label>Confirm parcel label<input name="parcelLabel" required maxlength="64" spellcheck="false"></label>
          <label>Confirm tote code<input name="toteCode" required maxlength="64" spellcheck="false"></label>
          <label>Confirm tracking number<input name="trackingNumber" required maxlength="150" spellcheck="false"></label>
          <label>Confirm piece count<input name="quantity" type="number" min="1" step="1" required></label>
          <label class="wide">Carrier receipt or collection evidence<input name="evidence" required maxlength="500"></label>
          <label class="wide check"><input type="checkbox" name="handoffConfirmed" required> I verified that the carrier received this parcel.</label>
        </fieldset>
        <p v-if="message" role="alert" class="warning">{{ message }}</p>
        <div class="actions">
          <button class="primary" :disabled="disabled">Record carrier handoff</button>
          <button type="button" @click="cancel">Cancel</button>
        </div>
      </form>
    </div>
    <p v-else-if="current">Confirm current postage and tracking for parcel {{ current.label }} before recording handoff.</p>
    <div v-for="p in completed" :key="p.id" class="record">
      <p><strong>Parcel {{ p.label }} · {{ p.quantity }} shipped</strong> · {{ p.carrier }} · {{ p.trackingNumber }}</p>
      <p>Tote {{ p.toteCode }} · ${{ p.itemCostUsd }} item cost <time v-if="p.handedOffAt" :datetime="p.handedOffAt"> · {{ time(p.handedOffAt) }}</time></p>
      <p>{{ p.evidence }}</p>
    </div>
  </section>
</template>

<style scoped>
.handoff, .current, form { display: grid; gap: 10px; min-width: 0 }
.handoff { padding: 16px; overflow-wrap: anywhere }
.current > button { justify-self: start }
.record { padding-top: 10px; border-top: 1px solid var(--line) }
.record p + p { margin-top: 4px; font-size: 14px; color: var(--muted) }
form { padding: 12px; border-radius: 6px; background: var(--soft) }
fieldset { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(225px,100%),1fr)); gap: 12px; margin: 0; padding: 0; border: 0; min-width: 0 }
label { display: grid; gap: 4px; min-width: 0; font-weight: 550 }
.wide { grid-column: 1 / -1 }
.check { display: flex; gap: 8px; align-items: center }
.check input[type=checkbox] { width: 1.05rem; height: 1.05rem; min-height: 0; flex: 0 0 1.05rem; margin: 0 }
.actions { flex-wrap: wrap }
.warning { margin: 0 }
</style>
