<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { api, ApiFailure, type InventoryReconciliationCommand, type InventoryReconciliationDetail, type InventoryReconciliationPage } from './api'
import { label, requestReasons, time } from './presentation'

const props = defineProps<{ workspaceId: string; requestId?: string; csrf: string; connected: boolean; refreshKey: number }>()
const emit = defineEmits<{ failure: [unknown] }>()
const scopeNames = { Y: 'Available', S: 'Stockroom A', B: 'Stockroom B', C: 'Stockroom C', N: 'Unavailable', R: 'Reserved' }
const base = '#observations/reconciliation'
const history = ref<InventoryReconciliationPage>()
const historyError = ref('')
const historyCursors = ref<string[]>([])
const historyCursor = computed(() => historyCursors.value.at(-1) || '')
const historyHeading = ref<HTMLElement>()
const detail = ref<InventoryReconciliationDetail>()
const detailHeading = ref<HTMLElement>()
const detailError = ref('')
const lotCursors = ref<string[]>([])
const lotCursor = computed(() => lotCursors.value.at(-1) || '')
const selected = computed(() => props.requestId || history.value?.latestComplete?.id || history.value?.attempts[0]?.id)
const attempt = computed(() => detail.value?.attempt)
const target = ref('')
const invalidTarget = ref(false)
const command = ref<InventoryReconciliationCommand>()
const sending = ref(false)
const submitError = ref('')
const revision = ref(0)
const checkingHistory = ref(false)
const checkingDetail = ref(false)
const pending = computed(() => attempt.value?.status === 'queued' || attempt.value?.status === 'running')
const connectionError = computed(() => !props.connected || !!historyError.value)
const canSubmit = computed(() => !connectionError.value && history.value?.collectorStatus === 'enabled' && !sending.value)
const targetLabel = computed(() => {
  switch (attempt.value?.targetStatus) {
    case 'observed': return 'Lot observed'
    case 'missing': return 'Lot missing from the simulator'
    case 'unknown': return 'Lot presence unknown'
    default: return ''
  }
})
const reasons: Record<string, string> = {
  duplicate_inventory_identity: 'The simulator returned a duplicate inventory ID.',
  target_ambiguous: 'The simulator returned multiple candidates for this lot.',
  target_identity_mismatch: 'The response identified a different lot.',
  target_unavailable: 'The requested lot could not be checked.',
  'invalid-response': 'The simulator response could not be verified.',
  interrupted: 'The collector stopped before it could finish.',
}
function explain(reason: string) {
  return reasons[reason] || (Object.hasOwn(requestReasons, reason) ?
    requestReasons[reason as keyof typeof requestReasons] : 'The simulator read could not be verified.')
}

watch([historyCursor, () => props.refreshKey, revision, () => props.connected], async ([before, , , connected], prior, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  if (before !== prior?.[0]) history.value = undefined
  if (!connected) { checkingHistory.value = false; return }
  checkingHistory.value = true
  try {
    const page = await api.inventoryReconciliations(props.workspaceId, before)
    if (current) { history.value = page; historyError.value = '' }
  } catch (error) {
    if (current) { historyError.value = 'Request history could not be verified. Refresh to try again.'; emit('failure', error) }
  } finally {
    if (current) checkingHistory.value = false
  }
}, { immediate: true })

watch(selected, () => { lotCursors.value = [] }, { flush: 'sync' })
watch([selected, lotCursor, () => props.refreshKey, revision, () => props.connected], async ([id, after, , , connected], prior, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  if (id !== prior?.[0] || after !== prior?.[1]) { detail.value = undefined; detailError.value = '' }
  if (!id || !connected) { checkingDetail.value = false; return }
  checkingDetail.value = true
  try {
    const result = await api.inventoryReconciliation(props.workspaceId, id, after)
    if (current) { detail.value = result; detailError.value = '' }
  } catch (error) {
    if (current) {
      detailError.value = error instanceof ApiFailure && error.status === 404 ?
        'This reconciliation could not be found.' : 'This reconciliation could not be verified. Refresh to try again.'
      emit('failure', error)
    }
  } finally {
    if (current) checkingDetail.value = false
  }
}, { immediate: true })

watch([historyCursor, lotCursor], async ([before], prior) => {
  await nextTick()
  if (before !== prior[0]) historyHeading.value?.focus()
  else detailHeading.value?.focus()
})
let poll: number | undefined
onMounted(() => {
  poll = window.setInterval(() => {
    if (props.connected && !checkingHistory.value && !checkingDetail.value && !sending.value &&
        (pending.value || history.value?.attempts.some(row => row.status === 'queued' || row.status === 'running'))) revision.value++
  }, 2000)
})
onUnmounted(() => window.clearInterval(poll))

