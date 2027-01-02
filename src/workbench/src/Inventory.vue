<script setup lang="ts">
import FinishedInspectionSummary from './FinishedInspectionSummary.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { api, ContractFailure, explain } from './api'
import type { RecountSelection, StockPage, StockQuery, TransferControls, Workspace } from './api'
import { label, time } from './presentation'
import PositionInspector from './PositionInspector.vue'
import ReceiptLotInspector from './ReceiptLotInspector.vue'
import RecountPreview from './RecountPreview.vue'
import RecountWork from './RecountWork.vue'
import PartOut from './PartOut.vue'
import SetInspection from './SetInspection.vue'
import { contentLabel, positionContents } from './setContents'
import { partDescription } from './buildProjects'
import SavedStockNotes from './SavedStockNotes.vue'
import OpeningRegisterRow from './OpeningRegisterRow.vue'
import OpeningCount from './OpeningCount.vue'
import FinishedStockDetails from './FinishedStockDetails.vue'
import FinishedDrafts from './FinishedDrafts.vue'
import FinishedTransfer from './FinishedTransfer.vue'

const props = defineProps<{ actor: string; workspace: Workspace; connected: boolean; controls: TransferControls; csrf: string }>()
const emit = defineEmits<{ failure: [reason: unknown]; refresh: [] }>()
const search = ref<HTMLInputElement>()
const host = ref<HTMLElement>()
const inspector = ref<HTMLElement>()
const narrow = ref(true)
// Changing the inspector element unmounts its children. Keep the open transfer
// mounted through a resize, then apply the latest layout when it closes.
const transferLayout = ref<boolean>()
const compact = computed(() => transferLayout.value ?? narrow.value)
const term = ref('')
const type = ref<StockQuery['itemType']>()
const bin = ref('')
const finishedReview = ref(false)
const finishedExceptions = ref(false)
const finishedFilter = computed(() => finishedReview.value || finishedExceptions.value)
const criteria = shallowRef<StockQuery>({})
const starts = ref<string[]>([''])
const after = computed(() => starts.value[starts.value.length - 1])
const result = shallowRef<StockPage | null>(null)
type FinishedPosition = NonNullable<StockPage['finished']>['rows'][number]
const rows = computed(() => {
  const receipts = (result.value?.rows ?? []).map(({ layer, location }) =>
    ({ id: layer.placementId, layer, location, opening: null, finished: null }))
  const admitted = (result.value?.opening?.rows ?? []).map(opening =>
    ({ id: opening.positionId, layer: null, location: null, opening, finished: null }))
  const finished = (result.value?.finished?.rows ?? []).map(row =>
    ({ id: row.positionId, layer: null, location: null, opening: null, finished: row }))
  // Canonical UUID text sorts in PostgreSQL byte order without locale rules.
  return [...receipts, ...admitted, ...finished].sort((a, b) => a.id < b.id ? -1 : a.id > b.id ? 1 : 0)
})
const error = ref('')
const loading = ref(false)
const lotRoute = () => location.hash.startsWith('#inventory/lot/') ? location.hash.slice('#inventory/lot/'.length).toLowerCase() : ''
const recountRoute = () => {
  const hash = location.hash
  if (hash === '#inventory/recounts') return 'queue'
  if (hash.startsWith('#inventory/recounts/')) return hash.slice('#inventory/recounts/'.length).toLowerCase()
  return ''
}
const partOutRoute = () => {
  const match = /^#inventory\/part-out\/([a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12})(?:\/([a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}))?$/i.exec(location.hash)
  return match ? {source:match[1].toLowerCase(),receipt:match[2]?.toLowerCase()} : undefined
}
const partOut = ref(partOutRoute())
const setInspectionRoute = () => {
  const match = /^#inventory\/set-contents\/([a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12})(?:\/([a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}))?$/i.exec(location.hash)
  return match ? { position: match[1].toLowerCase(), receipt: match[2]?.toLowerCase() } : undefined
}
const setInspection = ref(setInspectionRoute())
const openingCountRoute = () => {
  const match = /^#inventory\/opening-count\/([a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12})(?:\/([a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}))?$/i.exec(location.hash)
  return match ? { position: match[1].toLowerCase(), command: match[2]?.toLowerCase() } : undefined
}
const openingCount = ref(openingCountRoute())
const recountView = ref(recountRoute())
const checked = ref(new Map<string, (typeof rows.value)[number]['opening']>())
const eligibleRows = computed(() => rows.value.filter(row => !row.finished && !row.opening?.projectId))
const containsProjectStock = computed(() => (result.value?.opening?.matchingProjectPositions ?? 0) > 0)
const containsFinished = computed(() => (result.value?.finished?.matchingPositions ?? 0) > 0)
const selectedOnPage = computed(() => eligibleRows.value.filter(row => checked.value.has(row.id)).length)
const outsidePage = computed(() => checked.value.size - selectedOnPage.value)
const pageSelected = computed(() => eligibleRows.value.length > 0 && selectedOnPage.value === eligibleRows.value.length)
const searchPending = computed(() => term.value.trim() !== (criteria.value.q || ''))
const lastRead = computed(() => !props.connected || loading.value || Boolean(error.value))
const canCount = computed(() => props.controls.enabled && result.value?.complete && !lastRead.value)
const canSelect = computed(() => !finishedFilter.value && canCount.value && !searchPending.value)
const canSelectPage = computed(() => canSelect.value && eligibleRows.value.length > 0)
const preview = shallowRef<{ selected: RecountSelection; filter: StockQuery; route: string }>()
const previewButton = ref<HTMLButtonElement>()
const canPreview = computed(() => canSelect.value && !!result.value &&
  (checked.value.size > 0 || (!containsFinished.value && !containsProjectStock.value && result.value.matchingPositions > 0 &&
    (!result.value.opening || result.value.matchingUnits > 0))))
