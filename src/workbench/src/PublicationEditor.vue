<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { type PublicationIntent, type PublicationPreview } from './api'
import { money, parseMoney } from './receiving'
import { contentLabel } from './setContents'
import { label } from './presentation'

const props = defineProps<{ preview: PublicationPreview; enabled: boolean }>()
const emit = defineEmits<{ submit: [PublicationIntent] }>()
const operation = ref<PublicationIntent['operation'] | ''>('')
const quantity = ref('')
const description = ref('')
const remarks = ref('')
const price = ref('')
const multiple = ref('')
const retain = ref('')
const location = ref('')
const changeTiers = ref(false)
const tiers = ref<{ units: string; price: string }[]>([])
const reason = ref('')
const feedback = ref('')
const confirm = ref(false)
const title = 'Prepare a listing change'
const names: Record<string,string> = { create: 'Create listing', quantity: 'Adjust quantity', terms: 'Change listing terms',
  withdraw: 'Withdraw availability', retain: 'Move to stockroom', delete: 'Delete retained listing' }
const priceLabel = computed(() => 'Unit price (' + props.preview.offer.currency + ')')
const exposeTerms = computed(() => ['create', 'terms'].includes(operation.value))
watch([() => props.preview.token, operation], () => {
  confirm.value = false
  feedback.value = reason.value = quantity.value = remarks.value = price.value = multiple.value = location.value = retain.value = ''
  description.value = props.preview.offer.buyerDescription ?? ''
  changeTiers.value = false
  tiers.value = []
}, { flush: 'sync' })
watch(() => [quantity.value, description.value, remarks.value, price.value, multiple.value, retain.value, location.value,
  reason.value, changeTiers.value, JSON.stringify(tiers.value)], () => { confirm.value = false }, { flush: 'sync' })
function integer(text: string, signed = false) {
  if (!(signed ? /^[+-]?\d+$/ : /^\d+$/).test(text.trim())) throw new Error('Enter a whole number of units.')
  const n = Number(text)
  if (!Number.isSafeInteger(n) || Math.abs(n) > 2147483647) throw new Error('Quantity is outside the supported range.')
  return n
}
function submit() {
  feedback.value = ''
  if (!props.enabled || !operation.value || !props.preview.operations.includes(operation.value)) return
  try {
    if (!reason.value.trim()) throw new Error('Enter the reason for this change.')
    const command: PublicationIntent = { commandId: crypto.randomUUID(), offerId: props.preview.offerId,
      token: props.preview.token, operation: operation.value as PublicationIntent['operation'], reason: reason.value.trim() }
    if (operation.value === 'create') command.targetQuantity = integer(quantity.value)
    if (operation.value === 'quantity') {
      command.quantityDelta = integer(quantity.value, true)
      if (!command.quantityDelta) throw new Error('Enter the number to add or subtract.')
    }
    if (exposeTerms.value) {
      const terms: NonNullable<PublicationIntent['terms']> = {}
      if (description.value.trim() && (operation.value === 'create' || description.value.trim() !== props.preview.observed?.terms.description))
        terms.description = description.value.trim()
      if (operation.value === 'create' && !terms.description) throw new Error('Enter the description the buyer will see.')
      if (remarks.value.trim()) terms.privateRemarks = remarks.value.trim()
      if (price.value) terms.unitPriceMinor = parseMoney(price.value, props.preview.offer.currency)
      if (multiple.value) terms.bulk = integer(multiple.value)
      if (retain.value) terms.retain = retain.value === 'yes'
      if (location.value) terms.stockRoomId = location.value as NonNullable<typeof terms.stockRoomId>
      if (changeTiers.value) terms.tiers = tiers.value.map(tier => ({
        minimumQuantity: integer(tier.units), unitPriceMinor: parseMoney(tier.price, props.preview.offer.currency)
      }))
      if (!Object.keys(terms).length) throw new Error('Choose at least one listing term to change.')
      command.terms = terms
    }
    if (!confirm.value) { confirm.value = true; return }
    emit('submit', command)
    confirm.value = false
  } catch (error) {
    feedback.value = error instanceof Error ? error.message : 'Check the listing values.'
  }
}
</script>