function requestLabel(inventoryId: string | null) {
  return inventoryId === null ? 'All scopes' : 'Lot ' + inventoryId
}
function positiveLot(id: string) {
  return /^[1-9][0-9]{0,18}$/.test(id) && BigInt(id) <= 9223372036854775807n
}
async function request(inventoryId: string | null, retry = false) {
  if (!canSubmit.value || (!retry && command.value)) return
  invalidTarget.value = inventoryId !== null && !positiveLot(inventoryId)
  if (invalidTarget.value) return
  const input = command.value ?? { commandId: crypto.randomUUID(), inventoryId }
  command.value = input
  sending.value = true
  submitError.value = ''
  try {
    const result = await api.requestInventoryReconciliation(props.workspaceId, props.csrf, input)
    command.value = undefined
    historyCursors.value = []
    revision.value++
    window.location.hash = base + '/' + result.id
  } catch (error) {
    emit('failure', error)
    if (error instanceof ApiFailure && error.status >= 400 && error.status < 500 && error.status !== 408) {
      command.value = undefined
      submitError.value = error.status === 409 ? 'The request could not be queued. Refresh to check current requests.' :
        'The service rejected the request. Refresh before trying again.'
    } else {
      submitError.value = 'The request could not be confirmed. Retry this request to check whether it was queued.'
    }
  } finally {
    sending.value = false
  }
}
</script>

<template>
  <div class="reconciliation">
    <a href="#observations">Back to BrickLink inventory</a>
    <section class="panel" aria-label="Read simulator inventory">
      <header class="panel-head"><h2>Read simulator inventory</h2></header>
      <p v-if="connectionError" class="warning" role="status">Request submission is unavailable. Reconnect and refresh.</p>
      <p v-else-if="history?.collectorStatus === 'disabled'" class="message" role="status">The simulator inventory collector is disabled.</p>
      <p v-else-if="history?.collectorStatus === 'invalid'" class="warning" role="status">The simulator inventory collector has invalid settings.</p>
      <div class="request-actions">
        <button type="button" :disabled="!canSubmit || !!command" @click="request(null)">Request all scopes</button>
        <form class="target-form" @submit.prevent="request(target)">
          <label for="sim-recon-lot">Simulator inventory ID</label>
          <div>
            <input id="sim-recon-lot" v-model.trim="target" type="text" inputmode="numeric" maxlength="19"
              :disabled="!canSubmit || !!command" :aria-invalid="invalidTarget ? 'true' : undefined"
              :aria-describedby="invalidTarget ? 'invalid-sim-recon-lot' : undefined" @input="invalidTarget = false" />
            <button type="submit" :disabled="!canSubmit || !!command">Check lot</button>
          </div>
          <p v-if="invalidTarget" id="invalid-sim-recon-lot" class="warning" role="alert">Enter a valid positive simulator inventory ID.</p>
        </form>
      </div>
      <p v-if="sending" class="message" role="status">Sending request…</p>
      <div v-if="submitError" class="warning" role="alert">
        {{ submitError }}
        <button v-if="command" type="button" :disabled="!canSubmit" @click="request(command.inventoryId ?? null, true)">Retry {{ requestLabel(command.inventoryId ?? null) }}</button>
      </div>
    </section>

    <div class="read-layout">
      <section class="panel" :aria-label="requestId ? 'Selected request' : 'Inventory read'">
        <header class="panel-head">
          <h2 ref="detailHeading" tabindex="-1">{{ requestId ? 'Selected request' : 'Inventory read' }}</h2>
          <a v-if="history?.latestComplete && history.latestComplete.id !== selected"
            :href="base + '/' + history.latestComplete.id">Latest complete all-scope read</a>
        </header>
        <p v-if="detailError" class="warning" role="alert">{{ detailError }}</p>
        <p v-if="!detail && !detailError" class="empty" role="status">{{ selected ? 'Loading inventory read…' : 'No inventory reads recorded.' }}</p>
        <template v-if="detail && attempt">
          <div class="attempt-header">
            <strong role="status">{{ requestLabel(attempt.inventoryId) }} · {{ label(attempt.status) }}</strong>
            <span>Requested <time :datetime="attempt.requestedAt">{{ time(attempt.requestedAt) }}</time></span>
            <span v-if="attempt.finishedAt">Finished <time :datetime="attempt.finishedAt">{{ time(attempt.finishedAt) }}</time></span>
          </div>
          <p v-if="targetLabel" class="message">{{ targetLabel }}.</p>
          <p v-if="attempt.reason" class="warning">{{ explain(attempt.reason) }}
            <span v-if="attempt.nextEligibleAt">Next eligible read <time :datetime="attempt.nextEligibleAt">{{ time(attempt.nextEligibleAt) }}</time>.</span>
          </p>
          <dl class="scopes" aria-label="Inventory scope totals">
            <div v-for="scope in detail.scopes" :key="scope.scope">
              <dt>{{ scopeNames[scope.scope] }}</dt>
              <dd v-if="scope.quantity === null">Quantity unknown</dd>
              <dd v-else>{{ scope.quantity }} {{ scope.quantity === 1 ? 'unit' : 'units' }} · {{ scope.lotCount }} {{ scope.lotCount === 1 ? 'lot' : 'lots' }}</dd>
            </div>
          </dl>
          <h3 class="observed-heading">Observed lots</h3>
          <ul v-if="detail.lots.length" class="lots" aria-label="Observed lots">
            <li v-for="lot in detail.lots" :key="lot.inventoryId">
              <div class="lot-heading">
                <strong>Lot {{ lot.inventoryId }} · {{ lot.itemNumber }}</strong>
                <span>{{ scopeNames[lot.scope] }} · {{ lot.quantity }} {{ lot.quantity === 1 ? 'unit' : 'units' }}</span>
              </div>
              <p>{{ lot.condition === 'N' ? 'New' : 'Used' }} {{ lot.itemType.toLowerCase() }} · USD {{ (lot.unitPriceMinor / 100).toFixed(2) }}</p>
              <p class="description">{{ lot.description || 'No buyer-visible description recorded.' }}</p>
              <p v-if="lot.setContents">Box {{ lot.setContents.includesBox ? 'included' : 'absent' }} · Instructions {{ lot.setContents.includesInstructions ? 'included' : 'absent' }}</p>
              <p v-if="lot.offerId">Local offer {{ lot.offerId }}</p>
            </li>
          </ul>
          <p v-else class="empty">{{ attempt.status === 'complete' && attempt.inventoryId === null ? 'No lots in the complete read.' : 'No lot details recorded.' }}</p>
          <div v-if="lotCursor || detail.nextAfter" class="pagination" aria-label="Observed lot pages">
            <button v-if="lotCursor" type="button" @click="lotCursors.pop()">Previous lots</button>
            <button v-if="detail.nextAfter" type="button" :disabled="connectionError" @click="lotCursors.push(detail.nextAfter)">Next lots</button>
          </div>
        </template>
      </section>

      <section class="panel" aria-label="Request history">
        <header class="panel-head"><h2 ref="historyHeading" tabindex="-1">Request history</h2></header>
        <p v-if="historyError" class="warning" role="alert">{{ historyError }}</p>
        <ul v-if="history?.attempts.length" class="history">
          <li v-for="row in history.attempts" :key="row.id">
            <a :href="base + '/' + row.id" :aria-current="selected === row.id ? 'true' : undefined">
              <strong>{{ requestLabel(row.inventoryId) }} · {{ label(row.status) }}</strong>
              <time :datetime="row.requestedAt">{{ time(row.requestedAt) }}</time>
            </a>
          </li>
        </ul>
        <p v-else-if="!historyError" class="empty" role="status">{{ checkingHistory ? 'Loading requests…' : 'No requests on this page.' }}</p>
        <div v-if="historyCursor || history?.nextBefore" class="pagination" aria-label="Request history pages">
          <button v-if="historyCursor" type="button" @click="historyCursors.pop()">Newer requests</button>
          <button v-if="history?.nextBefore" type="button" :disabled="connectionError" @click="historyCursors.push(history.nextBefore)">Older requests</button>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.reconciliation { display: grid; gap: 14px; overflow-wrap: anywhere }
