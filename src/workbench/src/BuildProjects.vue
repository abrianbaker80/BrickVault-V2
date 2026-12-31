<script setup lang="ts">
import ProjectOpeningStock from './ProjectOpeningStock.vue'
import ProjectOpeningHolds from './ProjectOpeningHolds.vue'
import ProjectOpeningReservations from './ProjectOpeningReservations.vue'
import ProjectOpeningHistory from './ProjectOpeningHistory.vue'
import ProjectPutaway from './ProjectPutaway.vue'
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { explain, type ProjectCommand, type Workspace } from './api'
import { byPriority, combinedPlan, getProjects, openPlan, partDescription, protectedFor, sharedShortages, statusLabels, totals,
  useLabels, type Project, type Projects, type ProjectControls } from './buildProjects'
import { time } from './presentation'
import BuildProjectEditor from './BuildProjectEditor.vue'
import ProjectWantedList from './ProjectWantedList.vue'
import ProjectHolds from './ProjectHolds.vue'
import ProjectPickList from './ProjectPickList.vue'
import ProjectMovements from './ProjectMovements.vue'
import ProjectHistory from './ProjectHistory.vue'
import ProjectMaterialCosts from './ProjectMaterialCosts.vue'
import ProjectSubstitution from './ProjectSubstitution.vue'
import ProjectColorHistory from './ProjectColorHistory.vue'
import ProjectUse from './ProjectUse.vue'
import ProjectUseRecord from './ProjectUseRecord.vue'

type Saved = { id: string; commandId: string; revision: number; use?: true }
const props = defineProps<{
  workspace: Workspace; ready: boolean; controls: ProjectControls; saved?: Saved; initialId?: string
}>()
const emit = defineEmits<{ failure: [unknown]; refresh: [] }>()
const snapshot = shallowRef<Projects>()
const reading = ref(false), saving = ref(false), error = ref('')
const selected = ref(props.initialId ?? ''), query = ref(''), filter = ref<'false' | 'paused' | 'completed' | 'true'>('false'), missingOnly = ref(false)
const sort = ref<'priority' | 'coverage'>('priority')
const wanted = ref<'all' | 'selected'>()
const editor = shallowRef<{ original?: Project; substitute?: Project['lines'][number] }>()
const sheet = ref<HTMLElement>(), newButton = ref<HTMLButtonElement>()
const confirming = shallowRef<Saved>()
const projects = computed(() => snapshot.value?.projects ?? [])
const shortages = computed(() => sharedShortages(projects.value))
const shared = computed(() => shortages.value.get(selected.value) ?? [])
const current = computed(() => projects.value.find(project => project.id === selected.value))
function category(project?: Project) {
  return project?.archived ? 'true' : project?.workflow?.status === 'completed' ? 'completed' : 'false'
}
const queue = computed(() => projects.value.filter(project =>
  (filter.value === 'paused' ? !project.archived && project.workflow?.status === 'paused' : category(project) === filter.value) &&
  project.name.toLowerCase().includes(query.value.trim().toLowerCase()))
  .map(project => ({ project, ...totals(project) }))
  .sort((a, b) => (sort.value === 'coverage' ? b.coverage - a.coverage : 0) || byPriority(a.project, b.project)))
