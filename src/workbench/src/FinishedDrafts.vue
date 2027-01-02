<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { ApiFailure, ContractFailure, explain, readFinishedDrafts, readFinishedEstimate, readFinishedOwnership, type Catalog, type FinishedDraftCommand, type FinishedOwnershipHistory, type StockPage, type TransferControls } from './api'
import FinishedOwnershipHistoryPanel from './FinishedOwnershipHistoryPanel.vue'
import ResaleShareResult from './ResaleShareResult.vue'
import FinishedDraftComparison from './FinishedDraftComparison.vue'
import { partDescription } from './buildProjects'
import { money, parseMoney } from './receiving'
import { contentLabel } from './setContents'
import { time } from './presentation'
import { useBinRegistry } from './useBinRegistry'

type Position = NonNullable<StockPage['finished']>['rows'][number]
const props = defineProps<{ position: Position; controls: TransferControls; current: boolean; catalog: Catalog[] }>()
const emit = defineEmits<{ failure: [reason: unknown]; refresh: []; lossAllowed: [position: Position, allowed: boolean] }>()
const history = shallowRef<Awaited<ReturnType<typeof readFinishedDrafts>>>()
const ownership = shallowRef<FinishedOwnershipHistory>()
const lastOwnership = computed(() => ownership.value?.rows[0])
const bound = computed(() => lastOwnership.value?.command.action === 'bind' ? lastOwnership.value : undefined)
const cursors = ref<number[]>([]), before = computed(() => cursors.value.at(-1))
const loading = ref(false), error = ref(''), saving = ref(false), rejected = ref(false), historyOpen = ref(false)
const reviewing = shallowRef<{ key: string; action: 'create' | 'withdraw'; price?: number; currency: string; offerId: string }>()
const code = ref(''), currency = ref('USD'), price = ref(''), reason = ref(''), confirmed = ref(false)
const labelInput = ref<HTMLInputElement>(), startButton = ref<HTMLButtonElement>()
const bins = useBinRegistry(() => [code.value.trim()])
const location = computed(() => bins.rows.value.get(props.position.locationId)?.location)
const active = computed(() => props.position.draft?.action === 'create' ? props.position.draft : undefined)
const catalog = computed(() => props.catalog.find(row => row.id === props.position.catalog.id))
const eligible = computed(() => bins.isActive(props.position.locationId) && catalog.value?.integrationEligible &&
  catalog.value.revision === props.position.catalog.revision && !(props.position.inspection?.current && props.position.inspection.reviewRequired) &&
  (!props.position.disposition || props.position.disposition.state === 'available'))
const key = computed(() => {
  const page = history.value, row = props.position
  if (!props.current || !page || loading.value || error.value || !bins.confirmed.value || page.positionId !== row.positionId ||
      page.locationId !== row.locationId || location.value?.code !== row.binCode ||
      page.inspectionVersion !== (row.inspection?.version ?? 0) || page.draftVersion !== (row.draft?.version ?? 0)) return
  if (!before.value && row.draft) {
    const last = page.rows[0]
    if (!last || last.action !== row.draft.action || last.offerId !== row.draft.offerId ||
        last.currency !== row.draft.currency || last.unitPriceMinor !== row.draft.unitPriceMinor) return
  }
  return JSON.stringify([row.positionId, page.revision, page.inspectionVersion, page.draftVersion, location.value.revision,
    row.catalog.revision, catalog.value?.revision, row.disposition?.state, eligible.value, ownership.value?.ownershipVersion, row.buyer?.bindingId, row.buyer?.revision])
})
watch([() => props.current, () => props.position, before] as const, async ([, , cursor], previous, cleanup) => {
  let current = true
  cleanup(() => { current = false })
  // Keep the focused history controls mounted while refreshing this page.
  // Only a successful reread can re-enable writes. The parent keys by position and workspace.
  if (cursor !== previous[2]) history.value = undefined
  error.value = ''
  loading.value = props.current
  emit('lossAllowed', props.position, false)
  if (!props.current) return
  try {
    const result = await readFinishedDrafts(props.controls.workspaceId, props.position.positionId, before.value)
    if (!current) return
    const decisions = result.ownershipSupported && result.draftVersion
      ? await readFinishedOwnership(props.controls.workspaceId, props.position.positionId) : undefined
    if (!current) return
    const latest = decisions?.rows[0]?.command
    if (latest?.action === 'bind' && (!active.value || active.value.offerId !== latest.offerId))
      throw new ContractFailure()
    history.value = result
    ownership.value = decisions
    emit('lossAllowed', props.position, !bound.value && !props.position.buyer)
  } catch (problem) {
    if (current) { error.value = explain(problem); emit('failure', problem) }
  } finally { if (current) loading.value = false }
}, { immediate: true })
const canReview = computed(() => !!key.value && !before.value && props.controls.enabled && !props.controls.pending &&
  !props.position.buyer && !bound.value && (!!active.value || eligible.value))
