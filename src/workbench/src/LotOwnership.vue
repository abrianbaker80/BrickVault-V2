<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { api, explain, type Catalog, type LotOwnershipPage, type OwnershipCommand, type ReceivingWorkspace } from './api'
import LotBindingDetails from './LotBindingDetails.vue'
import LotOwnershipBacking from './LotOwnershipBacking.vue'
import { ownershipReason } from './lotOwnership'
import { time } from './presentation'
import { recordedOfferPrice } from './receiving'
import { contentKey, contentLabel, recordedContents, type Presence } from './setContents'

const props = defineProps<{
  workspaceId: string; sweepId: string; lotId: string; catalog: Catalog[]; refreshKey: number; enabled: boolean
  dispatch: (command: OwnershipCommand) => Promise<unknown>
}>()
const emit = defineEmits<{ failure: [unknown] }>()
const page = shallowRef<LotOwnershipPage>()
const receiving = shallowRef<ReceivingWorkspace>()
const loading = ref(false)
const stockLoading = ref(false)
const error = ref('')
const stockError = ref('')
const offerId = ref('')
const comparedOfferId = ref('')
const refresh = ref(0)
const note = ref('')
const box = ref<Presence>('')
const manual = ref<Presence>('')
const retiring = ref(false)
const retiringReason = ref('')
const sending = ref(false)
const comparisonHeading = ref<HTMLElement>()
const retirementHeadings = ref<HTMLElement[]>([])
const retirementButtons = ref<HTMLButtonElement[]>([])
const historyHeading = ref<HTMLElement>()
const evidenceTitle = 'Dated lot observation'
const selectionTitle = 'Select a local offer'
const comparisonTitle = 'Compare lot and local offer'
const historyTitle = 'Binding history'

const lot = computed(() => page.value?.sweepId === props.sweepId ? page.value.lot : null)
const comparison = computed(() => lot.value && comparedOfferId.value === offerId.value ? page.value?.offer : null)
const current = computed(() => page.value?.bindings.find(row => !row.retiredAt))
const simulatorItemTypes = new Map([
  ['part', 'PART'], ['set', 'SET'], ['minifigure', 'MINIFIG'], ['book', 'BOOK'], ['gear', 'GEAR'],
  ['instruction', 'INSTRUCTION'], ['original-box', 'ORIGINAL_BOX'], ['catalog', 'CATALOG']
])
const choices = computed(() => {
  const item = lot.value
  if (!item || !receiving.value?.complete) return []
  const catalog = new Map(props.catalog.map(row => [row.id, row]))
  return receiving.value.purchases.flatMap(purchase => purchase.offers.flatMap(offer => {
    if (offer.pool && offer.pool.originPurchaseId !== purchase.id) return []
    const row = catalog.get(offer.catalogId)
    if (!row || row.itemNumber !== item.itemNumber || simulatorItemTypes.get(row.itemType) !== item.itemType.toUpperCase() ||
        row.condition !== (item.condition === 'N' ? 'new' : 'used')) return []
    const contents = row.itemType === 'set' ? contentLabel(offer.setContents) : row.name
    return [{ id: offer.id, label: [contents, offer.buyerDescription, recordedOfferPrice(offer), purchase.reference, offer.id].filter(Boolean).join(' · ') }]
  }))
})
const set = computed(() => lot.value?.itemType.toUpperCase() === 'SET')
const terms = computed(() => set.value ? recordedContents(box.value, manual.value) : null)
const mismatch = computed(() => Boolean(terms.value && contentKey(terms.value) !== contentKey(comparison.value?.setContents)))
const writable = computed(() => props.enabled && !loading.value && !sending.value && !error.value)
const canBind = computed(() => writable.value && !!comparison.value && !!page.value?.selectionToken &&
  !page.value.reasons.length && terms.value !== undefined && !mismatch.value && !!note.value.trim())

