<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, useId, watch } from 'vue'
import { ContractFailure, explain, read } from './api'
import { sameLabel, validLabel } from './binLabels'
import { openPlan, partDescription, protectedFor, type Project, type ProjectControls, type Requirement } from './buildProjects'
import { time } from './presentation'
import type { components } from './schema'
import * as valid from './validators.cjs'

type Page = components['schemas']['ProjectOpeningHolds']
type Holding = Page['rows'][number]
type Command = components['schemas']['ProjectOpeningLinkCommand']
type Review = { row: Holding; projectId: string; projectName: string; projectRevision: number; catalogId: string;
  catalogRevision: number; catalogLabel: string; catalogDetails: string; currentRevision: number; action: Command['action'] }
const props = defineProps<{ project: Project; line: Requirement; controls: ProjectControls; asOf: string; ready: boolean }>()
const emit = defineEmits<{ failure: [reason: unknown]; refresh: [] }>()
const expanded = ref(false), loading = ref(false), error = ref(''), attempt = ref(0)
const starts = ref([''])
const after = computed(() => starts.value.at(-1) ?? '')
const page = shallowRef<Page>()
const loadedAfter = ref('')
const panel = ref<HTMLElement>(), opener = ref<HTMLButtonElement>(), dialog = ref<HTMLDialogElement>()
const sectionId = useId(), titleId = useId()
const review = shallowRef<Review>()
const reason = ref(''), projectNumber = ref(''), binCode = ref('')
const checked = ref(false), saving = ref(false), rejected = ref(false)
const result = ref(''), awaitingConfirmation = ref(false)
const emptyId = '00000000-0000-0000-0000-000000000000'

const currentCatalog = computed(() => props.line.currentRevision === props.line.catalog.revision)
const coherent = computed(() => {
  const reading = page.value
  if (!reading || loadedAfter.value !== after.value || reading.projectId !== props.project.id || reading.projectRevision !== props.project.revision ||
      reading.catalogId !== props.line.catalog.id || reading.catalogRevision !== props.line.catalog.revision) return false
  // An unpaginated result can also be cross-checked against the plan's linked quantity.
  if (!after.value && reading.nextAfter === null) {
    const linked = reading.rows.reduce((sum, row) => sum + (row.linkedProjectId === props.project.id ? row.quantity : 0), 0)
    if (linked !== (props.line.linkedOpeningQuantity ?? 0) ||
        reading.rows.reduce((sum, row) => sum + row.quantity, 0) !== props.line.openingClaimQuantity) return false
  }
  return true
})
const ready = computed(() => props.ready && !loading.value && !error.value && coherent.value)
const enabled = computed(() => ready.value && props.controls.enabled && !props.controls.pending && openPlan(props.project))

function verify(reading: Page, cursor: string) {
  const { project, line } = props
  if (!reading.complete || reading.projectId !== project.id || reading.projectRevision !== project.revision ||
      reading.catalogId !== line.catalog.id || reading.catalogRevision !== line.catalog.revision || reading.rows.length > 25 ||
      (reading.nextAfter !== null && (reading.rows.length !== 25 || reading.nextAfter !== reading.rows.at(-1)?.claimId)))
    throw new ContractFailure()
  let previous = cursor
  for (const row of reading.rows) {
    const linked = row.linkedProjectId !== null
    if ([row.runId, row.claimId, row.sourceProjectId, row.positionId, row.locationId, row.linkedProjectId].includes(emptyId) ||
        row.claimId !== row.claimId.toLowerCase() || row.claimId <= previous || !validLabel(row.binCode) ||
        !Number.isSafeInteger(row.quantity) || row.quantity < 1 || !Number.isSafeInteger(row.revision) || row.revision < 0 ||
        linked !== (row.linkedProjectName !== null) || linked !== (row.linkedProjectRevision !== null) ||
        (row.action === 'link' && linked) || (row.action === 'unlink' && row.linkedProjectId !== project.id) ||
        (!!row.latestChange !== (row.revision > 0)) || (row.latestChange?.action === 'link') !== linked ||
        (row.latestChange && row.latestChange.commandId === emptyId)) throw new ContractFailure()
    previous = row.claimId
  }
}