const estimateOffer = ref<string>(), estimateAttempt = ref(0)
const estimate = shallowRef<Awaited<ReturnType<typeof readFinishedEstimate>>>()
const estimateError = ref(''), estimating = ref(false)
const showEstimate = computed(() => history.value?.estimateSupported && !before.value && !!active.value &&
  !(props.position.inspection?.current && props.position.inspection.reviewRequired) &&
  (!props.position.disposition || props.position.disposition.state === 'available'))
const estimateKey = computed(() => showEstimate.value && eligible.value && !props.controls.pending ? key.value : undefined)
watch(() => active.value?.offerId, () => { estimateOffer.value = undefined })
watch([estimateOffer, estimateKey, history, estimateAttempt], async ([offerId, verified, page], _, cleanup) => {
  let current = true
  cleanup(() => { current = false })
  estimate.value = undefined
  estimateError.value = ''
  estimating.value = false
  const draft = active.value
  if (!verified || !page || !draft || offerId !== draft.offerId) return
  estimating.value = true
  try {
    const position = props.position
    const result = await readFinishedEstimate(props.controls.workspaceId, position.positionId, draft.offerId)
    if (!current) return
    if (result.projectId !== position.projectId || result.draftVersion !== draft.version ||
        result.stockRevision !== page.revision || result.inspectionVersion !== page.inspectionVersion ||
        result.allocation.currency !== draft.currency || result.allocation.saleMinor !== draft.unitPriceMinor)
      throw new ContractFailure()
    estimate.value = result
  } catch (problem) {
    if (!current) return
    if (problem instanceof ApiFailure && problem.status === 409) estimateError.value = 'The draft changed. Refresh the finished item to review it again.'
    else { estimateError.value = explain(problem); emit('failure', problem) }
  } finally { if (current) estimating.value = false }
})
const minor = computed(() => {
  if (reviewing.value?.action === 'withdraw') return reviewing.value.price
  if (!/^[A-Z]{3}$/.test(currency.value)) return
  try { return parseMoney(price.value, currency.value) } catch { return }
})
const canSave = computed(() => !!reviewing.value && canReview.value && reviewing.value.key === key.value &&
  !saving.value && !rejected.value && !!minor.value && confirmed.value && !!reason.value.trim() &&
  !/\p{Cc}/u.test(reason.value) && bins.matches(location.value, code.value.trim()) && !bins.pending(code.value.trim()))
watch([code, currency, price, reason], () => { confirmed.value = false }, { flush: 'sync' })