function clearConfirmation() {
  note.value = ''
  box.value = ''
  manual.value = ''
}

watch(() => props.refreshKey, () => {
  clearConfirmation()
  retiring.value = false
})
watch([comparedOfferId, () => props.refreshKey, refresh], async ([id], prior, onCleanup) => {
  let active = true
  onCleanup(() => { active = false })
  loading.value = true
  error.value = ''
  try {
    const result = await api.lotOwnership(props.workspaceId, props.lotId, id || undefined)
    if (!active) return
    page.value = result
    loading.value = false
    if (id && id !== prior?.[0]) {
      await nextTick()
      comparisonHeading.value?.focus()
    }
  } catch (reason) {
    if (!active) return
    error.value = 'Could not read lot ownership. ' + explain(reason)
    emit('failure', reason)
  } finally {
    if (active) loading.value = false
  }
}, { immediate: true })

watch([() => Boolean(lot.value) && !current.value, () => props.refreshKey], async ([needed], _, onCleanup) => {
  let active = true
  onCleanup(() => { active = false })
  if (!needed) { stockLoading.value = false; receiving.value = undefined; return }
  stockLoading.value = true
  stockError.value = ''
  try {
    const result = await api.receiving()
    if (!active) return
    receiving.value = result
    if (!result.complete) stockError.value = 'Receiving returned a partial offer list. Refresh before comparing an offer.'
  } catch (reason) {
    if (!active) return
    receiving.value = undefined
    stockError.value = 'Could not read local offers. Refresh to try again.'
    emit('failure', reason)
  } finally {
    if (active) stockLoading.value = false
  }
}, { immediate: true })

function compare() {
  if (!offerId.value) return
  clearConfirmation()
  comparedOfferId.value = offerId.value
}

async function record(command: OwnershipCommand) {
  sending.value = true
  try {
    const saved = await props.dispatch(command)
    clearConfirmation()
    retiring.value = false
    if (!saved) refresh.value++
  } finally {
    sending.value = false
    await nextTick()
    historyHeading.value?.focus()
  }
}
function bind() {
  const token = page.value?.selectionToken
  if (!canBind.value || !token || terms.value === undefined || !comparison.value) return
  void record({ workspaceId: props.workspaceId, kind: 'sim-lot-bind', body: {
    commandId: crypto.randomUUID(), sweepId: props.sweepId, inventoryId: props.lotId,
    offerId: comparison.value.id, selectionToken: token, setContents: terms.value, reason: note.value.trim()
  } })
}
async function beginRetirement() {
  retiringReason.value = ''
  retiring.value = true
  await nextTick()
  retirementHeadings.value[0]?.focus()
}
async function cancelRetirement() {
  retiring.value = false
  await nextTick()
  retirementButtons.value[0]?.focus()
}
function retire() {
  if (!writable.value || !current.value || !retiringReason.value.trim()) return
  void record({ workspaceId: props.workspaceId, kind: 'sim-lot-retire', body: {
    commandId: crypto.randomUUID(), bindingId: current.value.id, reason: retiringReason.value.trim()
  } })
}
</script>

