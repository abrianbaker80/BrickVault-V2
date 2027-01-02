<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { ApiFailure, ContractFailure, explain, readFinishedComparison, type readFinishedDrafts, type StockPage } from './api'
import { money } from './receiving'
import { time } from './presentation'
import { contentKey, contentLabel } from './setContents'
import InventoryOrders from './InventoryOrders.vue'
import FinishedOwnershipForm from './FinishedOwnershipForm.vue'
import type { FinishedOwnershipHistory, TransferControls } from './api'

type Position = NonNullable<StockPage['finished']>['rows'][number]
type Comparison = Awaited<ReturnType<typeof readFinishedComparison>>
const props = defineProps<{ position: Position; draft: NonNullable<Position['draft']>; workspaceId: string;
  history: Awaited<ReturnType<typeof readFinishedDrafts>>; verified: boolean; controls: TransferControls; ownership?: FinishedOwnershipHistory }>()
const emit = defineEmits<{ failure: [unknown]; refresh: [] }>()
const opened = ref(false), entered = ref(''), selected = ref(''), attempt = ref(0), input = ref<HTMLInputElement>()
const validId = computed(() => /^[1-9]\d{0,18}$/.test(entered.value) && BigInt(entered.value) <= 9223372036854775807n)
const result = shallowRef<Comparison>(), loading = ref(false), error = ref(''), conflict = ref(false)
const item = computed(() => props.position.catalog)
const observation = computed(() => result.value?.attempt?.scopes.find(scope => scope.scope === result.value?.lot?.scope)?.observedAt)
const issues: Record<Comparison['issues'][number], string> = {
  no_sweep: 'No simulator inventory read has been recorded.',
  incomplete_sweep: 'The latest inventory read did not complete both scopes.',
  sweep_predates_item: 'Read simulator inventory again. The last read predates a change to the draft, listing link, stock or inspection.',
  lot_not_observed: 'This inventory ID was absent from the latest complete read.',
  opening_stock_listing: 'This inventory ID belongs to opening stock, even if the original bin is empty.',
  lot_already_bound: 'An active ownership record already exists for this inventory ID.',
  lot_has_other_owner: 'Another offer has recorded ownership history for this inventory ID.',
  offer_already_bound: 'This offer already has a simulator listing link.',
  buyer_review_required: 'Review the outstanding buyer evidence before changing listing ownership.',
  catalog_identity_mismatch: 'The observed catalog identity differs from the local draft.',
  set_contents_unverified: 'The observed listing does not verify the original box or printed instructions.',
  description_review_required: 'Review the listing’s buyer-visible description.',
  stockroom_only: 'The observed listing is in the stockroom.',
  quantity_mismatch: 'The observed quantity differs from the one finished unit.',
  price_currency_unverified: 'The draft currency cannot be compared with the simulator’s USD price.',
  observed_price_unknown: 'No listing price was recorded.',
  unit_price_mismatch: 'The observed unit price differs from the draft price.'
}
function age(value: string, asOf: string) {
  const minutes = Math.floor((Date.parse(asOf) - Date.parse(value)) / 60000)
  if (minutes < 0) return 'after the comparison time'
  if (minutes === 0) return 'less than a minute earlier'
  if (minutes < 60) return minutes + (minutes === 1 ? ' minute earlier' : ' minutes earlier')
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return hours + (hours === 1 ? ' hour earlier' : ' hours earlier')
  const days = Math.floor(hours / 24)
  return days + (days === 1 ? ' day earlier' : ' days earlier')
}
function description(value: string) {
  if (!value) return 'None recorded'
  return /^[\p{White_Space}\p{Cf}]+$/u.test(value) ? 'Only spaces or invisible characters recorded' : value
}
function observedCompleteness(value: string | null) {
  if (value === 'C') return 'Complete (C)'
  if (value === 'B') return 'Incomplete (B)'
  return value ?? 'Unspecified'
}
async function toggle() {
  opened.value = !opened.value
  selected.value = ''
  const latest = props.ownership?.rows[0]?.command
  entered.value = opened.value && latest?.action === 'bind' ? latest.inventoryId : ''
  if (opened.value) { await nextTick(); input.value?.focus() }
}
function compare() {
  if (!props.verified || !validId.value) return
  selected.value = entered.value
  attempt.value++
}
watch(entered, () => { selected.value = '' }, { flush: 'sync' })
watch([selected, attempt, () => props.verified, () => props.history], async ([inventoryId, , verified], _, cleanup) => {
  let current = true
  cleanup(() => { current = false })
  result.value = undefined
  error.value = ''
  conflict.value = loading.value = false
  if (!opened.value || !inventoryId || !verified) return
  loading.value = true
  const { position, draft, history } = props
  try {
    const value = await readFinishedComparison(props.workspaceId, position.positionId, draft.offerId, inventoryId)
    if (!current) return
    if (value.projectId !== position.projectId || value.locationId !== position.locationId ||
        value.stockRevision !== history.revision || value.inspectionVersion !== history.inspectionVersion ||
        value.draftVersion !== draft.version || value.catalogId !== position.catalog.id ||
        value.catalogRevision !== position.catalog.revision || contentKey(value.setContents) !== contentKey(position.setContents) ||
        value.currency !== draft.currency || value.unitPriceMinor !== draft.unitPriceMinor) throw new ContractFailure()
    result.value = value
  } catch (problem) {
    if (!current) return
    if (problem instanceof ApiFailure && problem.status === 409) {
      conflict.value = true
      error.value = 'The draft changed. Refresh the finished item before comparing again.'
    } else { error.value = explain(problem); emit('failure', problem) }
  } finally { if (current) loading.value = false }
})
</script>

