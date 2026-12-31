<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { ContractFailure, explain, read, verifyOpeningRows } from './api'
import { partDescription, protectedFor, type Project, type ProjectControls, type Requirement } from './buildProjects'
import { time } from './presentation'
import ProjectOpeningReservationForm from './ProjectOpeningReservationForm.vue'
import type { components } from './schema'
import * as valid from './validators.cjs'

type Page = components['schemas']['ProjectOpeningStock']
type Row = Page['rows'][number]
const inProject = (p: Row['position']) => (p.projectBins ?? []).reduce((n, bin) => n + bin.quantity, 0)
type Proof = components['schemas']['ProjectOpeningReservationProof']
const props = defineProps<{
  project: Project; line: Requirement; controls: ProjectControls; asOf: string; ready: boolean
}>()
const emit = defineEmits<{ failure: [unknown]; refresh: [] }>()
const panel = ref<HTMLElement>()
const page = shallowRef<Page>()
const error = ref('')
const expanded = ref(false)
const request = shallowRef({ after: '', offset: 0, total: 0 })
const draft = shallowRef<{ project: Project; line: Requirement; position: Row['position']; proof: Proof; maximum: number }>()
const status = ref(''), pending = ref(false)
const now = ref(Date.now())
const room = computed(() => Math.max(0, props.line.quantity - protectedFor(props.line)))
const canReserve = computed(() => props.ready && props.controls.enabled && !props.controls.pending && !error.value &&
  props.line.catalog.revision === props.line.currentRevision && page.value?.projectRevision === props.project.revision &&
  page.value.catalogRevision === props.line.catalog.revision)
const verifiedRows = computed(() => page.value?.rows.filter(row => fresh(row.reservationProof)) ?? [])
const reading = computed(() => !error.value && (!props.ready || !page.value))
const current = computed(() => {
  const reviewed = draft.value
  if (!reviewed || !canReserve.value || reviewed.project.id !== props.project.id || reviewed.project.revision !== props.project.revision ||
      reviewed.line.catalog.id !== props.line.catalog.id || reviewed.line.catalog.revision !== props.line.catalog.revision ||
      reviewed.maximum > room.value) return false
  const p = reviewed.position
  return verifiedRows.value.some(({ position, reservationProof }) =>
    reservationProof?.reviewToken === reviewed.proof.reviewToken && reservationProof.expiresAt === reviewed.proof.expiresAt &&
    position.positionId === p.positionId && position.runId === p.runId &&
    position.locationId === p.locationId && position.binCode === p.binCode && position.inventoryId === p.inventoryId &&
    position.unclaimedQuantity === p.unclaimedQuantity && position.buildQuantity === p.buildQuantity &&
    position.customerQuantity === p.customerQuantity && position.binQuantity === p.binQuantity)
})

function fresh(proof?: Proof) {
  return !!proof && Date.parse(proof.expiresAt) > now.value
}
watch(page, (data, _, cleanup) => {
  now.value = Date.now()
  const deadlines = (data?.rows ?? []).flatMap(row => row.reservationProof ? [Date.parse(row.reservationProof.expiresAt)] : [])
  function tick(): number | undefined {
    now.value = Date.now()
    const next = Math.min(...deadlines.filter(deadline => deadline > now.value))
    return Number.isFinite(next) ? window.setTimeout(() => { timer = tick() }, Math.min(next - now.value + 1, 2_147_483_647)) : undefined
  }
  let timer = tick()
  cleanup(() => { if (timer !== undefined) window.clearTimeout(timer) })
})