function toggleSelection(id: string) {
  if (!canSelect.value) return
  const row = eligibleRows.value.find(row => row.id === id)
  if (row && !checked.value.delete(id)) checked.value.set(id, row.opening)
}
function selectPage(include: boolean) {
  if (!canSelectPage.value) return
  for (const row of eligibleRows.value) {
    if (!include) checked.value.delete(row.id)
    // An earlier selection retains its original opening evidence for preview.
    else if (!checked.value.has(row.id)) checked.value.set(row.id, row.opening)
  }
}
function openPreview() {
  if (!canPreview.value) return
  preview.value = { selected:new Map(checked.value), filter:{...criteria.value}, route:location.hash }
}
async function closePreview() {
  const issuingRoute = preview.value?.route
  preview.value = undefined
  await nextTick()
  if (location.hash !== issuingRoute || document.querySelector('dialog[open]')) return
  const opener = previewButton.value
  if (opener && !opener.disabled) opener.focus()
  else search.value?.focus()
}
const routeId = () => !openingCountRoute() && !partOutRoute() && !setInspectionRoute() && !recountRoute() && !location.hash.startsWith('#inventory/lot/') && location.hash.startsWith('#inventory/')
  ? location.hash.slice('#inventory/'.length).toLowerCase() : ''
const selected = ref(routeId())
const selectedLot = ref(lotRoute())
const inspectorOpen = computed(() => Boolean(selected.value || selectedLot.value))
const finishedId = computed(() => /^finished\/([a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12})$/.exec(selected.value)?.[1])
const finishedPosition = shallowRef<FinishedPosition>()
const draftSupported = ref(false)
const lossDecision = shallowRef<{ position: FinishedPosition; allowed: boolean }>()
watch(finishedId, () => { transferLayout.value = undefined })
const positionError = ref(''), positionLoading = ref(false), retryPosition = ref(0)
const inspectorTitle = computed(() => selectedLot.value ? 'Receipt lot inspector' :
  finishedId.value ? 'Finished item inspector' : 'Position inspector')
const historyView = ref<'all' | 'transfers'>('all')
const previousPosition = ref<string>(history.state?.timelineTo === selected.value ? history.state.timelineFrom : '')
const lotFrom = ref<string>(history.state?.lotTo === selectedLot.value ? history.state.lotFrom : '')
const positionFromLot = ref<string>(history.state?.lotPosition === selected.value ? history.state.returnLot : '')
const filters = computed(() => Boolean(criteria.value.q || criteria.value.itemType || criteria.value.locationId || criteria.value.finishedReview || criteria.value.finishedExceptions))
const totalsKnown = computed(() => result.value?.complete === true)
const itemTypes: NonNullable<StockQuery['itemType']>[] = ['part','set','minifigure','book','gear','instruction','original-box','catalog']
let observer: ResizeObserver | undefined