watch([expanded, after, attempt, () => props.ready, () => props.asOf, () => props.project.revision,
  () => props.line.catalog.revision, () => props.line.currentRevision] as const, async ([show, cursor], _, onCleanup) => {
  error.value = ''
  loading.value = show && props.ready
  if (!loading.value) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  const { project, line: { catalog }, controls } = props
  const query = new URLSearchParams({ projectRevision: String(project.revision),
    catalogId: catalog.id, catalogRevision: String(catalog.revision) })
  if (cursor) query.set('after', cursor)
  try {
    const reading = await read('build-projects/' + project.id + '/opening-holds?' + query, valid.ProjectOpeningHolds,
      { headers: { 'X-Workspace-Id': controls.workspaceId, 'X-BrickVault-Project-Opening-Links': '1' }, signal: controller.signal })
    if (controller.signal.aborted) return
    verify(reading, cursor)
    page.value = reading
    loadedAfter.value = cursor
  } catch (failure) {
    if (controller.signal.aborted) return
    error.value = explain(failure)
    emit('failure', failure)
  } finally { if (!controller.signal.aborted) loading.value = false }
})

function fits(row: Holding) {
  return row.action === 'unlink' || (row.action === 'link' && currentCatalog.value &&
    row.quantity <= props.line.quantity - protectedFor(props.line))
}
function open(row: Holding, event: Event) {
  if (!enabled.value || !fits(row) || row.action === 'review') return
  opener.value = event.currentTarget as HTMLButtonElement
  reason.value = ''; projectNumber.value = ''; binCode.value = ''; checked.value = false
  rejected.value = false; result.value = ''; awaitingConfirmation.value = false
  const { project, line } = props
  review.value = { row, action: row.action, projectId: project.id, projectName: project.name, projectRevision: project.revision,
    catalogId: line.catalog.id, catalogRevision: line.catalog.revision, catalogLabel: line.catalog.itemNumber + ' · ' + line.catalog.name,
    catalogDetails: partDescription(line.catalog), currentRevision: line.currentRevision }
  void nextTick(() => dialog.value?.showModal())
}
const relevant = computed(() => {
  const draft = review.value, { project, line } = props
  if (!draft || project.id !== draft.projectId || project.revision !== draft.projectRevision || line.catalog.id !== draft.catalogId ||
      line.catalog.revision !== draft.catalogRevision || line.currentRevision !== draft.currentRevision) return false
  const original = draft.row, live = page.value?.rows.find(row => row.claimId === original.claimId)
  return !!live && live.revision === original.revision && live.action === draft.action && live.linkedProjectId === original.linkedProjectId &&
    live.runId === original.runId && live.sourceProjectId === original.sourceProjectId && live.projectNumber === original.projectNumber &&
    live.positionId === original.positionId && live.locationId === original.locationId && live.binCode === original.binCode &&
    live.quantity === original.quantity && fits(live)
})
const confirmedNumber = computed(() => projectNumber.value.trim())
const confirmedBin = computed(() => binCode.value.trim())
const explanation = computed(() => reason.value.trim())
const correctProject = computed(() => confirmedNumber.value === review.value?.row.projectNumber && confirmedNumber.value.length <= 40)
const correctBin = computed(() => !!review.value && sameLabel(confirmedBin.value, review.value.row.binCode))
// Polling may interrupt a scan or keystroke. Keep the draft editable while
// reads are pending and require current matching evidence at submission.
const locked = computed(() => saving.value || rejected.value || props.controls.pending || (ready.value && !relevant.value))
const canSave = computed(() => enabled.value && relevant.value && !locked.value && checked.value && correctProject.value && correctBin.value &&
  !!explanation.value && explanation.value.length <= 200 && !/\p{Cc}/u.test(explanation.value))
watch([projectNumber, binCode, reason], () => { checked.value = false }, { flush: 'sync' })

