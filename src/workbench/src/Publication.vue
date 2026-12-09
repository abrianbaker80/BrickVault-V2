<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, shallowRef, watch } from 'vue'
import { api, ApiFailure, explain, type PublicationPage, type PublicationPreview,
  type PublicationIssuerClosure, type PublicationIssuerClosureSummary, type PublicationIssuerEvidence, type PublicationResolution, type PublicationRow } from './api'
import { forgetPublication, markPublicationReconciliation, publicationJournalChanged,
  readPublicationJournal, rememberPublication, type SavedPublication } from './publicationJournal'
import { label, time } from './presentation'
import PublicationEditor from './PublicationEditor.vue'
import PublicationListingEvidence from './PublicationListingEvidence.vue'

const props = defineProps<{ workspaceId: string; csrf: string; enabled: boolean; offerId?: string; intentId?: string; issuerId?: string; refreshKey: number }>()
const emit = defineEmits<{ failure: [unknown] }>()
const page = shallowRef<PublicationPage>()
const preview = shallowRef<PublicationPreview>()
const selected = shallowRef<PublicationRow>()
const rows = computed(() => props.intentId ? (selected.value ? [selected.value] : []) : page.value?.rows ?? [])
const cursors = ref<string[]>([])
const before = computed(() => cursors.value.at(-1) || '')
const journalHeading = ref<HTMLElement>()
const requestLink = (id: string) => '#observations/publication/requests/' + id
const issuerLink = (id: string) => '#observations/publication/issuer-closures/' + id
const recentClosures = shallowRef<PublicationIssuerClosureSummary[]>([])
const saved = shallowRef<SavedPublication[]>([])
const recoveryEvidence = reactive<Record<string, PublicationIssuerEvidence | undefined>>({})
const closureReasons = reactive<Record<string, string>>({})
const closedIssuer = shallowRef<PublicationIssuerClosure>()
const busy = ref(false)
const error = ref('')
const actionError = ref('')
const feedback = ref('')
const unavailable = ref(false)
const revision = ref(0)
const reviewId = ref('')
const resolution = ref('')
const reason = ref('')
const journalTitle = computed(() => props.intentId ? 'Selected listing request' : 'Publication journal')
const scope = computed(() => props.offerId || (props.intentId ? 'request.' + props.intentId : 'journal'))
const enabled = computed(() => props.enabled && !busy.value && !unavailable.value && !saved.value.length && !!page.value)
const human = (text: string) => label(text.replaceAll('_',' '))
const actionName: Record<string,string> = { refresh:'Read the listing again', cancel:'Cancel this request',
  acknowledge:'Acknowledge the observed result', 'inspect-settlement':'Check whether the simulated store finished processing',
  'close-settlement':'Close without attributing the write and require fresh approval for queued changes' }