function apply() {
  criteria.value = { q: term.value.trim(), itemType: type.value, locationId: bin.value,
    finishedReview: finishedReview.value || undefined, finishedExceptions: finishedExceptions.value || undefined }
  starts.value = ['']
}
function filterFinished(scope: 'review' | 'exceptions', selected: boolean) {
  finishedReview.value = selected && scope === 'review'
  finishedExceptions.value = selected && scope === 'exceptions'
  apply()
}
function clear() {
  term.value = ''; type.value = undefined; bin.value = ''; finishedReview.value = false; finishedExceptions.value = false
  apply()
  search.value?.focus()
}
let scope = ''
// A session refresh replaces controls before the directory read completes.
// Watch the query value through a getter. A direct shallow ref would force
// the multi-source watcher to run even when these five inputs are unchanged.
watch([() => criteria.value, after, () => props.workspace.asOf, () => props.connected, () => props.controls.workspaceId] as const,
  async ([query, cursor, , connected, workspaceId], previous, onCleanup) => {
    let active = true
    onCleanup(() => { active = false })
    if (previous[4] !== undefined && previous[4] !== workspaceId) {
      checked.value.clear()
      preview.value = undefined
      starts.value = ['']
      if (cursor) return
    }
    const key = JSON.stringify([workspaceId, query, cursor])
    if (scope !== key) result.value = null
    scope = key
    error.value = ''; loading.value = connected
    if (!connected) return
    try {
      const data = await api.positions({ ...query, after: cursor || undefined, limit: 25 }, workspaceId)
      if (active) result.value = data
    } catch (reason) {
      if (active) { error.value = explain(reason); emit('failure', reason) }
    } finally { if (active) loading.value = false }
  }, { immediate: true })

// A finished unit has its own record. Receipt links must make only the
// original timeline or transfer read, including partial and failed reads.
watch([finishedId, () => props.controls.workspaceId, () => props.workspace.asOf,
  () => props.connected, retryPosition] as const,
  async ([id, workspaceId, , connected], [previousId, previousWorkspace], onCleanup) => {
    let active = true
    onCleanup(() => { active = false })
    positionError.value = ''
    if (id !== previousId || workspaceId !== previousWorkspace) finishedPosition.value = undefined
    positionLoading.value = !!id && connected
    if (!id || !connected) return
    try {
      const page = await api.positions({ positionId: id, limit: 1 }, workspaceId)
      if (!active) return
      const finished = page.finished?.rows[0]
      if (!page.complete || !finished || finished.positionId !== id) throw new ContractFailure()
      draftSupported.value = page.finishedDraftsSupported
      finishedPosition.value = finished
    } catch (reason) {
      if (active) { positionError.value = explain(reason); emit('failure', reason) }
    } finally { if (active) positionLoading.value = false }
  }, { immediate: true })

function refreshFinished() {
  retryPosition.value++
  emit('refresh')
}

