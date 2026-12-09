<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { api, ApiFailure, explain, type PublicationIntent, type PublicationPage, type PublicationPreview,
  type PublicationResolution, type PublicationRow } from './api'
import * as valid from './validators.cjs'
import { label, time } from './presentation'
import PublicationEditor from './PublicationEditor.vue'
import PublicationListingEvidence from './PublicationListingEvidence.vue'

const props = defineProps<{ workspaceId: string; csrf: string; enabled: boolean; offerId?: string; refreshKey: number }>()
const emit = defineEmits<{ failure: [unknown] }>()
type Saved = { body: PublicationIntent | PublicationResolution; intentId?: string }
const page = shallowRef<PublicationPage>()
const preview = shallowRef<PublicationPreview>()
const saved = shallowRef<Saved>()
const busy = ref(false)
const error = ref('')
const actionError = ref('')
const feedback = ref('')
const unavailable = ref(false)
const revision = ref(0)
const reviewId = ref('')
const resolution = ref('')
const reason = ref('')
const journalTitle = 'Publication journal'
const key = computed(() => 'brickvault.v2.publication.' + props.workspaceId + '.' + (props.offerId || 'journal'))
const enabled = computed(() => props.enabled && !busy.value && !unavailable.value && !saved.value && !!page.value)
const human = (text: string) => label(text.replaceAll('_',' '))
const actionName: Record<string,string> = { refresh:'Read the listing again', cancel:'Cancel this request',
  acknowledge:'Acknowledge the observed result', 'inspect-settlement':'Check whether the simulated store finished processing',
  'close-settlement':'Close without attributing the write and require fresh approval for queued changes' }

function restore() {
  try {
    const content = sessionStorage.getItem(key.value)
    if (!content) return
    const item = JSON.parse(content)
    if (!item || !(item.intentId ? typeof item.intentId === 'string' && valid.PublicationResolutionCommand(item.body) :
      valid.PublicationIntentCommand(item.body) && item.body.offerId === props.offerId)) throw new Error()
    saved.value = item
  } catch {
    unavailable.value = true
    error.value = 'The saved request could not be read. Review the journal before submitting another change.'
  }
}
restore()
watch(() => [props.workspaceId, props.offerId, props.refreshKey, revision.value], async (_, __, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  page.value = undefined
  preview.value = undefined
  reviewId.value = ''
  if (!unavailable.value) error.value = ''
  try {
    const [history, target] = await Promise.all([api.publication(props.workspaceId, props.offerId),
      props.offerId ? api.publicationPreview(props.workspaceId, props.offerId) : undefined])
    if (!current) return
    page.value = history
    preview.value = target
    if (saved.value && history.rows.some(row => row.events.some(event => event.commandId === saved.value?.body.commandId))) {
      sessionStorage.removeItem(key.value)
      saved.value = undefined
      feedback.value = 'The saved command appears in the publication journal.'
    }
  } catch (cause) {
    if (current) { error.value = explain(cause); emit('failure', cause) }
  }
}, { immediate: true })

async function send(item: Saved) {
  if (busy.value || !props.enabled || unavailable.value) return
  if (saved.value && saved.value.body.commandId !== item.body.commandId) return
  busy.value = true
  actionError.value = feedback.value = ''
  try {
    sessionStorage.setItem(key.value, JSON.stringify(item))
    saved.value = item
    await api.publicationCommand(props.workspaceId, props.csrf, item.body, item.intentId)
    sessionStorage.removeItem(key.value)
    saved.value = undefined
    feedback.value = 'Request recorded in the publication journal.'
    revision.value++
  } catch (cause) {
    if (cause instanceof ApiFailure && [400,403,404,409,422].includes(cause.status)) {
      sessionStorage.removeItem(key.value)
      saved.value = undefined
      revision.value++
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
      <a v-if="offerId" href="#observations/publication">All listing requests</a></nav>
    <p v-if="error" class="warning" role="alert">{{ error }}</p>
    <p v-if="actionError" class="warning" role="alert">{{ actionError }}</p>
    <p v-if="feedback" class="success" role="status">{{ feedback }}</p>
    <div v-if="saved" class="warning">
      <p>Confirmation is pending for command {{ saved.body.commandId }}.</p>
      <button type="button" :disabled="busy || !props.enabled || unavailable" @click="send(saved)">Retry the saved request</button>
    </div>
    <p v-if="!page && !error" role="status">Reading listing requests…</p>
    <PublicationEditor v-if="preview" :preview="preview" :enabled="enabled" @submit="send({body:$event})" />
    <section v-if="page" class="panel" :aria-label="journalTitle">
      <header class="panel-head"><h2>{{ journalTitle }}</h2></header>
      <p v-if="!page.rows.length" class="empty">No listing requests recorded{{ offerId ? ' for this offer' : '' }}.</p>
      <article v-for="row in page.rows" :key="row.id">
        <div class="summary"><h3>{{ human(row.operation) }} · {{ row.desired?.itemNumber || row.before?.itemNumber || 'Listing' }}</h3>
          <strong>{{ human(row.state) }}</strong></div>
        <p>Operator reason: {{ row.intentReason }}</p>
        <p v-if="row.reason !== row.intentReason">{{ human(row.reason) }}</p>
        <p v-if="row.fenced" class="warning">Further writes are blocked while this request may still take effect.</p>
        <p><time :datetime="row.updatedAt">{{ time(row.updatedAt) }}</time> · <a :href="'#observations/publication/' + row.offerId">Open offer</a></p>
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
    </section>
    <section v-if="page && !offerId" class="panel" aria-label="Unbound store listings">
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
summary, button { cursor: pointer }
dt { color: var(--muted); font-size: .85rem }
dl, form, label { display: grid; gap: 6px }
form { max-width: 30rem }
button { justify-self: start }
</style>