const busy = computed(() => saving.value || props.controls.pending || !!confirming.value)
// A saved project can be reviewed during its own refresh. Posting still
// requires a fresh snapshot and an unchanged set of checked-out inputs.
const reviewable = computed(() => !!snapshot.value && props.ready && props.controls.enabled && !busy.value && !error.value)
const enabled = computed(() => reviewable.value && !reading.value)
const editConflict = computed(() => {
  const original = editor.value?.original, latest = current.value
  if (!original) return false
  if (!latest || original.id !== latest.id || original.revision !== latest.revision) return true
  if (editor.value?.substitute) return false
  return original.lines.some((line, index) => {
    const fresh = latest.lines[index]
    return !fresh || fresh.catalog.id !== line.catalog.id || protectedFor(fresh) !== protectedFor(line) ||
      fresh.linkedOpeningQuantity !== line.linkedOpeningQuantity
  })
})
const summary = computed(() => current.value && totals(current.value))
const pickList = ref(false)
const picking = computed(() => pickList.value && !!current.value && openPlan(current.value))
function reviewRequirement(catalogId: string) {
  pickList.value = missingOnly.value = false
  void nextTick(() => document.getElementById('requirement-' + catalogId)?.focus())
}
const lines = computed(() => current.value?.lines.filter(line => !missingOnly.value || line.missingQuantity) ?? [])
let generation = 0
function focusSheet() {
  void nextTick(() => sheet.value?.querySelector<HTMLElement>(editor.value && !editor.value.substitute &&
    !editor.value.original?.useCommandId ? 'input' : 'h2')?.focus())
}
function select(id: string) {
  wanted.value = undefined
  selected.value = id
  if (props.initialId) history.replaceState(history.state, '', '#projects/' + id)
  pickList.value = missingOnly.value = false
  focusSheet()
}
function reviewOther(id: string) {
  filter.value = 'false'
  query.value = ''
  select(id)
}
function showList(scope?: 'all' | 'selected') {
  wanted.value = scope
  if (!scope && !current.value) void nextTick(() => newButton.value?.focus())
  else focusSheet()
}
function edit(original?: Project, substitute?: Project['lines'][number]) {
  if (!enabled.value || (original?.useCommandId && (original.archived || substitute))) return
  wanted.value = undefined
  editor.value = { original, substitute }
  focusSheet()
}
function cancel() {
  editor.value = undefined
  if (current.value) focusSheet()
  else void nextTick(() => newButton.value?.focus())
}
watch(() => props.saved, receipt => {
  if (receipt) confirming.value = receipt
}, { immediate: !props.initialId })
async function refresh() {
  const request = ++generation
  if (!props.ready) { reading.value = false; return }
  reading.value = true
  error.value = ''
  try {
    const result = await getProjects(props.controls.workspaceId)
    if (request !== generation) return
    if (!snapshot.value && props.initialId)
      filter.value = category(result.projects.find(plan => plan.id === props.initialId))
    snapshot.value = result
    const receipt = confirming.value
    if (!receipt) return result
    const saved = result.projects.find(project => project.id === receipt.id)
    if (!saved || saved.revision < receipt.revision || (receipt.use ? saved.useCommandId !== receipt.commandId :
        saved.revision === receipt.revision && saved.commandId !== receipt.commandId)) {
      error.value = 'Save recorded. Refresh to verify the project before editing again.'
      return
    }
    confirming.value = undefined
    editor.value = undefined
    filter.value = category(saved)
    query.value = ''
    select(saved.id)
  } catch (reason) {
    if (request === generation) {
      error.value = explain(reason)
      emit('failure', reason)
    }
  } finally { if (request === generation) reading.value = false }
}
watch([() => props.workspace.asOf, () => props.ready], refresh, { immediate: true })
onBeforeUnmount(() => ++generation)
async function save(body: ProjectCommand['body']) {
  if (!enabled.value || !editor.value || editConflict.value) return
  saving.value = true
  try {
    await props.controls.dispatch({ workspaceId: props.controls.workspaceId, kind: 'build-project', body })
  } finally { saving.value = false }
}
async function archiveRecorded() {
  const project = editor.value?.original
  if (!project?.useCommandId || project.archived || !project.workflow) return
  await save({ commandId: crypto.randomUUID(), id: project.id, expectedRevision: project.revision,
    name: project.name, priority: project.priority, notes: project.notes, archived: true, workflow: project.workflow,
    lines: project.lines.map(line => ({ catalogId: line.catalog.id, catalogRevision: line.catalog.revision, quantity: line.quantity })) })
}
</script>