async function close() {
  review.value = undefined
  await nextTick()
  if (opener.value?.isConnected && !opener.value.disabled) opener.value.focus()
  else panel.value?.focus()
}
function refresh() {
  attempt.value++
  emit('refresh')
}
function navigate(direction: 'previous' | 'next') {
  const next = page.value?.nextAfter
  if (direction === 'previous' && starts.value.length > 1) starts.value.pop()
  if (direction === 'next' && next) starts.value.push(next)
  panel.value?.focus()
}
async function submit() {
  const draft = review.value
  if (!draft || !canSave.value) return
  const { row, action, projectId, projectRevision, catalogId, catalogRevision } = draft
  const body: Command = {
    commandId: crypto.randomUUID(), expectedRevision: row.revision, action, projectId, projectRevision,
    catalogId, catalogRevision, runId: row.runId, claimId: row.claimId, sourceProjectId: row.sourceProjectId,
    positionId: row.positionId, locationId: row.locationId, quantity: row.quantity,
    confirmedBinCode: confirmedBin.value, confirmedProjectNumber: confirmedNumber.value, reason: explanation.value
  }
  saving.value = true
  try {
    const receipt = await props.controls.dispatch({ workspaceId: props.controls.workspaceId, kind: 'project-opening-link', body })
    if (receipt) {
      result.value = action === 'link' ? 'Opening hold linked. The pieces remain protected in opening stock.' :
        'Opening hold unlinked. The pieces remain protected in opening stock.'
      void close()
      refresh()
    } else if (props.controls.pending) {
      awaitingConfirmation.value = true
      void close()
    } else rejected.value = true
  } finally { saving.value = false }
}
</script>