async function open() {
  if (!canReview.value || !key.value) return
  const prior = active.value
  reviewing.value = { key: key.value, action: prior ? 'withdraw' : 'create', price: prior?.unitPriceMinor,
    currency: prior?.currency ?? 'USD', offerId: prior?.offerId ?? crypto.randomUUID() }
  code.value = price.value = reason.value = ''
  currency.value = reviewing.value.currency
  confirmed.value = rejected.value = false
  await nextTick()
  labelInput.value?.focus()
}
async function close() {
  reviewing.value = undefined
  await nextTick()
  startButton.value?.focus()
}
async function submit() {
  const draft = reviewing.value, page = history.value, p = props.position
  if (!draft || !page || !canSave.value || !minor.value) return
  const body: FinishedDraftCommand = { commandId: draft.action === 'create' ? draft.offerId : crypto.randomUUID(),
    positionId: p.positionId, expectedRevision: page.revision, expectedInspectionVersion: page.inspectionVersion,
    expectedDraftVersion: page.draftVersion, action: draft.action, offerId: draft.offerId, locationId: p.locationId,
    confirmedLocationCode: code.value.trim(), catalogId: p.catalog.id, catalogRevision: p.catalog.revision,
    ...(p.setContents ? { setContents: p.setContents } : {}), currency: currency.value, unitPriceMinor: minor.value,
    reason: reason.value.trim(), confirmed: true }
  saving.value = true
  try {
    const saved = await props.controls.dispatch({ kind: 'finished-draft', workspaceId: props.controls.workspaceId, body })
    if (saved || props.controls.pending) await close()
    else rejected.value = true
  } finally { saving.value = false }
}
const labels = { create: 'Draft backed', withdraw: 'Backing withdrawn', loss: 'Backing reduced on loss' } as const
</script>