const storageError = 'The saved requests could not be read. Review the journal before submitting another change.'
function restore() {
  if (props.issuerId) return
  try {
    saved.value = readPublicationJournal(props.workspaceId, scope.value)
    unavailable.value = false
    if (error.value === storageError) error.value = ''
  } catch {
    unavailable.value = true
    error.value = storageError
  }
}
function storageChanged(event: StorageEvent) {
  if (publicationJournalChanged(event, props.workspaceId)) restore()
}
onMounted(() => window.addEventListener('storage', storageChanged))
onUnmounted(() => window.removeEventListener('storage', storageChanged))
function exactReceipt(row: PublicationRow, item: SavedPublication) {
  if (!row.events.some(event => event.commandId === item.body.commandId && event.operatorReason === item.body.reason)) return false
  if (item.intentId) return row.id === item.intentId
  return 'offerId' in item.body && row.id === item.body.commandId && row.offerId === item.body.offerId &&
    row.operation === item.body.operation
}
function clearSaved(item: SavedPublication) {
  forgetPublication(props.workspaceId, item.body.commandId)
  restore()
}
async function receipt(item: SavedPublication) {
  try {
    return exactReceipt(await api.publicationReceipt(props.workspaceId, item.body.commandId), item) ? 'recorded' : 'unverified'
  } catch (cause) {
    if (cause instanceof ApiFailure && cause.status === 404 && cause.detail?.code === 'unknown_publication_command') return 'absent'
    return 'unverified'
  }
}
function sameSavedValue(left: unknown, right: unknown): boolean {
  if (left === right) return true
  if (left === null || right === null || typeof left !== 'object' || typeof right !== 'object') return false
  if (Array.isArray(left) || Array.isArray(right))
    return Array.isArray(left) && Array.isArray(right) && left.length === right.length &&
      left.every((part, index) => sameSavedValue(part, right[index]))
  const original = left as Record<string, unknown>
  const echoed = right as Record<string, unknown>
  return [...new Set([...Object.keys(original), ...Object.keys(echoed)])].every(key =>
    sameSavedValue(original[key] ?? null, echoed[key] ?? null))
}
function acceptClosure(entry: SavedPublication, closure: PublicationIssuerClosure) {
  const body = entry.intentId ? closure.originalResolution : closure.originalIntent
  if (closure.commandId !== entry.body.commandId || closure.intentId !== (entry.intentId ?? null) ||
      !sameSavedValue(entry.body, body)) return false
  clearSaved(entry)
  closedIssuer.value = closure
  return true
}
async function checkClosure(entry: SavedPublication, current: () => boolean) {
  const result = await api.publicationIssuerClosure(props.workspaceId, entry.body.commandId)
  if (!current()) return
  recoveryEvidence[entry.body.commandId] = result.evidence ?? undefined
  if (result.closure && !acceptClosure(entry, result.closure))
    actionError.value = 'The closure receipt differs from the saved issuer command. Review the original before proceeding.'
}
async function closeIssuer(entry: SavedPublication) {
  if (busy.value || !props.enabled || unavailable.value || !entry.needsReconciliation) return
  const id = entry.body.commandId
  const evidence = recoveryEvidence[id]
  if (!evidence || !closureReasons[id]?.trim()) return
  busy.value = true
  actionError.value = feedback.value = ''
  try {
    const result = await api.closePublicationIssuer(props.workspaceId, props.csrf, id, {
      reconciliationId: evidence.id, reason: closureReasons[id].trim(), intentId: entry.intentId ?? null,
      originalIntent: 'offerId' in entry.body ? entry.body : null,
      originalResolution: 'resolution' in entry.body ? entry.body : null
    })
    if (!acceptClosure(entry, result))
      actionError.value = 'The closure reply did not confirm the saved issuer command. Check the journal again.'
  } catch (cause) {
    actionError.value = explain(cause)
    emit('failure', cause)
  } finally { busy.value = false }
}
function definitiveFailure(cause: unknown, replay: boolean) {
  if (!(cause instanceof ApiFailure)) return false
  const code = cause.detail?.code
  return (cause.status === 400 && (code === 'invalid_publication' || code === 'invalid_publication_resolution')) ||
    (cause.status === 409 && (code === 'publication_stale' || code === 'publication_precondition')) ||
    (replay && cause.status === 404 && (code === 'unknown_publication_offer' || code === 'unknown_publication'))
}
restore()
watch(before, async () => {
  await nextTick()
  journalHeading.value?.focus()
})
watch(() => [props.workspaceId, props.offerId, props.intentId, props.issuerId, props.refreshKey, revision.value, before.value], async (_, __, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  page.value = undefined
  selected.value = undefined
  preview.value = undefined
  reviewId.value = ''
  if (!unavailable.value) error.value = ''
  try {
    if (props.issuerId) {
      const result = await api.publicationIssuerClosure(props.workspaceId, props.issuerId)
      if (!current) return
      closedIssuer.value = result.closure ?? undefined
      if (!result.closure) error.value = 'No issuer closure has been recorded for this command.'
      return
    }
    const [history, target, intent, closures] = await Promise.allSettled([api.publication(props.workspaceId, props.offerId, before.value),
      props.offerId ? api.publicationPreview(props.workspaceId, props.offerId) : undefined,
      props.intentId ? api.publicationRequest(props.workspaceId, props.intentId) : undefined,
      props.offerId || props.intentId ? undefined : api.recentPublicationIssuerClosures(props.workspaceId)])
    if (!current) return
    if (history.status === 'fulfilled') page.value = history.value
    if (target.status === 'fulfilled') preview.value = target.value
    if (intent.status === 'fulfilled') selected.value = intent.value
    if (closures.status === 'fulfilled') recentClosures.value = closures.value?.closures ?? []
    const failure = [history, target, intent, closures].find(result => result.status === 'rejected')
    if (failure?.status === 'rejected') { error.value = explain(failure.reason); emit('failure', failure.reason) }
    for (const pending of saved.value) {
      const result = await receipt(pending)
      if (!current) return
      if (result === 'recorded') {
        clearSaved(pending)
        feedback.value = 'The saved command appears in the publication journal.'
      } else if (result === 'absent' || pending.needsReconciliation) {
        await checkClosure(pending, () => current)
      }
    }
  } catch (cause) {
    if (current) { error.value = explain(cause); emit('failure', cause) }
  }
}, { immediate: true })