<template>
  <div class="opening-holds">
    <strong v-if="line.linkedOpeningQuantity">{{ line.linkedOpeningQuantity }} linked opening {{ line.linkedOpeningQuantity === 1 ? 'piece' : 'pieces' }}</strong>
    <button type="button" :aria-expanded="expanded" :aria-controls="expanded ? sectionId : undefined" @click="expanded = !expanded">
      {{ expanded ? 'Hide opening holds' : 'Review opening holds' }}
    </button>
    <section v-if="expanded" :id="sectionId" ref="panel" tabindex="-1" :aria-label="'Opening build holds for ' + line.catalog.itemNumber">
      <header>
        <h4>Opening build holds</h4>
        <button type="button" :disabled="loading || !props.ready" @click="refresh">Refresh opening holds</button>
      </header>
      <p>These existing reservations stay protected in their bins. Linking identifies this plan without adding pieces to coverage or checkout.</p>
      <p v-if="!currentCatalog" class="warning">The catalog changed. Existing links can still be removed from the saved requirement.</p>
      <p v-if="result" role="status">{{ result }}</p>
      <p v-if="awaitingConfirmation && controls.pending" role="status">This decision is pending confirmation. Use Pending confirmations to retry the original command.</p>
      <p v-if="error" role="alert" class="warning">Opening holds could not be verified. {{ error }}</p>
      <p v-else-if="!props.ready" role="status">Waiting for current project details…</p>
      <p v-else-if="loading || !page" role="status">Checking opening holds…</p>
      <p v-else-if="!coherent" role="status">The plan and opening hold records changed. Refresh to verify both.</p>
      <template v-if="page && !error && coherent">
        <p v-if="!page.rows.length">No opening holds on this page.</p>
        <ul v-else role="list">
          <li v-for="row in page.rows" :key="row.claimId">
            <div>
              <strong>Legacy project {{ row.projectNumber }}</strong>
              <span>Reservation {{ row.claimNumber }} · {{ row.quantity }} protected</span>
              <span>Bin <a :href="'#locations/' + row.locationId">{{ row.binCode }}</a> · Listing {{ row.inventoryId }}</span>
              <span v-if="row.linkedProjectName">Linked to {{ row.linkedProjectName }} · Project revision {{ row.linkedProjectRevision }}</span>
              <p v-if="row.message">{{ row.message }}</p>
              <p v-if="row.action === 'link' && currentCatalog && !fits(row)">The requirement has no room for all {{ row.quantity }} pieces on this hold.</p>
              <details v-if="row.latestChange">
                <summary>Last decision</summary>
                <span>{{ row.latestChange.action === 'link' ? 'Linked to' : 'Unlinked from' }} {{ row.latestChange.projectName }}</span>
                <span>{{ row.latestChange.reason }} · <time :datetime="row.latestChange.recordedAt">{{ time(row.latestChange.recordedAt) }}</time></span>
                <small>Command ID {{ row.latestChange.commandId }}</small>
              </details>
            </div>
            <button v-if="row.action !== 'review'" type="button" :disabled="!enabled || !fits(row)" @click="open(row, $event)">
              {{ row.action === 'link' ? 'Link opening hold' : 'Unlink opening hold' }}
            </button>
          </li>
        </ul>
        <div v-if="starts.length > 1 || page.nextAfter" class="pages">
          <button type="button" :disabled="!ready || starts.length === 1" @click="navigate('previous')">Previous opening holds</button>
          <button type="button" :disabled="!ready || !page.nextAfter" @click="navigate('next')">Next opening holds</button>
        </div>
      </template>
    </section>
    <dialog v-if="review" ref="dialog" :aria-labelledby="titleId" @cancel.stop.prevent="!saving && close()">
      <header class="panel-head"><h2 :id="titleId">{{ review.action === 'link' ? 'Link opening hold' : 'Unlink opening hold' }}</h2></header>
      <form class="form-body" @submit.prevent="submit">
        <div>
          <strong>Legacy project {{ review.row.projectNumber }} · Reservation {{ review.row.claimNumber }}</strong>
          <p>{{ review.row.quantity }} protected in {{ review.row.binCode }} · {{ review.catalogLabel }}</p>
          <small>{{ review.catalogDetails }} · Catalog revision {{ review.catalogRevision }}</small>
          <p>V2 plan <strong>{{ review.projectName }}</strong> · Revision {{ review.projectRevision }}</p>
        </div>
        <p>The pieces remain protected in the same bin. This decision changes the project link.</p>
        <p v-if="rejected" role="alert" class="warning">{{ controls.feedback || 'The decision could not be confirmed.' }} Close this form and refresh the hold before trying again.</p>
        <p v-else-if="controls.pending && !saving" role="status">Close this form and resolve Pending confirmations before continuing.</p>
        <p v-else-if="loading || !props.ready" role="status">Checking the plan and opening hold…</p>
        <p v-else-if="!ready || !relevant" role="alert" class="warning">The plan or hold changed. Close this form and review the latest records.</p>
        <fieldset :disabled="locked">
          <label>Confirm legacy project number<input v-model="projectNumber" inputmode="numeric" required maxlength="40" autocomplete="off" /></label>
          <label>Confirm bin code<input v-model="binCode" required maxlength="48" autocomplete="off" spellcheck="false" /></label>
          <p v-if="confirmedNumber && !correctProject || confirmedBin && !correctBin" class="warning" role="status">Check the legacy project number and bin code.</p>
          <label>Reason<input v-model="reason" required maxlength="200" /></label>
          <label class="confirm"><input v-model="checked" type="checkbox" required /> I verified this opening hold</label>
        </fieldset>
        <footer class="actions">
          <button type="button" :disabled="saving" @click="close">Cancel</button>
          <button type="submit" class="primary" :disabled="!canSave">{{ review.action === 'link' ? 'Confirm link' : 'Confirm unlink' }}</button>
        </footer>
      </form>
    </dialog>
  </div>
</template>

<style scoped>
.opening-holds { display: flex; align-items: center; flex-wrap: wrap; gap: .55rem; min-width: 0 }
section { flex: 1 0 100%; display: grid; gap: .65rem; min-width: 0; padding: .7rem; border: 1px solid var(--line); border-radius: .5rem }
section header, .pages, li, footer { display: flex; align-items: center; flex-wrap: wrap; gap: .55rem }
h4 { margin: 0 auto 0 0 }
p { margin: .15rem 0 }
ul { list-style: none; padding: 0; margin: 0 }
li { border-top: 1px solid var(--line); padding: .55rem 0 }
li div { flex: 1 1 14rem; min-width: 0 }
li span, li small { display: block; overflow-wrap: anywhere }
details { margin-top: .3rem }
dialog { width: min(31rem, calc(100vw - 24px)); overflow-wrap: anywhere }
fieldset { display: grid; gap: .7rem; min-width: 0; margin: 0; padding: 0; border: 0 }
.confirm { display: flex; align-items: center; gap: .5rem }
.confirm input[type=checkbox] { width: 1rem; min-height: 1rem; flex-shrink: 0 }
</style>