<template>
  <div class="plans">
    <section class="panel queue" aria-label="Project queue">
      <header class="panel-head">
        <h2>Project queue</h2>
        <button ref="newButton" type="button" class="primary" :disabled="!enabled || !!editor" @click="edit()">New project</button>
      </header>
      <div class="filters">
        <input v-model="query" type="search" aria-label="Find project" placeholder="Find a project" />
        <select v-model="filter" aria-label="Project status">
          <option value="false">Active</option><option value="paused">Paused</option>
          <option value="completed">Completed</option><option value="true">Archived</option>
        </select>
        <select v-model="sort" aria-label="Sort projects" class="sorting">
          <option value="priority">Highest priority first</option>
          <option value="coverage">Most covered first</option>
        </select>
        <button type="button" class="sorting" :disabled="!enabled || !!editor || !projects.some(combinedPlan)"
          @click="showList('all')">All active projects · Wanted list</button>
      </div>
      <ul v-if="queue.length" aria-label="Saved projects" tabindex="0">
        <li v-for="{ project, required, missing, reviews, score } in queue" :key="project.id">
          <button type="button" :aria-label="'Open ' + project.name" :aria-pressed="project.id === selected"
            :aria-describedby="'queue-' + project.id" :disabled="!!editor || busy" @click="select(project.id)">
            <strong>{{ project.name }}</strong>
            <span :id="'queue-' + project.id">Priority {{ project.priority }} ·
              <template v-if="project.useCommandId">{{ required }} pieces used</template>
              <template v-else>{{ required - missing }} of {{ required }} covered ({{ score }}%)</template>
              <small v-if="project.workflow && project.workflow.status !== 'planned'">{{ statusLabels[project.workflow.status] }}</small>
              <small v-if="project.priority > 10">Review priority</small>
              <small v-if="reviews && !project.useCommandId">Review catalog or holds</small>
              <small v-if="shortages.has(project.id)">Shares a shortage with another project</small>
            </span>
            <progress v-if="!project.useCommandId" :value="required - missing" :max="required" :aria-label="'Pieces available for ' + project.name"></progress>
          </button>
        </li>
      </ul>
      <p v-else-if="snapshot && !error">{{ query ? 'No matching projects.' : filter === 'true' ? 'No archived plans.' :
        filter === 'completed' ? 'No completed builds.' : filter === 'paused' ? 'No paused builds.' : 'No active plans.' }}</p>
    </section>
    <div ref="sheet" class="sheet">
      <p v-if="error" role="alert" class="warning">{{ error }} <button type="button" @click="emit('refresh')">Retry project read</button></p>
      <p v-if="reading && !snapshot" role="status">Checking projects and bins…</p>
      <p v-if="confirming && !error" role="status">Verifying the saved project…</p>
      <p v-if="controls.pending && editor && !saving" role="status">Resolve Pending confirmations before changing this plan.</p>
      <ProjectSubstitution v-if="editor?.substitute && current && editor.original" :project="current"
        :revision="editor.original.revision" :original="editor.substitute" :catalog="workspace.catalog"
        :enabled="enabled" :locked="busy" @cancel="cancel" @save="save" />
      <section v-else-if="editor?.original?.useCommandId" class="panel" aria-label="Archive recorded build">
        <header class="panel-head"><h2 tabindex="-1">Archive project</h2></header>
        <form class="form-body" @submit.prevent="archiveRecorded">
          <p>Archive {{ editor.original.name }} with its completed status and recorded materials.</p>
          <p v-if="editConflict" role="alert">The project changed. Close this review before continuing.</p>
          <footer class="actions">
            <button type="button" :disabled="busy" @click="cancel">Cancel</button>
            <button type="submit" class="primary" :disabled="!enabled || editConflict">Confirm archive</button>
          </footer>
        </form>
      </section>
      <BuildProjectEditor v-else-if="editor" :original="editor.original" :catalog="workspace.catalog" :enabled="enabled"
        :stale="editConflict" :locked="busy" @cancel="cancel" @save="save" />
      <ProjectWantedList v-else-if="wanted" :key="wanted" :projects="projects" :enabled="enabled"
        :project-id="wanted === 'selected' ? selected : undefined" :refresh="refresh" @close="showList()" />
      <section v-else-if="current && summary" class="panel" aria-label="Project details">
        <header class="panel-head">
          <div>
            <h2 tabindex="-1">{{ current.name }}</h2>
            <small>{{ current.archived ? 'Archived' : current.workflow?.status === 'completed' ? 'Completed' : 'Active' }} · Priority {{ current.priority }} · Revision {{ current.revision }}</small>
          </div>
          <button v-if="!current.useCommandId || !current.archived" type="button" :disabled="!enabled" @click="edit(current)">
            {{ current.useCommandId ? 'Archive project' : 'Edit project' }}
          </button>
        </header>
        <p v-if="current.workflow" class="notes">
          <strong>{{ statusLabels[current.workflow.status] }}</strong> · {{ useLabels[current.workflow.permanentUse] }}
          <span v-if="current.workflow.status === 'paused'"> · Existing holds stay reserved. This project is off the combined list.</span>
          <span v-if="current.useCommandId"> · {{ current.workflow.permanentUse === 'resale' ? 'Finished item recorded' : 'Materials used' }}</span>
          <span v-else-if="current.workflow.status === 'completed'"> · Planning closed. The quantities below show current availability only.</span>
        </p>
        <p v-if="current.notes" class="notes">{{ current.notes }}</p>
        <ProjectUseRecord v-if="current.useCommandId" :key="controls.workspaceId + ':' + current.useCommandId"
          :project="current" :workspace-id="controls.workspaceId" :ready="ready" @failure="emit('failure', $event)" />
        <div v-else class="summary">
          <strong>{{ summary.required - summary.missing }} of {{ summary.required }} pieces covered ({{ summary.score }}%)</strong>
          <span class="tag" :class="{ held: summary.missing }">{{ summary.missing }} missing</span>
          <button v-if="openPlan(current)" type="button" :disabled="!enabled" @click="showList('selected')">Review wanted list</button>
          <button v-if="openPlan(current)" type="button" :aria-pressed="picking"
            @click="pickList = !pickList">{{ picking ? 'Show requirements' : 'Pick by bin' }}</button>
          <ProjectUse :key="current.id" :project="current" :catalog="workspace.catalog" :locations="workspace.locations" :controls="controls"
            :reviewable="reviewable" :enabled="enabled" :opening-use="snapshot?.openingUseSupported === true"
            :opening-finished="snapshot?.openingFinishedSupported === true" @failure="emit('failure', $event)" />
          <label v-if="!picking"><input v-model="missingOnly" type="checkbox" />Missing items only</label>
        </div>
        <ProjectMaterialCosts v-if="!current.useCommandId" :project="current" :workspace-id="controls.workspaceId" :enabled="enabled"
          @failure="emit('failure', $event)" @refresh="refresh" />
        <ProjectPickList v-if="picking" :key="current.id" :project="current" :locations="workspace.locations" :opening-custody="snapshot?.openingCustodySupported === true"
          :controls="controls" :ready="ready && !reading && !error" @review="reviewRequirement"
          @failure="emit('failure', $event)" @refresh="refresh" />
        <section v-if="!picking && shared.length" class="shared" aria-label="Shared requirements">
          <h3>Shared requirements</h3>
          <p>These plans need the same pieces. Priority sets the review order. Comparing plans does not assign pieces.</p>
          <article v-for="group in shared" :key="group.catalog.id">
            <strong>{{ group.catalog.itemNumber }} · {{ group.catalog.name }}</strong>
            <small>{{ partDescription(group.catalog) }}</small>
            <div class="counts">
              <span>{{ group.required }} required across {{ group.plans.length }} projects</span>
              <span>{{ group.available }} available</span>
              <span v-if="group.held">Includes {{ group.held }} held for these projects</span>
              <strong>{{ group.required - group.available }} short across projects</strong>
            </div>
            <ul>
              <li v-for="plan in group.plans" :key="plan.id">
                <span>Priority {{ plan.priority }} · {{ plan.quantity }} needed</span>
                <b v-if="plan.id === current.id">This project</b>
                <button v-else type="button" :disabled="busy" @click="reviewOther(plan.id)">Review {{ plan.name }}</button>
              </li>
            </ul>
          </article>
        </section>
        <article v-for="line in picking || current.useCommandId ? [] : lines" :key="line.catalog.id" class="line">
          <h3 :id="'requirement-' + line.catalog.id" tabindex="-1">{{ line.catalog.itemNumber }} · {{ line.catalog.name }}</h3>
          <small>{{ partDescription(line.catalog) }}</small>
          <p v-if="line.catalog.revision !== line.currentRevision" class="changed">
            Review catalog change · Saved revision {{ line.catalog.revision }}.
            {{ line.currentRevision ? 'Current revision ' + line.currentRevision + '.' : 'Current catalog entry unavailable.' }} Edit the plan to review.
          </p>
          <div class="counts">
            <span>{{ line.quantity }} required</span>
            <span>{{ line.availableQuantity }} available</span>
            <strong v-if="line.missingQuantity">{{ line.missingQuantity }} missing</strong>
          </div>
          <ProjectPutaway v-if="openPlan(current) && line.missingQuantity" :receipts="line.awaitingPutaway" />
          <ProjectOpeningStock v-if="openPlan(current) && snapshot && line.catalog.itemType === 'part' &&
            line.catalog.colorState === 'known' && line.catalog.revision === line.currentRevision"
            :key="controls.workspaceId + ':opening-stock:' + current.id + ':' + line.catalog.id"
            :project="current" :line="line" :controls="controls" :as-of="snapshot.asOf"
            :ready="ready && !reading && !error && !busy" @failure="emit('failure', $event)" @refresh="refresh" />
          <ProjectOpeningReservations v-if="openPlan(current) && snapshot"
            :key="controls.workspaceId + ':reservations:' + current.id + ':' + line.catalog.id"
            :project="current" :line="line" :controls="controls" :custody="snapshot.openingCustodySupported === true" :catalog="workspace.catalog"
            :ready="ready && !reading && !error && !busy" @failure="emit('failure', $event)"
            @refresh="refresh" />
          <ProjectOpeningHolds v-if="openPlan(current) && snapshot && line.openingClaimQuantity"
            :key="controls.workspaceId + ':' + current.id + ':' + line.catalog.id"
            :project="current" :line="line" :controls="controls" :as-of="snapshot.asOf"
            :ready="ready && !reading && !error" @failure="emit('failure', $event)" @refresh="refresh" />
          <ul v-if="line.bins.length" class="bins" aria-label="Available by bin">
            <li v-for="bin in line.bins" :key="bin.locationId"><a :href="'#locations/' + bin.locationId">{{ bin.code }}</a>
              <b>{{ bin.availableQuantity }}</b></li>
          </ul>
          <button v-if="openPlan(current) && line.catalog.itemType === 'part' && line.catalog.colorState === 'known'"
            type="button" :disabled="!enabled || current.priority > 10 || line.catalog.revision !== line.currentRevision"
            @click="edit(current, line)">Substitute color</button>
          <ProjectHolds v-if="openPlan(current) && snapshot" :line="line" :project="current" :locations="workspace.locations" :catalog="workspace.catalog"
            :controls="controls" :as-of="snapshot.asOf" :ready="ready && !reading && !error"
            @failure="emit('failure', $event)" @refresh="refresh" />
        </article>
        <p v-if="!picking && !current.useCommandId && !lines.length" class="notes">All requirements are covered for this project on its own.</p>
        <ProjectOpeningHistory v-if="snapshot?.openingCustodySupported" :key="'opening-history-' + current.id"
          :workspace-id="controls.workspaceId" :project-id="current.id" :as-of="snapshot.asOf" :ready="ready && !reading && !error"
          @failure="emit('failure', $event)" />
        <ProjectMovements :key="'movements-' + current.id + ':' + current.revision" :ready="ready"
          :workspace-id="controls.workspaceId" :project="current" @failure="emit('failure', $event)" />
        <ProjectHistory :key="'history-' + current.id + ':' + current.revision"
          :workspace-id="controls.workspaceId" :project="current" @failure="emit('failure', $event)" />
        <ProjectColorHistory v-if="current.revision > 1" :key="current.id + ':' + current.revision"
          :workspace-id="controls.workspaceId" :id="current.id" :revision="current.revision" @failure="emit('failure', $event)" />
      </section>
      <section v-else-if="snapshot && !error" class="panel empty">
        <h2 v-if="selected">The linked project is unavailable in this workspace.</h2>
        <h2 v-else>Plan a build</h2>
        <p>Choose a project or start a new one. Add the exact items and quantities to see which bins have pieces available.</p>
      </section>
      <aside class="scope" aria-label="Availability scope">
        <strong v-if="snapshot">{{ error || !ready ? 'Last confirmed' : 'Checked' }} {{ time(snapshot.asOf) }}</strong>
        <p>Coverage is shown for each plan on its own. Shared shortages compare all active plans with current catalog entries. Saving a plan does not hold stock.</p>
        <p>Available counts show free received stock. Coverage also includes this project’s credited receipt holds and verified opening reservations. Historical opening links stay outside coverage.</p>
      </aside>
    </div>
  </div>