<template>
  <div class="ownership">
    <a class="back" :href="'#observations/' + sweepId">Back to inventory sweep</a>
    <p v-if="loading" class="message" role="status">Reading lot ownership…</p>
    <p v-if="error" class="warning" role="alert">{{ error }}</p>
    <section v-if="lot && page?.observedAt" class="panel" :aria-label="evidenceTitle">
      <header class="panel-head"><h2>{{ evidenceTitle }}</h2><time :datetime="page.observedAt">{{ time(page.observedAt) }}</time></header>
      <div class="body">
        <p><strong>{{ lot.itemNumber }}</strong> · {{ lot.condition === 'N' ? 'New' : 'Used' }} {{ lot.itemType.toLowerCase() }}</p>
        <dl class="facts">
          <div><dt>Original inventory lot</dt><dd>{{ lot.inventoryId }}</dd></div>
          <div><dt>Store scope</dt><dd>{{ lot.scope === 'Y' ? 'Available' : 'Stockroom A' }}</dd></div>
          <div><dt>Observed quantity</dt><dd>{{ lot.quantity }}</dd></div>
          <div><dt>Observed listing price</dt><dd>{{ lot.unitPrice ? 'USD ' + lot.unitPrice : 'Unknown' }}</dd></div>
          <div><dt>Color ID</dt><dd>{{ lot.colorId }}</dd></div>
          <div v-if="lot.completeness"><dt>Completeness</dt><dd>{{ lot.completeness }}</dd></div>
          <div class="wide"><dt>Source sweep ID</dt><dd>{{ sweepId }}</dd></div>
          <div class="wide"><dt>Observed buyer-visible description</dt><dd class="description">{{ lot.description || 'No description recorded.' }}</dd></div>
        </dl>
      </div>
    </section>
    <div v-else-if="page && !loading && !error" class="message" role="status">
      <p>The latest complete evidence does not match this sweep and lot. Open the latest inventory observation to compare current terms.</p>
      <a href="#observations">View latest inventory observation</a>
    </div>
    <section v-if="lot && !current" class="panel" :aria-label="selectionTitle">
      <header class="panel-head"><h2>{{ selectionTitle }}</h2></header>
      <p v-if="stockLoading" class="empty" role="status">Reading local offers…</p>
      <p v-else-if="stockError" class="empty" role="alert">{{ stockError }}</p>
      <form v-else-if="choices.length" class="form-body" @submit.prevent="compare">
        <label>Local offer
          <select v-model="offerId" required @change="clearConfirmation">
            <option value="" disabled>Choose an offer</option>
            <option v-for="choice in choices" :key="choice.id" :value="choice.id">{{ choice.label }}</option>
          </select>
        </label>
        <button type="submit" :disabled="!offerId || loading || comparedOfferId === offerId">Compare selected offer</button>
      </form>
      <p v-else class="empty">No local offers match the observed item and condition.</p>
    </section>
    <section v-if="comparison && !current && !loading" class="panel" :aria-label="comparisonTitle">
      <header class="panel-head"><h2 ref="comparisonHeading" tabindex="-1">{{ comparisonTitle }}</h2></header>
      <div class="body">
        <div class="comparison">
          <div>
            <h3>Simulated lot {{ lotId }}</h3>
            <p class="description">{{ lot?.description || 'No buyer-visible description recorded.' }}</p>
            <p>Observed quantity {{ lot?.quantity }}</p>
            <p>Observed listing price {{ lot?.unitPrice ? 'USD ' + lot.unitPrice : 'unknown' }}</p>
          </div>
          <div>
            <h3>Selected local offer</h3>
            <p v-if="set"><strong>{{ contentLabel(comparison.setContents) }}</strong></p>
            <p v-if="comparison.buyerDescription">Recorded buyer description · {{ comparison.buyerDescription }}</p>
            <p>Local price {{ recordedOfferPrice(comparison) }} · {{ comparison.backedQuantity }} backed</p>
            <p>{{ comparison.id }}</p>
          </div>
        </div>
        <LotOwnershipBacking v-if="comparison.backing.length" :rows="comparison.backing" />
        <ul v-if="page?.reasons.length" class="warning" aria-label="Confirmation blocked">
          <li v-for="reason in page.reasons" :key="reason">{{ ownershipReason(reason) }}</li>
        </ul>
        <form v-if="page?.selectionToken && !page.reasons.length && !error" class="confirm" @submit.prevent="bind">
          <fieldset class="fields" :disabled="!writable">
            <legend>Confirm evidence for this binding</legend>
            <template v-if="set">
              <label>Original box promised to buyer
                <select v-model="box" required><option value="" disabled>Choose</option><option value="yes">Included</option><option value="no">Absent</option></select>
              </label>
              <label>Printed manual promised to buyer
                <select v-model="manual" required><option value="" disabled>Choose</option><option value="yes">Included</option><option value="no">Absent</option></select>
              </label>
            </template>
            <label class="span">Evidence for this match
              <input v-model="note" required maxlength="200" />
            </label>
          </fieldset>
          <p v-if="mismatch" class="warning" role="status">The confirmed box or manual terms differ from the local offer.</p>
          <button class="primary" type="submit" :disabled="!canBind">Confirm lot binding</button>
        </form>
      </div>
    </section>
    <div v-else-if="!current && !loading && !error && (page?.reasons.length || (lot && comparedOfferId && comparedOfferId === offerId))" role="status">
      <p v-if="comparedOfferId && comparedOfferId === offerId" class="warning">The selected offer is unavailable for comparison. Select another local offer or refresh.</p>
      <ul v-if="page?.reasons.length" class="warning" aria-label="Confirmation blocked">
        <li v-for="reason in page.reasons" :key="reason">{{ ownershipReason(reason) }}</li>
      </ul>
    </div>
    <section v-if="page" class="panel" :aria-label="historyTitle">
      <header class="panel-head"><h2 ref="historyHeading" tabindex="-1">{{ historyTitle }}</h2></header>
      <p v-if="!page.bindings.length" class="empty">This lot has no recorded bindings.</p>
      <div v-for="binding in page.bindings" :key="binding.id" class="body">
        <h3>{{ binding.retiredAt ? 'Retired binding' : 'Current binding' }}</h3>
        <LotBindingDetails :binding="binding" />
        <template v-if="binding.offer.backing.length">
          <h4>Receipt backing at confirmation</h4>
          <LotOwnershipBacking :rows="binding.offer.backing" />
        </template>
        <template v-if="!binding.retiredAt">
          <form v-if="retiring" class="confirm" @submit.prevent="retire">
            <h4 ref="retirementHeadings" tabindex="-1">Retire this binding</h4>
            <p>Retirement closes the effective date range. Earlier orders can still use its recorded evidence.</p>
            <label>Retirement reason<input v-model="retiringReason" required maxlength="200" :disabled="!writable" /></label>
            <div class="actions">
              <button type="button" :disabled="sending" @click="cancelRetirement">Cancel</button>
              <button type="submit" class="primary" :disabled="!writable || !retiringReason.trim()">Confirm retirement</button>
            </div>
          </form>
          <button v-else ref="retirementButtons" type="button" :disabled="!writable" @click="beginRetirement">Retire binding</button>
        </template>
      </div>
    </section>
  </div>
</template>

<style scoped>
.ownership { display: grid; gap: 16px; overflow-wrap: anywhere }
.back, .ownership a { color: #225737; text-underline-offset: 2px }
.back { justify-self: start; padding-block: 4px; font-size: 13px; font-weight: 620 }
.panel-head time, .facts dt { color: var(--muted); font-size: 12px }
.body { display: grid; gap: 12px; padding: 14px 17px; border-top: 1px solid var(--line) }
.facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(145px, 100%), 1fr)); gap: 8px 14px; font-size: 13px }
.wide { grid-column: 1 / -1 }
.body h3, .body h4 { margin: 0; font-size: 15px }
.comparison { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px }
.comparison div { display: grid; align-content: start; gap: 4px; padding: 10px 12px; background: var(--soft); border-radius: 6px }
.description { white-space: pre-wrap }
.warning { margin: 0 }
ul.warning { padding-left: 33px }
.confirm { display: grid; gap: 10px }
.confirm label { display: grid; gap: 5px; font-size: 13px; font-weight: 600 }
.confirm > button, .body > button, .form-body > button { justify-self: start }
.form-body select { max-width: 100% }
@media (max-width: 580px) { .comparison, .fields { grid-template-columns: minmax(0, 1fr) } }
</style>
