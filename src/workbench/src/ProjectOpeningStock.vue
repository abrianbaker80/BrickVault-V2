<script setup lang="ts">
import { nextTick, ref, shallowRef, watch } from 'vue'
import { ContractFailure, explain, read, verifyOpeningRows } from './api'
import { partDescription, type Project, type Requirement } from './buildProjects'
import { time } from './presentation'
import type { components } from './schema'
import * as valid from './validators.cjs'

type Page = components['schemas']['ProjectOpeningStock']
const props = defineProps<{
  project: Project; line: Requirement; workspaceId: string; asOf: string; ready: boolean
}>()
const emit = defineEmits<{ failure: [unknown] }>()
const panel = ref<HTMLElement>()
const page = shallowRef<Page>()
const error = ref('')
const expanded = ref(false)
const request = shallowRef({ after: '', offset: 0, total: 0 })

function verify(result: Page, { after, offset, total }: typeof request.value) {
  const { project, line: { catalog } } = props
  const { matchingPositions, rows, nextAfter } = result
  const left = matchingPositions - offset
  if (result.projectId !== project.id || result.projectRevision !== project.revision ||
      result.catalogId !== catalog.id || result.catalogRevision !== catalog.revision ||
      !Number.isSafeInteger(matchingPositions) || (after && total !== matchingPositions) ||
      rows.length !== Math.min(left, 25) ||
      nextAfter !== (left > 25 ? rows.at(-1)?.position.positionId : null)) throw new ContractFailure()
  verifyOpeningRows(rows.map(row => row.position), new Set())
  let previous = after
  for (const { position } of rows) {
    if (position.positionId <= previous || !position.binQuantity ||
        position.itemNumber !== catalog.itemNumber || position.colorId !== catalog.colorId ||
        (position.condition === 'N' ? 'new' : 'used') !== catalog.condition) throw new ContractFailure()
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
watch(expanded, refresh)
let focusKey: string | undefined
watch([expanded, request, () => props.ready, () => props.asOf], async ([show, cursor, ready], _, cleanup) => {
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
      { headers: { 'X-Workspace-Id': props.workspaceId }, signal: controller.signal })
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
      <p v-if="!ready" role="status">Waiting for current project details…</p>
      <p v-else-if="error" role="alert">Opening stock could not be verified. {{ error }}</p>
      <p v-else-if="!page" role="status">Checking opening stock…</p>
      <template v-else>
        <p role="status">
          <strong v-if="!page.matchingPositions">No exact matches in opening bins.</strong>
          <strong v-else>Positions {{ request.offset + 1 }}–{{ request.offset + page.rows.length }} of {{ page.matchingPositions }}</strong>
          · Checked {{ time(page.asOf) }}
        </p>
        <template v-if="page.rows.length">
          <p>Unclaimed pieces may still be listed for sale. This check leaves holds, shortages and wanted lists unchanged.</p>
          <ul>
            <li v-for="{ position: p, archived, demandReview } in page.rows" :key="p.positionId">
              <div><a :data-control="p.positionId" :href="'#locations/' + p.locationId">{{ p.binCode }}</a> · {{ p.binQuantity }} in bin · Listing {{ p.inventoryId }}</div>
              <div><b>{{ p.unclaimedQuantity }} unclaimed</b> · {{ p.buildQuantity }} held for builds · {{ p.customerQuantity }} reserved for customers</div>
              <div v-if="p.openQuantity > p.binQuantity">{{ p.openQuantity - p.binQuantity }} of the reserved pieces already picked or packed</div>
              <strong v-if="p.countShortageOpen">Count shortage under review</strong>
              <strong v-if="archived">Archived bin</strong>
              <strong v-if="demandReview">Customer demand needs review</strong>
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