</template>

<style scoped>
.plans { display: grid; grid-template-columns: minmax(17rem,.7fr) minmax(0,1.5fr); gap: 1rem; align-items: start; overflow-wrap: anywhere }
.sheet,.filters { display: grid; gap: .75rem; min-width: 0 }
.filters { grid-template-columns: minmax(0,1fr) auto; padding: 0 1rem 1rem }
.sorting { grid-column: 1 / -1 }
.filters input,.filters select { min-width: 0; width: 100% }
ul { list-style: none; margin: 0; padding: 0 }
.queue ul { overflow-y: auto; max-height: 64vh; border-top: 1px solid var(--line) }
.queue li button { width: 100%; display: grid; text-align: left; gap: .35rem; padding: .85rem 1rem; border: 0; border-radius: 0; border-bottom: 1px solid var(--line); white-space: normal; overflow-wrap: anywhere }
.queue li button:focus-visible { outline-offset: -3px }
.queue li button[aria-pressed=true] { background: var(--soft); box-shadow: inset 4px 0 #296144 }
.queue li span,small,.scope { font-size: .87rem; color: var(--muted) }
.queue small { display: block; color: #714711 }
progress { width: 100%; height: .5rem; accent-color: #296144 }
.notes,.queue p { margin: 0; padding: 0 1rem 1rem }
.line,.summary { padding: 1rem; border-top: 1px solid var(--line) }
.summary,.summary label,.counts,.bins,.bins li { display: flex; align-items: center; flex-wrap: wrap; gap: .5rem .85rem }
.summary { background: var(--soft) }
.summary label { margin-left: auto; gap: .4rem; font-size: .9rem }
.summary input { min-height: 0; width: auto }
.line h3,.shared h3 { margin: 0; font-size: 1rem }
.shared { background: #fff7e7; border-top: 1px solid #e6d4ae; padding: 1rem }
.shared p { margin: .25rem 0 0; font-size: .9rem }
.shared article { border-top: 1px solid #e6d4ae; margin-top: .75rem; padding-top: .75rem }
.shared small { display: block }
.shared ul { display: grid; gap: .35rem; margin-top: .65rem }
.shared li { display: flex; flex-wrap: wrap; align-items: center; gap: .45rem 1rem; font-size: .87rem }
.shared li button { max-width: 100%; white-space: normal; overflow-wrap: anywhere }
.changed,.counts strong { color: #834719 }
.counts { margin-top: .6rem; font-variant-numeric: tabular-nums }
.bins { margin-top: .7rem }
.bins li { padding: .3rem .65rem; background: var(--soft); border-radius: .35rem; min-width: 0 }
.bins a { color: #195636; text-underline-offset: 2px }
.scope p { margin: .4rem 0 }
@media(max-width: 930px) {
  .plans { grid-template-columns: minmax(0,1fr) }
  .queue ul { max-height: 35vh }
}
</style>