.reconciliation a { color: #295844; text-underline-offset: 2px }
.read-layout { display: grid; grid-template-columns: minmax(0, 2fr) minmax(230px, 1fr); gap: 16px; align-items: start }
.request-actions, .attempt-header, .pagination { display: flex; flex-wrap: wrap; align-items: center; gap: 10px 16px; padding: 12px 17px }
.request-actions { align-items: end }
.target-form { display: grid; gap: 6px }
.target-form > div { display: flex; flex-wrap: wrap; gap: 8px }
.target-form input { width: min(13rem, 100%); min-width: 0 }
.attempt-header span, .history time { color: var(--muted); font-size: 13px }
.scopes { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin: 0 17px 16px }
.scopes div { padding: 10px 12px; border-left: 3px solid var(--line); background: var(--soft) }
.scopes dt { font-weight: 650 }
.scopes dd { margin: 3px 0 0; font-size: 13px }
.observed-heading { margin: 0; padding: 12px 17px 8px; border-top: 1px solid var(--line); font-size: 15px }
.lots, .history { margin: 0; list-style: none; padding: 0 }
.lots li, .history a { padding: 12px 17px; border-top: 1px solid var(--line) }
.lot-heading, .history a { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 5px 12px }
.lots p { margin: 4px 0 0 }
.description { white-space: pre-wrap }
.history a[aria-current] { background: var(--soft); box-shadow: inset 3px 0 #45634e }
.pagination { border-top: 1px solid var(--line) }
@media (max-width: 920px) { .read-layout { grid-template-columns: minmax(0, 1fr) } }
@media (max-width: 620px) { .scopes { grid-template-columns: repeat(2, minmax(0, 1fr)) } }
@media (max-width: 370px) { .scopes { grid-template-columns: minmax(0, 1fr) } }
</style>