function verify(result: Page, { after, offset, total }: typeof request.value) {
  const { project, line: { catalog } } = props
  const { matchingPositions, rows, nextAfter } = result
  const left = matchingPositions - offset
  if (!result.complete || result.projectId !== project.id || result.projectRevision !== project.revision ||
      result.catalogId !== catalog.id || result.catalogRevision !== catalog.revision ||
      !Number.isSafeInteger(matchingPositions) || (after && total !== matchingPositions) ||
      rows.length !== Math.min(left, 25) ||
      nextAfter !== (left > 25 ? rows.at(-1)?.position.positionId : null)) throw new ContractFailure()
  verifyOpeningRows(rows.map(row => row.position), new Set())
  let previous = after
  for (const { position, archived, demandReview, reservationProof } of rows) {
    if (position.positionId <= previous || !(position.binQuantity || inProject(position)) ||
        position.itemNumber !== catalog.itemNumber || position.colorId !== catalog.colorId ||
        (position.condition === 'N' ? 'new' : 'used') !== catalog.condition ||
        (reservationProof && (archived || demandReview || position.countShortageOpen || position.unclaimedQuantity < 1 ||
          !reservationProof.reviewToken || !Number.isFinite(Date.parse(reservationProof.expiresAt))))) throw new ContractFailure()
    previous = position.positionId
  }
}

function refresh() {
  request.value = { after: '', offset: 0, total: 0 }
}
function navigate(result?: Page) {
  // Keep keyboard focus at the start of the results while the controls are replaced.
  panel.value?.focus()
  if (result?.nextAfter) request.value = {
    after: result.nextAfter, offset: request.value.offset + result.rows.length, total: result.matchingPositions
  }
  else refresh()
}
function open(position: Row['position'], proof?: Proof) {
  now.value = Date.now()
  if (!canReserve.value || !proof || !fresh(proof) || !room.value) return
  status.value = ''; pending.value = false
  draft.value = { project: props.project, line: props.line, position, proof,
    maximum: Math.min(position.unclaimedQuantity, room.value) }
}
async function close() {
  const id = draft.value?.position.positionId
  draft.value = undefined
  await nextTick()
  const button = panel.value?.querySelector<HTMLButtonElement>('[data-control="reserve-' + id + '"]')
  if (button && !button.disabled) button.focus()
  else panel.value?.focus()
}
function reserved() {
  status.value = 'Opening pieces reserved for this project.'
  void close()
  emit('refresh')
}
function awaiting() {
  pending.value = true
  void close()
}
watch(expanded, refresh)
let focusKey: string | undefined
watch([expanded, request, () => props.ready, () => props.asOf, () => props.project.revision, () => props.line.catalog.revision],
  async ([show, cursor, ready], _, cleanup) => {
  // Workspace polling must retire the old quantities without dropping focus to the document.
  const focused = document.activeElement
  if (!show || !panel.value?.contains(focused)) focusKey = undefined
  else if (focused instanceof HTMLElement && focused !== panel.value) {
    focusKey = focused.dataset.control
    panel.value.focus({ preventScroll: true })
  }
  error.value = ''
  page.value = undefined
  if (!ready || !show) return
  const controller = new AbortController()
  cleanup(() => controller.abort())
  const { project, line: { catalog } } = props
  const query = new URLSearchParams({ projectRevision: String(project.revision),
    catalogId: catalog.id, catalogRevision: String(catalog.revision) })
  if (cursor.after) query.set('after', cursor.after)
  try {
    const result = await read('build-projects/' + project.id + '/opening-stock?' + query, valid.ProjectOpeningStock,
      { headers: { 'X-Workspace-Id': props.controls.workspaceId, 'X-BrickVault-Project-Opening-Reservations': '1' }, signal: controller.signal })
    if (controller.signal.aborted) return
    verify(result, cursor)
    page.value = result
    await nextTick()
    if (controller.signal.aborted) return
    if (focusKey && panel.value && document.activeElement === panel.value) {
      const controls = panel.value.querySelectorAll<HTMLElement>('[data-control]')
      Array.from(controls).find(el => el.dataset.control === focusKey)?.focus({ preventScroll: true })
    }
    focusKey = undefined
  } catch (reason) {
    if (controller.signal.aborted) return
    error.value = explain(reason)
    emit('failure', reason)
  }
})
</script>