function countOpening(positionId: string) {
  if (!canCount.value || !result.value?.opening?.rows.some(row => row.positionId === positionId)) return
  window.location.hash = 'inventory/opening-count/' + positionId
}
async function closeOpeningCount() {
  const position = openingCount.value?.position
  openingCount.value = undefined
  const origin = history.state?.recountOrigin
  if (origin?.workspace === props.controls.workspaceId && origin.count === location.hash &&
      /^#inventory\/recounts(?:\/[a-f0-9-]{36})?$/.test(origin.route)) {
    history.replaceState({ ...history.state, recountOrigin: null }, '', origin.route)
    routeChanged()
    await nextTick()
    document.querySelector<HTMLElement>('.recount-work h2')?.focus()
    return
  }
  history.replaceState(history.state, '', '#inventory')
  await nextTick()
  const button = host.value?.querySelector<HTMLButtonElement>('[data-opening-position="' + position + '"] button')
  if (button && !button.disabled) button.focus()
  else search.value?.focus()
}
function inspect(id: string) {
  const oldURL = location.href
  const notify = !!finishedId.value || id.startsWith('finished/')
  selected.value = id
  previousPosition.value = ''
  selectedLot.value = ''
  positionFromLot.value = ''
  history.replaceState({ ...history.state, timelineFrom: '', timelineTo: '', lotPosition: '', returnLot: '' }, '', '#inventory/' + id)
  if (notify && oldURL !== location.href) window.dispatchEvent(new HashChangeEvent('hashchange', { oldURL, newURL: location.href }))
}
function inspectRelated(id: string) {
  const from = selected.value
  history.pushState({ ...history.state, timelineFrom: from, timelineTo: id }, '', '#inventory/' + id)
  previousPosition.value = from
  selected.value = id
}
function inspectLot(id: string) {
  history.pushState({ ...history.state, lotFrom: selected.value, lotTo: id }, '', '#inventory/lot/' + id)
  routeChanged()
}
function inspectFromLot(id: string) {
  history.pushState({ ...history.state, timelineFrom: '', timelineTo: '', lotPosition: id, returnLot: selectedLot.value },
    '', '#inventory/' + id)
  routeChanged()
}
async function close() {
  const oldURL = location.href
  const notify = !!finishedId.value
  const id = finishedId.value || selected.value || lotFrom.value
  selected.value = ''
  selectedLot.value = ''
  history.replaceState(history.state, '', '#inventory')
  if (notify) window.dispatchEvent(new HashChangeEvent('hashchange', { oldURL, newURL: location.href }))
  await nextTick()
  const button = host.value?.querySelector<HTMLElement>('[data-position="' + CSS.escape(id) + '"]')
  if (button) button.focus()
  else search.value?.focus()
}
function routeChanged() {
  openingCount.value = openingCountRoute()
  if (openingCount.value && recountView.value) {
    const route = '#inventory/recounts' + (recountView.value === 'queue' ? '' : '/' + recountView.value)
    history.replaceState({ ...history.state, recountOrigin: {
      workspace: props.controls.workspaceId, count: location.hash, route
    } }, '', location.hash)
  }
  partOut.value = partOutRoute()
  setInspection.value = setInspectionRoute()
  recountView.value = recountRoute()
  preview.value = undefined
  selected.value = routeId()
  selectedLot.value = lotRoute()
  previousPosition.value = history.state?.timelineTo === selected.value ? history.state.timelineFrom : ''
  lotFrom.value = history.state?.lotTo === selectedLot.value ? history.state.lotFrom : ''
  positionFromLot.value = history.state?.lotPosition === selected.value ? history.state.returnLot : ''
}
function keyboard(event: KeyboardEvent) {
  if (event.key === '/' && !event.ctrlKey && !event.altKey && !event.metaKey &&
      !(event.target as HTMLElement).closest('input,textarea,select,dialog,[contenteditable=true]') &&
      !document.querySelector('dialog[open]')) {
    event.preventDefault(); search.value?.focus()
  }
}
watch([inspector, selected, selectedLot], async () => {
  await nextTick()
  if (inspector.value instanceof HTMLDialogElement && !inspector.value.open) inspector.value.showModal()
  else inspector.value?.querySelector<HTMLButtonElement>('button')?.focus()
}, { flush: 'post' })
watch(host, element => {
  observer?.disconnect()
  if (!element) return
  narrow.value = element.clientWidth < 920
  observer = new ResizeObserver(([entry]) => { narrow.value = entry.contentRect.width < 920 })
  observer.observe(element)
}, { flush: 'post' })
onMounted(() => {
  window.addEventListener('hashchange', routeChanged)
  window.addEventListener('keydown', keyboard)
})
onBeforeUnmount(() => {
  observer?.disconnect()
  window.removeEventListener('hashchange', routeChanged)
  window.removeEventListener('keydown', keyboard)
})
</script>
<template>
  <PartOut v-if="partOut" :csrf="csrf" :actor="actor" :key="[controls.workspaceId,partOut.source,partOut.receipt].join('/')" :source="partOut.source" :receipt-id="partOut.receipt" :workspace="workspace" :connected="connected" :controls="controls" @failure="emit('failure',$event)" @refresh="emit('refresh')" />
  <SetInspection v-else-if="setInspection" :key="[controls.workspaceId,setInspection.position,setInspection.receipt].join('/')"
    :position="setInspection.position" :receipt-id="setInspection.receipt" :workspace="workspace" :connected="connected" :controls="controls" @failure="emit('failure',$event)" />
  <RecountWork v-else-if="recountView" :key="controls.workspaceId + '/' + recountView" :route="recountView"
    :workspace-id="controls.workspaceId" :as-of="workspace.asOf" :state="connected ? 'ready' : 'unavailable'" @failure="emit('failure',$event)" />
  <template v-else>
  <div class="metrics inventory-metrics" role="group" :aria-label="lastRead ? 'Last received matching totals' : 'Matching inventory totals'">
    <div v-if="finishedReview" class="review-total"><span>Matching finished items awaiting review</span>
      <strong>{{ totalsKnown ? result?.matchingPositions : '—' }}</strong>
      <small>Transfers are on hold for these items. The recorded stock and cost are unchanged.</small></div>
    <div v-else><span>{{ finishedExceptions ? 'Lost or quarantined items' : 'Matching positions' }}</span><strong>{{ totalsKnown ? result?.matchingPositions : '—' }}</strong>
      <small v-if="totalsKnown && result?.opening">{{ result.opening.matchingPositions }} from opening stock</small>
      <small v-if="totalsKnown && finishedExceptions">{{ result?.finished?.matchingLost ?? 0 }} lost</small>
      <small v-else-if="totalsKnown && containsFinished">{{ result?.finished?.matchingPositions }} from finished builds</small></div>
    <div v-if="!finishedReview"><span>{{ finishedExceptions ? 'In quarantine' : 'Units in matching positions' }}</span><strong>{{ totalsKnown ? result?.matchingUnits : '—' }}</strong>
      <small v-if="totalsKnown && result?.opening">{{ result.opening.matchingUnits }} from opening stock in bins</small></div>
  </div>
  <div ref="host" class="register-workspace" :class="{ docked: inspectorOpen && !compact }">
    <section class="panel inventory-register" role="region" aria-label="Stock register">
      <header class="panel-head"><h2>Stock register</h2>
        <span v-if="result" class="count">Stock read {{ time(result.asOf) }}</span></header>
      <form class="inventory-filters" aria-label="Inventory search" @submit.prevent="apply">
        <label class="search"><span class="lens" aria-hidden="true"></span>
          <input ref="search" v-model="term" type="search" maxlength="160" aria-label="Search stock positions"
            :placeholder="finishedFilter ? 'Item, bin, project or ID' : 'Item, bin, listing, purchase, delivery or ID'" /><kbd aria-hidden="true">/</kbd></label>
        <label>Item type<select v-model="type" @change="apply"><option :value="undefined">All types</option>
          <option v-for="t in itemTypes" :key="t" :value="t">{{ label(t) }}</option></select></label>
        <label>Bin<select v-model="bin" @change="apply"><option value="">All bins</option>
          <option v-if="bin && !workspace.locations.some(loc => loc.id === bin)" :value="bin">Previously selected bin</option>
          <option v-for="loc in workspace.locations" :key="loc.id" :value="loc.id">{{ loc.code }} · {{ loc.name }}</option></select></label>
        <button type="submit">Search</button><button v-if="filters" type="button" @click="clear">Clear filters</button>
      </form>
      <p v-if="searchPending" class="inventory-note">Submit the search to update these results.</p>
      <p v-if="error || !connected" role="status" class="warning inventory-note">
        {{ error || 'The workspace is disconnected.' }} {{ result ? 'Showing the last stock read.' : 'Stock totals are unavailable.' }}
      </p>
      <p v-else-if="loading" role="status" class="inventory-note">{{ result ? 'Refreshing stock positions…' : 'Reading stock positions…' }}</p>
      <p v-if="result && !result.complete" role="status" class="warning inventory-note">Partial stock read. Matching totals are unavailable.</p>
      <div class="recount-actions">
        <a href="#inventory/recounts">Recount queue</a>
        <label class="select-page">
          <input :checked="finishedReview" type="checkbox" @change="filterFinished('review', ($event.target as HTMLInputElement).checked)" />
          Finished items awaiting review
        </label>
        <label class="select-page">
          <input :checked="finishedExceptions" type="checkbox" @change="filterFinished('exceptions', ($event.target as HTMLInputElement).checked)" />
          Lost or quarantined finished items
        </label>
        <span v-if="finishedFilter && checked.size" aria-live="polite">{{ checked.size }} recount {{ checked.size === 1 ? 'selection' : 'selections' }} kept outside this view</span>
        <template v-if="!finishedFilter">
          <label class="select-page">
            <input type="checkbox" :disabled="!canSelectPage" :checked="pageSelected"
              :indeterminate="selectedOnPage > 0 && !pageSelected"
              @change="selectPage(($event.target as HTMLInputElement).checked)" />
            {{ containsFinished || containsProjectStock ? 'Select eligible positions on this page for recount' : 'Select this page for recount' }}
          </label>
          <button ref="previewButton" :disabled="!canPreview" @click="openPreview">Preview recount</button>
          <span v-if="checked.size" aria-live="polite">{{ checked.size }} selected · {{ outsidePage }} outside this page</span>
          <button v-if="checked.size" @click="checked.clear()">Clear selection</button>
        </template>
      </div>
      <p v-if="result?.opening" class="inventory-note">Count opening stock one position at a time. A recount can include both opening stock and receipt positions.</p>
      <p v-if="containsProjectStock" class="inventory-note">Select individual positions for recount. Inspect checked-out pieces in Projects.</p>
      <p v-if="finishedExceptions && containsFinished" class="inventory-note">Open a lost item to record its recovery. Inspect quarantined items before release.</p>
      <p v-else-if="finishedReview && containsFinished" class="inventory-note">Open an item to review its count and record a physical recheck.</p>
      <p v-else-if="containsFinished" class="inventory-note">Recounts include selected receipt and opening positions. Finished items require separate review.</p>
      <div v-if="result && rows.length" class="table-wrap">
        <table class="position-table" :class="{ 'review-list': finishedFilter }"><caption class="sr">Stock positions</caption>
          <thead><tr><th scope="col">Catalog item</th><th scope="col" class="bin-col">Bin</th><th scope="col" class="receipt-col">{{ result.opening || containsFinished ? 'Source' : 'Receipt' }}</th><th scope="col">Stock</th></tr></thead>
          <tbody><template v-for="{ id, layer, location, opening, finished } in rows" :key="id">
          <OpeningRegisterRow v-if="opening" :row="opening" :count-disabled="!canCount" @count="countOpening(id)"
            :checked="checked.has(id)" :selection-disabled="!canSelect" @select="toggleSelection(id)" />
          <tr v-else-if="finished" :class="{ inspecting: id === finishedId }">
            <td>
              <a class="row-link" :data-position="id" :href="'#inventory/finished/' + id" :aria-current="id === finishedId || undefined"
                :aria-label="'Inspect finished item ' + finished.catalog.name + ' in ' + (finished.buyer?.parcelLabel ?? finished.buyer?.toteCode ?? finished.binCode) + ', position ' + id"
                @click.exact.prevent="inspect('finished/' + id)"><strong>{{ finished.catalog.name }}</strong>
                <small>{{ finished.catalog.itemNumber }} · {{ partDescription(finished.catalog) }}</small></a>
              <small v-if="finished.buyer?.toteCode" class="bin-short"><template v-if="finished.buyer.parcelLabel">Parcel {{ finished.buyer.parcelLabel }} / source tote </template><template v-else>Tote </template>{{ finished.buyer.toteCode }} · Source bin {{ finished.binCode }}</small>
              <small v-else class="bin-short">{{ finished.disposition?.state === 'lost' ? 'Last bin' : 'Bin' }} {{ finished.binCode }}</small>
              <small v-if="finished.setContents">{{ contentLabel(finished.setContents) }}</small>
              <small class="receipt-short"><a :href="'#projects/' + finished.projectId">Posted costs for {{ finished.projectName }}</a></small>
            </td>
            <td class="bin-col"><span v-if="finished.buyer?.toteCode"><template v-if="finished.buyer.parcelLabel">Parcel {{ finished.buyer.parcelLabel }} / source tote </template><template v-else>Tote </template>{{ finished.buyer.toteCode }} · Source bin </span><span v-else-if="finished.disposition?.state === 'lost'">Last bin </span>{{ finished.binCode }}</td>
            <td class="receipt-col"><a :href="'#projects/' + finished.projectId">Posted costs for {{ finished.projectName }}</a></td>
            <td>
              <strong v-if="finished.disposition?.state === 'lost'">Lost · 0 on hand</strong>
              <strong v-else-if="finished.disposition?.state === 'quarantined' || (finished.returnOrderId && finished.inspection?.reviewRequired)">1 in quarantine</strong>
              <strong v-else-if="!finished.inspection?.reviewRequired">1 on hand</strong>
              <FinishedInspectionSummary v-if="finished.inspection" :inspection="finished.inspection" :disposition="finished.disposition" />
              <small v-if="finished.buyer">Reserved for <a :href="'#order-discovery/' + finished.buyer.orderId + '/customer-demand'">order {{ finished.buyer.orderId }}</a><span v-if="finished.buyer.review"> · Under review</span></small>
              <small v-else-if="finished.draft?.action === 'create'">{{ finished.inspection?.current && finished.inspection.reviewRequired ? 'Draft backing suspended' : 'Backs one draft offer' }}</small>
              <small v-else-if="finished.returnOrderId">Unlisted · Returned from <a :href="'#fulfillment/' + finished.returnOrderId + '/custody'">order {{ finished.returnOrderId }}</a></small>
              <small v-else>Unlisted finished item</small>
            </td>
          </tr>
          <tr v-else-if="layer && location" :class="{ inspecting: layer.placementId === selected }">
            <td><label class="recount-check"><input type="checkbox" :checked="checked.has(layer.placementId)" :disabled="!canSelect"
              :aria-label="'Select position '+layer.placementId+' for recount · '+layer.currentCatalog.name+' in '+location.code" @change="toggleSelection(id)" /></label>
              <button class="row-link" :data-position="layer.placementId"
              :aria-label="'Inspect ' + layer.currentCatalog.name + ' in ' + location.code + ', position ' + layer.placementId" :aria-current="layer.placementId === selected || undefined"
              @click="inspect(layer.placementId)"><strong>{{ layer.currentCatalog.name }}</strong>
              <small>{{ label(layer.currentCatalog.itemType) }} · {{ layer.currentCatalog.itemNumber }}{{ layer.currentCatalog.variant ? ' · ' + layer.currentCatalog.variant : '' }}</small></button>
              <small class="bin-short">Bin {{ location.code }}</small>
              <small v-if="positionContents(layer)">{{ positionContents(layer) }}</small>
              <SavedStockNotes v-if="layer.stockNotes" :notes="layer.stockNotes" />
              <small class="receipt-short">{{ layer.purchaseReference }} · {{ layer.deliveryReference }}</small>
              <small v-if="layer.catalogRevision !== layer.currentCatalog.revision" class="identity-note">Catalog revision changed</small></td>
            <td class="bin-col">{{ location.code }}</td><td class="receipt-col">{{ layer.purchaseReference }}<small>{{ layer.deliveryReference }}</small></td>
            <td><strong>{{ layer.quantity }} on hand</strong><small>{{ layer.backedQuantity }} backed</small><small v-if="layer.quarantinedQuantity">{{ layer.quarantinedQuantity }} quarantined</small></td>
          </tr></template></tbody></table>
      </div>
      <div v-else-if="result && !lastRead && result.complete" class="empty">
        <strong>{{ after && result.matchingPositions ? 'No positions remain on this page.'
          : finishedExceptions ? 'No lost or quarantined finished items match this search.'
          : finishedReview ? 'No finished items awaiting review match this search.'
          : filters ? 'No matching stock positions.' : 'No current stock positions.' }}</strong>
      </div>
      <div v-if="result || after" class="inventory-paging">
        <span class="count" aria-live="polite">{{ result ? rows.length + ' shown' : 'Page unavailable' }} · Page {{ starts.length }}</span>
        <button :disabled="starts.length === 1 || !connected || loading" @click="starts = starts.slice(0, -1)">Previous</button>
        <button :disabled="!connected || loading || !!error || !result?.complete || !result.nextAfter" @click="result?.nextAfter && starts.push(result.nextAfter)">Next</button>
      </div>
    </section>
    <component v-if="inspectorOpen" :is="compact ? 'dialog' : 'aside'" ref="inspector" class="panel inspector"
      aria-labelledby="position-title" @cancel.prevent="close" @keydown.esc.prevent="close">
      <header class="panel-head"><h2 id="position-title">{{ inspectorTitle }}</h2>
        <button class="close" :aria-label="'Close ' + inspectorTitle.toLowerCase()" @click="close">×</button></header>
      <template v-if="selectedLot">
        <p v-if="lotFrom" class="previous-position"><a :href="'#inventory/' + lotFrom">Return to opening position</a></p>
        <ReceiptLotInspector :key="selectedLot" :id="selectedLot" :as-of="workspace.asOf" :connected="connected"
          @failure="emit('failure', $event)" @inspect="inspectFromLot" />
      </template>
      <template v-else>
        <p class="previous-position" v-if="previousPosition"><a :href="'#inventory/' + previousPosition">Return to previous position timeline</a></p>
        <p class="previous-position" v-if="positionFromLot"><a :href="'#inventory/lot/' + positionFromLot">Return to receipt lot</a></p>
        <template v-if="finishedId">
          <FinishedStockDetails v-if="finishedPosition" :row="finishedPosition" class="finished-inspector">
            <FinishedDrafts v-if="draftSupported && !finishedPosition.returnOrderId" :key="'draft-' + controls.workspaceId + finishedId"
              :position="finishedPosition" :catalog="workspace.catalog" :controls="controls" :current="connected && !positionLoading && !positionError"
              @failure="emit('failure', $event)" @refresh="refreshFinished" @loss-allowed="(position, allowed) => lossDecision = { position, allowed }" />
            <FinishedTransfer :key="controls.workspaceId + '/' + finishedId" :row="finishedPosition" :controls="controls"
              :allow-draft-loss="finishedPosition.draft?.action !== 'create' || (lossDecision?.position === finishedPosition && lossDecision.allowed)"
              :connected="connected" :checking="positionLoading" :current="connected && !positionLoading && !positionError"
              @failure="emit('failure', $event)" @refresh="refreshFinished" @recovery="close"
              @editing="transferLayout = $event ? compact : undefined" />
          </FinishedStockDetails>
          <p v-if="!finishedPosition || positionError || !connected || positionLoading" class="inventory-note" role="status">
            {{ positionError || (!connected ? 'Connect to read this position.' : 'Reading selected position…') }}
            <button v-if="positionError && connected" type="button" @click="retryPosition++">Retry position read</button>
          </p>
        </template>
        <PositionInspector v-else :history-view="historyView" @view="historyView = $event" @related="inspectRelated" :key="selected" :id="selected" :as-of="workspace.asOf" :connected="connected" @failure="emit('failure', $event)" @inspect="inspect" @lot="inspectLot" />
      </template>
    </component>
  </div>
  <OpeningCount v-if="openingCount" :key="openingCount.position + '/' + openingCount.command"
    :position-id="openingCount.position" :command-id="openingCount.command" :controls="controls"
    :as-of="workspace.asOf" :connected="connected" :register-current="!!result?.complete && !lastRead"
    @close="closeOpeningCount" @failure="emit('failure', $event)" @refresh="emit('refresh')" />
  <RecountPreview v-if="preview" :selected="preview.selected" :filter="preview.filter" :csrf="csrf" :controls="controls" :connected="connected"
    :allow-matching="!containsFinished && !containsProjectStock"
    @close="closePreview" @failure="emit('failure',$event)" />
  </template>