<template>
  <section aria-label="Finished item draft" class="draft-panel">
    <h3>Draft offer</h3>
    <p v-if="loading" role="status">Checking draft backing…</p>
    <p v-if="error" role="alert">{{ error }} <span v-if="history">Showing the last verified history.</span> <button type="button" @click="emit('refresh')">Refresh draft</button></p>
    <p v-if="active">{{ position.buyer ? 'Buyer-reserved unit' : position.inspection?.current && position.inspection.reviewRequired ? 'Backing suspended for review' : 'One unit backs this draft' }} ·
      {{ money(active.unitPriceMinor, active.currency) }} · Offer {{ active.offerId }}</p>
    <p v-if="bound"><strong>Linked simulator inventory {{ bound.command.inventoryId }}</strong> ·
      <template v-if="position.inspection?.current && position.inspection.reviewRequired">
        Keep this listing linked during review.
        <template v-if="position.inspection.assessment === 'missing'">When you find the unit, check its identity and contents in the recorded bin. Close the review only after a matching inspection.</template>
        <template v-else>Verify the item and close the inspection before changing its listing.</template>
      </template>
      <template v-else-if="!position.buyer">Retire the link after a verified stockroom read before withdrawing backing or posting a loss.</template>
      <template v-if="position.buyer"> The reservation stays with <a :href="'#fulfillment/' + position.buyer.orderId + '/custody'">the buyer’s order</a>.</template></p>
    <FinishedOwnershipHistoryPanel v-if="ownership?.ownershipVersion" :latest="ownership" :workspace-id="controls.workspaceId"
      :current="current && !loading && !error" @failure="emit('failure', $event)" />
    <section v-if="showEstimate && active" aria-label="Draft price estimate">
      <button type="button" :aria-expanded="estimateOffer === active.offerId" :disabled="!estimateKey && !estimateOffer"
        @click="estimateOffer = estimateOffer === active.offerId ? undefined : active.offerId">
        {{ estimateOffer === active.offerId ? 'Hide purchase shares' : 'Estimate purchase shares' }}
      </button>
      <template v-if="estimateOffer === active.offerId">
        <p>Estimated shares of this draft price use the consumed materials and their allocated invoice charges. No sale or profit is recorded.</p>
        <p v-if="estimating" role="status">Checking material costs…</p>
        <p v-if="estimateError" role="alert">{{ estimateError }}</p>
        <ResaleShareResult v-if="estimate && estimateKey" :result="estimate.allocation" :opening-materials="estimate.openingMaterials" draft />
        <button v-if="estimate || estimateError" type="button" :disabled="!estimateKey" @click="estimateError ? emit('refresh') : estimateAttempt++">Refresh estimate</button>
      </template>
    </section>
    <FinishedDraftComparison v-if="history?.comparisonSupported && !before && active &&
        !(position.inspection?.current && position.inspection.reviewRequired) &&
        (!position.disposition || position.disposition.state === 'available')" :key="active.offerId"
      :position="position" :draft="active" :history="history" :workspace-id="controls.workspaceId" :controls="controls" :ownership="ownership"
      :verified="!!key && (!!eligible || (!!bound && bins.isActive(position.locationId))) && !controls.pending" @failure="emit('failure', $event)" @refresh="emit('refresh')" />
    <button v-if="!reviewing" ref="startButton" type="button" :disabled="!canReview" @click="open">
      {{ active ? 'Withdraw draft backing' : 'Create draft offer' }}
    </button>
    <form v-if="reviewing" @submit.prevent="submit">
      <strong>{{ position.catalog.itemNumber }} · {{ position.catalog.name }}</strong>
      <p>{{ partDescription(position.catalog) }} · Catalog revision {{ position.catalog.revision }}</p>
      <p v-if="position.setContents">{{ contentLabel(position.setContents) }}</p>
      <p>{{ reviewing.action === 'create' ? 'Reserve this one finished item for an unpublished draft.' : 'Release the unit from this draft offer.' }}</p>
      <p v-if="rejected || (!loading && current && reviewing.key !== key)" role="alert">The records changed. Cancel and refresh this item before confirming.</p>
      <fieldset :disabled="saving || rejected || controls.pending">
        <label>Confirm draft bin label · {{ position.binCode }}<input ref="labelInput" v-model="code" required maxlength="48" autocomplete="off" /></label>
        <template v-if="reviewing.action === 'create'">
          <label>Selling currency<input v-model="currency" required maxlength="3" pattern="[A-Z]{3}" /></label>
          <label>Unit price ({{ currency }})<input v-model="price" required inputmode="decimal" maxlength="24" /></label>
          <small v-if="price && !minor">Enter a positive price in the currency’s minor-unit precision.</small>
        </template>
        <label>Draft reason<input v-model="reason" required maxlength="240" /></label>
        <label><input v-model="confirmed" type="checkbox" required /> I confirm the item, contents and draft terms</label>
      </fieldset>
      <div><button type="button" :disabled="saving" @click="close">Cancel</button>
        <button type="submit" :disabled="!canSave">{{ reviewing.action === 'create' ? 'Confirm draft offer' : 'Confirm withdrawal' }}</button></div>
    </form>
    <details v-if="history?.draftVersion" :aria-busy="loading" :open="historyOpen" @toggle="historyOpen = ($event.target as HTMLDetailsElement).open"><summary>Draft offer history</summary>
      <ul><li v-for="entry in history.rows" :key="entry.commandId">
        <strong>{{ labels[entry.action] }} · Version {{ entry.version }}</strong>
        <span>{{ money(entry.unitPriceMinor, entry.currency) }} · {{ entry.locationCode }} · {{ time(entry.recordedAt) }}</span>
        <span v-if="entry.setContents">{{ contentLabel(entry.setContents) }}</span>
        <span>{{ entry.reason }}</span><small>Offer {{ entry.offerId }} · Receipt {{ entry.correlationId }}</small>
      </li></ul>
      <button v-if="before" type="button" :disabled="!!reviewing" @click="cursors.pop()">Newer draft entries</button>
      <button v-if="history.nextBefore" type="button" :disabled="!!reviewing" @click="cursors.push(history.nextBefore!)">Older draft entries</button>
    </details>
  </section>
</template>

<style scoped>
.draft-panel, fieldset, form, li { display: grid; gap: .55rem; min-width: 0 }
.draft-panel { border-top: 1px solid var(--line); padding-block: .7rem; overflow-wrap: anywhere }
h3, p { margin: 0 }
button { justify-self: start }
input:not([type=checkbox]) { display: block; max-width: 100% }
ul { padding-inline-start: 1.1rem }
</style>