<template>
  <div class="opening">
    <button type="button" :aria-expanded="expanded" :aria-describedby="'requirement-' + line.catalog.id"
      :disabled="!ready && !expanded" @click="expanded = !expanded">
      {{ expanded ? 'Hide opening stock' : 'Check opening stock' }}
    </button>
    <section v-if="expanded" ref="panel" tabindex="-1"
      :aria-label="'Opening stock for ' + line.catalog.itemNumber + ' · ' + partDescription(line.catalog)">
      <p v-if="status" role="status">{{ status }}</p>
      <p v-if="pending && controls.pending" role="status">This reservation is pending confirmation. Use Pending confirmations to retry the original command.</p>
      <p v-if="!ready" role="status">Waiting for current project details…</p>
      <p v-else-if="error" role="alert">Opening stock could not be verified. {{ error }}</p>
      <p v-else-if="!page" role="status">Checking opening stock…</p>
      <template v-else>
        <p role="status">
          <strong v-if="!page.matchingPositions">No exact matches in opening bins.</strong>
          <strong v-else>Positions {{ request.offset + 1 }}–{{ request.offset + page.rows.length }} of {{ page.matchingPositions }}</strong>
          · Checked {{ time(page.asOf) }}
        </p>
        <p v-if="!verifiedRows.length">No verified off-sale stock on this page.</p>
        <p v-else-if="!room">This requirement has no room for another reservation.</p>
        <template v-if="page.rows.length">
          <p>Unclaimed pieces may still be listed for sale. A reservation requires a current off-sale review and an exact bin confirmation.</p>
          <ul role="list">
            <li v-for="{ position: p, archived, demandReview, reservationProof } in page.rows" :key="p.positionId">
              <div><a :data-control="p.positionId" :href="'#locations/' + p.locationId">{{ p.binCode }}</a> · {{ p.binQuantity }} in bin · Listing {{ p.inventoryId }}</div>
              <div><b>{{ p.unclaimedQuantity }} unclaimed</b> · {{ p.buildQuantity - inProject(p) }} held for builds · {{ p.customerQuantity }} reserved for customers</div>
              <div v-for="bin in p.projectBins" :key="bin.holdId">{{ bin.quantity }} checked out to <a :href="'#locations/' + bin.locationId">{{ bin.binCode }}</a></div>
              <div v-if="p.openQuantity > p.binQuantity + inProject(p)">{{ p.openQuantity - p.binQuantity - inProject(p) }} of the reserved pieces already picked or packed</div>
              <strong v-if="p.countShortageOpen">Count shortage under review</strong>
              <strong v-if="archived">Archived bin</strong>
              <strong v-if="demandReview">Customer demand needs review</strong>
              <div v-if="fresh(reservationProof)" class="actions">
                <span>Verified off-sale stock</span>
                <button type="button" :data-control="'reserve-' + p.positionId" :disabled="!canReserve || !room" @click="open(p, reservationProof)">Reserve opening pieces</button>
              </div>
            </li>
          </ul>
        </template>
      </template>
      <div v-if="page || error" class="actions">
        <button type="button" data-control="refresh" @click="navigate()">
          {{ error ? 'Retry opening stock' : request.offset ? 'Refresh from start' : 'Refresh opening stock' }}
        </button>
        <button v-if="page?.nextAfter" type="button" data-control="next" @click="navigate(page)">Next positions</button>
      </div>
    </section>
    <ProjectOpeningReservationForm v-if="draft" action="hold" :project="draft.project" :line="draft.line" :position="draft.position"
      :proof="draft.proof" :maximum="draft.maximum" :controls="controls" :current="current" :reading="reading"
      @close="close" @saved="reserved" @pending="awaiting" />
  </div>
</template>

<style scoped>
.opening { margin-block: .55rem; overflow-wrap: anywhere }
section { background: var(--soft); padding: .75rem; margin-top: .4rem }
section,ul,li { display: grid; gap: .5rem; min-width: 0 }
ul,p { list-style: none; margin: 0; padding: 0 }
li { border-top: 1px solid var(--line); padding-top: .5rem; gap: .25rem }
a { font-weight: 700; color: #195636; padding-block: .25rem }
li strong { color: #714711 }
.actions { display: flex; gap: .5rem; flex-wrap: wrap }
</style>