async function send(item: SavedPublication) {
  if (busy.value || !props.enabled) return
  restore()
  if (unavailable.value) return
  const earlier = saved.value.find(record => record.body.commandId === item.body.commandId)
  if (earlier?.needsReconciliation || (!earlier && saved.value.length)) return
  const replay = earlier !== undefined
  if (earlier) item = earlier
  busy.value = true
  actionError.value = feedback.value = ''
  try {
    rememberPublication(props.workspaceId, scope.value, item)
    restore()
    if (unavailable.value) return
    await api.publicationCommand(props.workspaceId, props.csrf, item.body, item.intentId)
    clearSaved(item)
    feedback.value = 'Request recorded in the publication journal.'
    revision.value++
  } catch (cause) {
    if (cause instanceof ApiFailure && cause.status === 409 && cause.detail?.code === 'publication_issuer_closed') revision.value++
    if (definitiveFailure(cause, replay)) {
      const result = await receipt(item)
      if (result === 'recorded' || (result === 'absent' && !replay)) {
        clearSaved(item)
        if (result === 'recorded') feedback.value = 'The saved command appears in the publication journal.'
        revision.value++
      } else if (result === 'absent') {
        saved.value = saved.value.map(record => record.body.commandId === item.body.commandId
          ? { ...record, needsReconciliation: true } : record)
        try { markPublicationReconciliation(props.workspaceId, item.body.commandId); revision.value++ }
        catch { unavailable.value = true; error.value = storageError }
      }
    }
    actionError.value = explain(cause)
    emit('failure', cause)
  } finally { busy.value = false }
}
function review(row: PublicationRow) {
  reviewId.value = row.id
  reason.value = resolution.value = ''
}
function decide(row: PublicationRow) {
  if (!reason.value.trim() || !resolution.value || !enabled.value) return
  void send({intentId:row.id, body:{commandId:crypto.randomUUID(), reviewToken:row.reviewToken,
    resolution:resolution.value as PublicationResolution['resolution'], reason:reason.value.trim()}})
}
</script>