<template>
  <section class="comparison" aria-label="Stored simulator comparison">
    <button type="button" :aria-expanded="opened" :disabled="!verified && !opened" @click="toggle">
      {{ opened ? 'Close lot comparison' : 'Compare a simulator lot' }}
    </button>
    <template v-if="opened">
      <form @submit.prevent="compare">
        <label>Simulator inventory ID<input ref="input" v-model="entered" inputmode="numeric" autocomplete="off"
          required pattern="[1-9][0-9]{0,18}" /></label>
        <button type="submit" :disabled="!verified || !validId || loading || conflict">Compare stored lot</button>
      </form>
      <p>Uses stored BrickLink simulator observations. Comparing cannot link a listing, publish it or reserve stock. <a href="#observations">View inventory observations</a></p>
      <p v-if="entered && !validId">Enter a positive inventory ID up to 9223372036854775807 without leading zeros.</p>
      <p v-if="loading" role="status">Reading the stored comparison…</p>
      <p v-if="error" role="alert">{{ error }} <button v-if="conflict" type="button" @click="emit('refresh')">Refresh finished item</button></p>
      <div v-if="result && verified && selected === entered" class="evidence" aria-live="polite">
        <h4>Local finished draft</h4>
        <p>{{ item.name }} · {{ item.itemType }} {{ item.itemNumber }}<template v-if="item.variant"> · Variant {{ item.variant }}</template></p>
        <p>Condition {{ item.condition }} · Completeness {{ item.completeness }} · Color {{ item.colorId ?? item.colorState }}</p>
        <p>1 unit · {{ money(draft.unitPriceMinor, draft.currency) }} · <template v-if="position.buyer?.toteCode"><template v-if="position.buyer.parcelLabel">Parcel {{ position.buyer.parcelLabel }} / source tote </template><template v-else>Tote </template>{{ position.buyer.toteCode }} · Source bin </template>{{ position.binCode }} · {{ position.projectName }}</p>
        <p v-if="position.setContents">{{ contentLabel(position.setContents) }}</p>
        <p v-if="ownership?.rows[0]?.command.action === 'bind'">Description at linking · <span class="description">{{ description(ownership.rows[0].command.description) }}</span></p>
        <p v-else>Buyer-visible description · Unrecorded on this draft</p>
        <h4>Simulator inventory {{ result.inventoryId }}</h4>
        <p v-if="result.attempt">Latest read · {{ result.attempt.status }} · Started {{ time(result.attempt.startedAt) }}
          ({{ age(result.attempt.startedAt, result.asOf) }})</p>
        <template v-if="result.lot">
          <p>{{ result.lot.itemType }} {{ result.lot.itemNumber }} · {{ result.lot.scope === 'Y' ? 'Public (Y)' : 'Stockroom A (S)' }}</p>
          <p>Condition {{ result.lot.condition === 'N' ? 'New (N)' : 'Used (U)' }} · Completeness {{ observedCompleteness(result.lot.completeness) }} · Color {{ result.lot.colorId }}</p>
          <p>Quantity {{ result.lot.quantity }} · Unit price {{ result.lot.unitPrice ? 'USD ' + result.lot.unitPrice : 'Unrecorded' }}</p>
          <p>Buyer-visible description · <span class="description">{{ description(result.lot.description) }}</span></p>
          <p v-if="observation">Scope observed {{ time(observation) }} ({{ age(observation, result.asOf) }})</p>
        </template>
        <p v-if="item.itemType === 'set' && result.lot">Box and instructions require separate physical confirmation.</p>
        <ul v-if="result.issues.length" aria-label="Comparison findings"><li v-for="issue in result.issues" :key="issue">{{ issues[issue] }}</li></ul>
        <p v-else>No differences were flagged in the compared fields.</p>
        <template v-if="result.owners.length">
          <h4>Recorded ownership history</h4>
          <ul><li v-for="owner in result.owners" :key="owner.offerId + owner.effectiveAt">
            Offer {{ owner.offerId }} · From {{ time(owner.effectiveAt) }} · {{ owner.retiredAt ? 'Retired ' + time(owner.retiredAt) : 'Active binding' }}
          </li></ul>
        </template>
        <p>Comparison as of {{ time(result.asOf) }}.</p>
      </div>
      <FinishedOwnershipForm v-if="!position.buyer && history.ownershipSupported && ownership && selected && selected === entered" :key="selected"
        :position="position" :ownership="ownership" :comparison="verified ? result : undefined" :controls="controls"
        @refresh="emit('refresh')" />
      <InventoryOrders v-if="history.inventoryOrdersSupported && selected && selected === entered" :key="selected" :workspace-id="workspaceId"
        :inventory-id="selected" :comparison="verified ? result : undefined" @failure="emit('failure', $event)" />
    </template>
  </section>
</template>

<style scoped>
.comparison, .evidence, label { display: grid; gap: .4rem; min-width: 0 }
.description { white-space: pre-wrap; unicode-bidi: isolate }
.evidence { border-inline-start: .2rem solid var(--line); padding-inline-start: .7rem; overflow-wrap: anywhere }
form { display: flex; flex-wrap: wrap; align-items: end; gap: .55rem }
button { justify-self: start }
input { width: 13rem; max-width: 100% }
h4, p, ul { margin: 0 }
ul { padding-inline-start: 1.2rem }
h4:not(:first-child) { margin-top: .35rem }
</style>