<template>
  <section class="panel" :aria-label="title">
    <header class="panel-head"><h2>{{ title }}</h2></header>
    <div class="body">
      <p><strong>{{ preview.offer.itemNumber }}</strong> · {{ preview.offer.itemType }} · {{ preview.offer.condition }} ·
        {{ preview.offer.backedQuantity }} backed · {{ money(preview.offer.unitPriceMinor, preview.offer.currency) }} per unit</p>
      <p v-if="preview.offer.setContents">{{ contentLabel(preview.offer.setContents) }}</p>
      <p v-if="preview.offer.buyerDescription">Recorded buyer description · {{ preview.offer.buyerDescription }}</p>
      <p v-if="preview.observed">Observed lot {{ preview.observed.inventoryId }} · {{ preview.observed.quantity }} units · {{ preview.observed.terms.description }}</p>
      <p v-else>No verified listing observation for this offer.</p>
      <ul v-if="preview.reasons.length"><li v-for="r in preview.reasons" :key="r">{{ label(r.replaceAll('_',' ')) }}</li></ul>
      <form v-if="preview.operations.length" @submit.prevent="submit">
        <label>Listing action<select v-model="operation" required><option disabled value="">Choose an action</option>
          <option v-for="kind in preview.operations" :key="kind" :value="kind">{{ names[kind] || label(kind) }}</option></select></label>
        <template v-if="operation">
          <label v-if="operation === 'create' || operation === 'quantity'">{{ operation === 'create' ? 'Starting quantity' : 'Quantity to add (+) or subtract (−)' }}
            <input v-model="quantity" required inputmode="text"></label>
          <template v-if="exposeTerms">
            <label>Buyer-visible description<textarea v-model="description" :readonly="!!preview.offer.buyerDescription" :required="operation === 'create'"></textarea></label>
            <label>Private remarks<input v-model="remarks"></label>
            <div class="fields"><label>{{ priceLabel }}<input v-model="price" inputmode="decimal"></label>
              <label>Purchase multiple<input v-model="multiple" inputmode="numeric"></label>
              <label>Retain at zero<select v-model="retain"><option value="">Use existing setting</option><option value="yes">Yes</option><option value="no">No</option></select></label>
              <label>Listing location<select v-model="location"><option value="">Use existing setting</option><option value="public">Public</option><option value="A">Stockroom A</option></select></label></div>
            <label class="inline"><input v-model="changeTiers" type="checkbox">Set quantity pricing</label>
            <div v-if="changeTiers">
              <div v-for="(tier,index) in tiers" :key="index" class="fields">
                <label>Minimum units<input v-model="tier.units" inputmode="numeric" required></label>
                <label>Tier price<input v-model="tier.price" inputmode="decimal" required></label>
                <button type="button" @click="tiers.splice(index,1)">Remove tier {{ index + 1 }}</button>
              </div>
              <p v-if="!tiers.length">This change clears existing quantity prices.</p>
              <button type="button" @click="tiers.push({units:'',price:''})">Add price tier</button>
            </div>
          </template>
          <label>Reason<textarea v-model="reason" required></textarea></label>
          <p v-if="feedback" class="warning" role="alert">{{ feedback }}</p>
          <p v-if="confirm" role="status">Confirm “{{ names[operation] }}” for {{ preview.offer.itemNumber }} in the simulated store.</p>
          <button type="submit" class="primary" :disabled="!enabled">{{ confirm ? 'Confirm listing request' : 'Review listing request' }}</button>
        </template>
      </form>
      <p v-else>No listing change is eligible with this evidence.</p>
    </div>
  </section>
</template>

<style scoped>
.body { padding: 12px 17px; display: grid; gap: 10px; overflow-wrap: anywhere }
.body p { margin: 0 }
form, label { display: grid; gap: 6px }
form { gap: 12px; max-width: 44rem }
.fields { display: grid; grid-template-columns: repeat(auto-fit,minmax(min(100%,12rem),1fr)); gap: 10px }
select, input, textarea { width: 100%; min-width: 0 }
.inline { display: flex; align-items: center; gap: 8px }
.inline input { width: auto }
button { justify-self: start }
</style>