<template>
  <div class="publication">
    <nav aria-label="Listing navigation"><a href="#observations">BrickLink inventory</a>
      <a v-if="offerId || intentId || issuerId" href="#observations/publication">All listing requests</a></nav>
    <p v-if="error" class="warning" role="alert">{{ error }}</p>
    <p v-if="actionError" class="warning" role="alert">{{ actionError }}</p>
    <p v-if="feedback" class="success" role="status">{{ feedback }}</p>
    <section v-if="closedIssuer" class="panel" aria-label="Issuer closure receipt">
      <header class="panel-head"><h2>Issuer closure receipt</h2></header>
      <article>
        <p role="status">Issuer command {{ closedIssuer.commandId }} was closed. Its store outcome remains unknown.</p>
        <p>Recorded <time :datetime="closedIssuer.recordedAt">{{ time(closedIssuer.recordedAt) }}</time></p>
        <p>Recorded reason: {{ closedIssuer.reason }}</p>
        <dl v-if="issuerId">
          <template v-if="closedIssuer.originalIntent">
            <div><dt>Original offer</dt><dd>{{ closedIssuer.originalIntent.offerId }}</dd></div>
            <div><dt>Original action</dt><dd>{{ human(closedIssuer.originalIntent.operation) }}</dd></div>
            <div><dt>Original reason</dt><dd>{{ closedIssuer.originalIntent.reason }}</dd></div>
            <div v-if="closedIssuer.originalIntent.targetQuantity != null"><dt>Requested quantity</dt><dd>{{ closedIssuer.originalIntent.targetQuantity }}</dd></div>
            <div v-if="closedIssuer.originalIntent.quantityDelta != null"><dt>Requested quantity change</dt><dd>{{ closedIssuer.originalIntent.quantityDelta }}</dd></div>
          </template>
          <template v-else-if="closedIssuer.originalResolution">
            <div><dt>Original target request</dt><dd>{{ closedIssuer.intentId }}</dd></div>
            <div><dt>Original review action</dt><dd>{{ actionName[closedIssuer.originalResolution.resolution] }}</dd></div>
            <div><dt>Original review reason</dt><dd>{{ closedIssuer.originalResolution.reason }}</dd></div>
          </template>
        </dl>
        <a v-if="!issuerId" :href="issuerLink(closedIssuer.commandId)">Open issuer closure receipt</a>
        <a :href="'#observations/reconciliation/' + closedIssuer.reconciliationId">View the reviewed inventory evidence</a>
      </article>
    </section>
    <div v-for="entry in saved" :key="entry.body.commandId" class="warning">
      <p>Confirmation is pending for command {{ entry.body.commandId }}.</p>
      <template v-if="entry.needsReconciliation">
        <p role="status">The current journal has no receipt for this saved request. A restored workspace may be missing an earlier attempt.</p>
        <p>Compare the saved request with the simulator inventory before approving another listing change.
          <a href="#observations/reconciliation">Open simulator inventory reconciliation</a></p>
        <details>
          <summary>Saved request details</summary>
          <dl>
            <template v-if="'offerId' in entry.body">
              <div><dt>Offer</dt><dd>{{ entry.body.offerId }}</dd></div>
              <div><dt>Listing action</dt><dd>{{ human(entry.body.operation) }}</dd></div>
              <div v-if="entry.body.targetQuantity != null"><dt>Requested quantity</dt><dd>{{ entry.body.targetQuantity }}</dd></div>
              <div v-if="entry.body.quantityDelta != null"><dt>Requested quantity change</dt><dd>{{ entry.body.quantityDelta }}</dd></div>
              <div v-if="entry.body.terms?.description"><dt>Buyer-visible description</dt><dd>{{ entry.body.terms.description }}</dd></div>
              <div v-if="entry.body.terms?.unitPriceMinor != null"><dt>Requested price</dt><dd>USD {{ (entry.body.terms.unitPriceMinor / 100).toFixed(2) }}</dd></div>
            </template>
            <template v-else>
              <div><dt>Listing request</dt><dd>{{ entry.intentId }}</dd></div>
              <div><dt>Review action</dt><dd>{{ actionName[entry.body.resolution] }}</dd></div>
            </template>
            <div><dt>Operator reason</dt><dd>{{ entry.body.reason }}</dd></div>
          </dl>
        </details>
        <form v-if="recoveryEvidence[entry.body.commandId]" @submit.prevent="closeIssuer(entry)">
          <p>Reconciliation completed {{ time(recoveryEvidence[entry.body.commandId]!.finishedAt) }}.</p>
          <a :href="'#observations/reconciliation/' + recoveryEvidence[entry.body.commandId]!.id">Review the qualifying inventory evidence</a>
          <label>Reason for closing after inventory review<textarea v-model="closureReasons[entry.body.commandId]" required maxlength="500" /></label>
          <button type="submit" :disabled="busy || !props.enabled || unavailable || !closureReasons[entry.body.commandId]?.trim()">
            Close saved command without attributing a store change
          </button>
        </form>
        <p v-else>Request a fresh complete read of the commissioned simulator, then check the journal again.</p>
        <button type="button" :disabled="busy || unavailable" @click="revision++">Check the journal again</button>
      </template>
      <button v-else type="button" :disabled="busy || !props.enabled || unavailable" @click="send(entry)">Retry the saved request</button>
    </div>
    <p v-if="!error && (issuerId ? !closedIssuer : !page)" role="status">{{ issuerId ? 'Reading issuer closure…' : 'Reading listing requests…' }}</p>
    <aside v-if="page?.activeFence" class="warning" aria-label="Simulator writes blocked">
      <p>Simulator writes are blocked while a request may still take effect.</p>
      <a v-if="page.activeFence.id !== intentId" :href="requestLink(page.activeFence.id)">Review blocking request</a>
    </aside>
    <PublicationEditor v-if="preview" :preview="preview" :enabled="enabled" @submit="send({body:$event})" />
    <section v-if="!issuerId" class="panel" :aria-label="journalTitle">
      <header class="panel-head"><h2 ref="journalHeading" tabindex="-1">{{ journalTitle }}</h2></header>
      <p v-if="page && !rows.length" class="empty">No listing requests recorded{{ offerId ? ' for this offer' : '' }}.</p>
      <article v-for="row in rows" :key="row.id">
        <div class="summary"><h3>{{ human(row.operation) }} · {{ row.desired?.itemNumber || row.before?.itemNumber || 'Listing' }}</h3>
          <strong>{{ human(row.state) }}</strong></div>
        <p>Operator reason: {{ row.intentReason }}</p>
        <p v-if="row.reason !== row.intentReason">{{ human(row.reason) }}</p>
        <p><time :datetime="row.updatedAt">{{ time(row.updatedAt) }}</time> · <a :href="'#observations/publication/' + row.offerId">Open offer</a>
          <template v-if="!intentId"> · <a :href="requestLink(row.id)">Open request {{ row.id }}</a></template></p>
        <details>
          <summary>Evidence for request {{ row.id }}</summary>
          <dl><div><dt>Before the request</dt><dd><PublicationListingEvidence v-if="row.before" :listing="row.before" /><span v-else>Unknown</span></dd></div>
            <div><dt>Requested</dt><dd><PublicationListingEvidence v-if="row.desired" :listing="row.desired" /><span v-else>No target listing</span></dd></div>
            <div><dt>Last observed</dt><dd><PublicationListingEvidence v-if="row.observed" :listing="row.observed" /><span v-else>No verified listing</span></dd></div>
            <div v-if="row.affectedInventoryIds.length"><dt>Affected lots</dt><dd>{{ row.affectedInventoryIds.join(', ') }}</dd></div>
            <div v-if="row.attemptId"><dt>Store attempt</dt><dd>{{ row.attemptId }}</dd></div>
            <div v-if="row.outcome"><dt>Store response</dt><dd>{{ human(row.outcome.code) }} · HTTP {{ row.outcome.httpStatus ?? 'unknown' }} · API {{ row.outcome.metaCode ?? 'unknown' }}</dd></div></dl>
          <ol><li v-for="event in row.events" :key="event.revision"><time :datetime="event.recordedAt">{{ time(event.recordedAt) }}</time> · {{ human(event.state) }} · {{ human(event.reason) }}<span v-if="event.operatorReason"> · {{ event.operatorReason }}</span></li></ol>
        </details>
        <button v-if="row.resolutions.length && reviewId !== row.id" :disabled="!enabled" @click="review(row)">Review request</button>
        <form v-if="row.resolutions.length && reviewId === row.id" @submit.prevent="decide(row)">
          <label>Review action<select v-model="resolution" required><option disabled value="">Choose an action</option>
            <option v-for="entry in row.resolutions" :key="entry" :value="entry">{{ actionName[entry] || human(entry) }}</option></select></label>
          <label>Review reason<textarea v-model="reason" required></textarea></label>
          <button class="primary" :disabled="!enabled">Confirm review</button>
        </form>
      </article>
      <div v-if="!intentId && (before || page?.nextBefore)" class="pagination" aria-label="Publication journal pages">
        <button v-if="before" type="button" @click="cursors.pop()">Newer requests</button>
        <button v-if="page?.nextBefore" type="button" @click="cursors.push(page.nextBefore)">Older requests</button>
      </div>
    </section>
    <section v-if="!offerId && !intentId && !issuerId && recentClosures.length" class="panel" aria-label="Recent issuer closures">
      <header class="panel-head"><h2>Recent issuer closures</h2></header>
      <article v-for="receipt in recentClosures" :key="receipt.commandId">
        <a :href="issuerLink(receipt.commandId)">Open issuer closure {{ receipt.commandId }}</a>
        <p>{{ receipt.reason }}</p>
        <time :datetime="receipt.recordedAt">{{ time(receipt.recordedAt) }}</time>
      </article>
    </section>
    <section v-if="page && !offerId && !intentId && !issuerId" class="panel" aria-label="Unbound store listings">
      <header class="panel-head"><h2>Unbound store listings</h2></header>
      <p v-if="!page.observedAt" class="empty">No store observation is available.</p>
      <template v-else><p class="empty">Observed {{ time(page.observedAt) }}</p>
        <p v-if="!page.remoteOnly.length" class="empty">No unbound listings in this observation.</p>
        <article v-for="lot in page.remoteOnly" :key="lot.inventoryId ?? lot.itemNumber"><h3>Lot {{ lot.inventoryId }}</h3>
          <p>{{ lot.itemNumber }} · {{ lot.quantity }} units · {{ lot.terms.description || 'Description unknown' }}</p></article>
      </template>
    </section>
  </div>
</template>

<style scoped>
.publication { display: grid; gap: 16px; overflow-wrap: anywhere }
.publication a { color: #295844; text-underline-offset: 2px }
nav, .summary { display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap; gap: 8px 16px }
article { padding: 14px 17px; border-top: 1px solid var(--line); display: grid; gap: 7px }
article p, h3, dd { margin: 0 }
.pagination { display: flex; flex-wrap: wrap; gap: 8px; padding: 12px 17px; border-top: 1px solid var(--line) }
summary, button { cursor: pointer }
dt { color: var(--muted); font-size: .85rem }
dl, form, label { display: grid; gap: 6px }
form { max-width: 30rem }
button { justify-self: start }
</style>