</template>
<style scoped>
.recount-actions { display:flex; flex-wrap:wrap; align-items:center; gap:8px; padding:4px 16px 12px; font-size:13px }
.recount-actions a { color:#355340 }
.select-page { display: inline-flex; gap: 7px; align-items: center; min-height: 34px }
.select-page input { width: 16px; height: 16px; margin: 0; accent-color: #355340 }
:deep(.recount-check) { display:inline-block; vertical-align:top }
:deep(.recount-check input) { width:16px; height:16px; margin:8px 4px 4px 0 }
.previous-position a { color: #355340 }
.previous-position { margin: 8px 16px; font-size: 13px }
.finished-inspector { margin: 8px 16px 16px }
.inventory-metrics { grid-template-columns: repeat(2,minmax(0,1fr)) }
.inventory-metrics .review-total { grid-column: 1 / -1 }
.inventory-metrics small { display: block; color: var(--muted); font-size: 12px }
.inventory-register { container-type: inline-size }
.inventory-filters, .inventory-paging { display: flex; flex-wrap: wrap; align-items: end; gap: 8px; padding: 0 16px 14px }
.inventory-filters .search { min-width: 160px; flex: 2 1 195px; min-height: 34px }
.inventory-filters label:not(.search) { display: grid; gap: 2px; font-size: 12px; color: var(--muted); min-width: 0 }
.inventory-filters select { max-width: 150px; min-height: 34px; padding: 3px 6px; border: 1px solid var(--line); background: var(--surface); border-radius: 6px }
.inventory-note { margin: 0 16px 12px; font-size: 13px }
.inventory-paging { align-items: center; padding: 10px 16px; border-top: 1px solid var(--line) }
.inventory-paging .count { margin-right: auto }
.position-table th:first-child { width: 35% }
.position-table td small { display: block; color: var(--muted); font-size: 12px }
.position-table .receipt-short, .position-table .bin-short { display: none }
.position-table .identity-note { color: #805417 }
.position-table a[href^="#projects/"] { color: #355340 }
.inspecting { background: var(--soft); box-shadow: inset 3px 0 #c99e21 }
@container (max-width: 600px) {
  .receipt-col { display: none }
  .position-table .receipt-short { display: block }
  .position-table th:first-child { width: 46% }
  .position-table td, .position-table th { padding: 8px }
}
@container (max-width: 420px) {
  .inventory-filters { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); align-items: stretch }
  .inventory-filters .search { grid-column: 1 / -1; min-width: 0 }
  .inventory-filters select { width: 100%; max-width: none }
  .position-table .bin-col { display: none }
  .position-table .bin-short { display: block }
  .position-table th:first-child { width: 70% }
  .position-table.review-list th:first-child { width: 58% }
}
</style>
