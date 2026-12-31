<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import type { Catalog, PartOutReview } from './api'
import { setBench, setCountKey } from './setDraft'
import { parseSetList, setListBytes } from './setList'
import { edition, expectedItems, localDay, pin, receiptKey, restoreSheet, startSheet,
  type Allocation, type Count, type SetReference, type SetSheet, type catalogIndex, type reviewSheet } from './setReview'

const props = defineProps<{ workspaceId: string; actor: string; source: string; review: PartOutReview; index: ReturnType<typeof catalogIndex>
  sheet?: SetSheet; report?: ReturnType<typeof reviewSheet>; allocations: Allocation[]; staged: boolean
  canStart: boolean; ready: boolean; editable: boolean; input: string }>()
const emit = defineEmits<{ begin: [SetSheet]; apply: []; edit: []; leave: [] }>()
const set = computed(() => props.review.position.layer.currentCatalog)
const receipt = computed(() => receiptKey(props.review))
const units = computed(() => props.input === '' ? 1 : Number(props.input))
const today = computed(() => localDay(props.review.asOf))
const supported = computed(() => set.value.integrationEligible &&
  props.review.position.layer.catalogRevision === set.value.revision)
const listKey = setBench(props.workspaceId, props.actor) + ':list:' + set.value.id
const draftKey = setCountKey(props.workspaceId, props.actor, props.source)
const error = ref(''), message = ref(''), busy = ref(false), changed = ref(false)
const list = ref<string | null>(null), draft = ref<string | null>(null)
function readStorage() {
  try {
    list.value = localStorage.getItem(listKey)
    draft.value = localStorage.getItem(draftKey)
  } catch { error.value = 'This browser cannot read local set lists or counts.' }
}
readStorage()
function external(event: StorageEvent) {
  if (event.key && event.key !== listKey && event.key !== draftKey) return
  if (!props.sheet) readStorage()
  else {
    changed.value = true
    message.value = ''
    error.value = 'Another tab changed this list or saved count. Reload to review the latest copy.'
  }
}
window.addEventListener('storage', external)
let active = true
onBeforeUnmount(() => { active = false; window.removeEventListener('storage', external) })
const reusable = computed(() => {
  if (!list.value) return
  try {
    const reference: SetReference = JSON.parse(list.value)
    return { reference, items: expectedItems(reference, set.value, today.value) }
  } catch { return }
})
const saved = computed(() => {
  if (!draft.value) return
  try { return restoreSheet(draft.value, receipt.value, set.value, today.value) }
  catch { return }
})
const available = computed(() => props.ready && props.canStart && supported.value && !busy.value &&
  !props.review.hasOpenShortage && props.review.availableQuantity > 0)
const starting = computed(() => available.value && props.review.selectionAvailable &&
  (props.input === '' || (/^\d{1,7}$/.test(props.input) && props.review.requestedQuantity === units.value)))
const referenceSource = ref(''), observed = ref(''), rights = ref<SetReference['rights'] | ''>('')
const file = ref<File>(), confirmed = ref(false), replacing = ref(false), discard = ref(false)
watch([file, referenceSource, observed, rights, list, () => props.input], () => { confirmed.value = false })
const search = ref(''), page = ref(0), extraSearch = ref(''), extraChoice = ref('')
const matches = computed(() => {
  const term = extraSearch.value.trim().toLowerCase()
  return term ? [...props.index.byId.values()].filter(c =>
    c.itemNumber.toLowerCase().includes(term) || c.name.toLowerCase().includes(term)).slice(0, 40) : []
})
const existingLine = computed(() => props.report?.rows.find(r => r.item?.id === extraChoice.value ||
  (!r.item && r.choices.some(candidate => candidate.id === extraChoice.value))))
const filtered = computed(() => {
  const term = search.value.trim().toLowerCase()
  const rows = props.report?.rows ?? []
  return term ? rows.filter(r => [r.spec?.number, r.item?.itemNumber, r.item?.name].some(s => s?.toLowerCase().includes(term))) : rows
})
watch(search, () => { page.value = 0 }, { flush: 'sync' })
const pageSize = 12
const lastPage = computed(() => Math.max(0, Math.ceil(filtered.value.length / pageSize) - 1))
watch(lastPage, last => { page.value = Math.min(last, page.value) })
const visible = computed(() => filtered.value.slice(page.value * pageSize, (page.value + 1) * pageSize))
const physical = ref<HTMLFieldSetElement>()
const firstUnchecked = computed(() => props.report?.rows.find(r => !r.verified))
async function goToLine() {
  const target = firstUnchecked.value
  if (!target) return
  search.value = ''
  page.value = Math.floor(target.index / pageSize)
  await nextTick()
  const row = physical.value?.querySelector<HTMLElement>('[data-component="' + target.index + '"]')
  const selector = target.item && !target.duplicate ? 'input[inputmode="numeric"]'
    : target.spec ? 'select' : 'button'
  row?.querySelector<HTMLElement>(selector)?.focus()
}
const label = (c: Catalog) => [c.itemNumber, c.variant, c.name, c.colorId === null ? '' : 'color '+ c.colorId,
  c.condition, c.source, 'rev ' + c.revision].filter(Boolean).join(' · ')
function choose(row: Count, value: string) {
  const item = props.index.byId.get(value)
  row.match = item ? pin(item) : null
  row.found = ''
}
function addExtra() {
  const item = matches.value.find(c => c.id === extraChoice.value)
  if (!props.sheet || !props.report || !item || existingLine.value || props.report.rows.length >= 2000) return
  props.sheet.extra.push({ match: pin(item), found: '', held: false })
  search.value = ''
  page.value = Math.floor((props.sheet.counts.length + props.sheet.extra.length - 1) / pageSize)
  extraSearch.value = extraChoice.value = ''
}
function begin(sheet: SetSheet) {
  search.value = ''; page.value = 0
  error.value = message.value = ''
  changed.value = discard.value = false
  emit('begin', sheet)
}
function reuse() {
  if (!starting.value || !reusable.value || draft.value) return
  try { begin(startSheet(reusable.value.reference, reusable.value.items, units.value, props.index)) }
  catch (e) { error.value = (e as Error).message }
}
async function loadFile() {
  if (!starting.value || !file.value || !confirmed.value || !rights.value || draft.value) return
  const upload = file.value, count = units.value, identity = receipt.value
  const record = { version: 1 as const, edition: edition(set.value), source: referenceSource.value.trim(),
    observed: observed.value, rights: rights.value }
  error.value = message.value = ''
  busy.value = true
  try {
    if (upload.size > setListBytes) throw new Error('Choose a contents list up to 512 KiB.')
    const xml = new TextDecoder('utf-8', { fatal: true }).decode(await upload.arrayBuffer())
    const items = parseSetList(xml)
    const reference = { ...record, xml, choices: items.map(() => null) }
    expectedItems(reference, set.value, today.value)
    if (!active || upload !== file.value || !confirmed.value || count !== units.value || identity !== receipt.value ||
        !props.ready || !props.canStart || draft.value) throw new Error('The selection changed. Check the list and try again.')
    begin(startSheet(reference, items, count, props.index))
  } catch (e) { error.value = e instanceof TypeError ? 'Choose a UTF-8 contents file.' : (e as Error).message }
  finally { busy.value = false }
}
function resume() {
  if (!available.value || !saved.value || saved.value.units > props.review.availableQuantity) return
  // Editing an active copy must never mutate the snapshot behind Resume.
  begin(structuredClone(saved.value))
}
watch([() => props.sheet?.counts, () => props.sheet?.extra, () => props.allocations], () => {
  message.value = ''
}, { deep: true })
async function save(action: 'reference' | 'count' | 'clear') {
  if (busy.value || changed.value || !props.ready) return
  const key = action === 'reference' ? listKey : draftKey
  const prior = key === listKey ? list : draft
  const was = prior.value
  busy.value = true
  message.value = error.value = ''
  try {
    await navigator.locks.request(key, () => {
      if (!active || changed.value || !props.ready || localStorage.getItem(key) !== was)
        throw new Error('The selection or saved copy changed. Reload before saving.')
      if (action === 'clear') {
        if (!discard.value || props.sheet) return
        localStorage.removeItem(key)
        prior.value = null; discard.value = false
        return
      }
      const s = props.sheet
      if (!s || !props.report) return
      const raw = JSON.stringify(action === 'reference' ?
        { ...s.reference, choices: s.counts.map(c => c.match) } :
        { version: 1, id: crypto.randomUUID(), receipt: receipt.value, reference: s.reference, counts: s.counts, units: s.units, extra: s.extra,
          allocations: (props.staged ? props.allocations : s.allocations).map(({ catalog, revision, quantity, disposition, bin, binRevision, basis, amount }) =>
            ({ catalog, revision, quantity, disposition, bin, binRevision, basis, amount })) })
      if (action === 'count') restoreSheet(raw, receipt.value, set.value, today.value)
      localStorage.setItem(key, raw)
      prior.value = raw
      message.value = action === 'reference' ? 'Saved one set’s expected contents on this browser.' :
        'Count saved on this browser. Resume from this same inventory position.'
    })
  } catch (e) { error.value = e instanceof DOMException || e instanceof TypeError ?
    'Unable to save in this browser. Keep this page open.' : (e as Error).message }
  finally { busy.value = false }
}
function leave() {
  readStorage()
  changed.value = replacing.value = discard.value = false
  message.value = error.value = ''
  confirmed.value = false
  emit('leave')
}
const draftId = computed(() => saved.value && draft.value ? JSON.parse(draft.value).id as string : undefined)
defineExpose({ conflict: changed, draftId, busy })
</script>

<template>
  <details class="panel contents" :open="!!sheet || !!list || !!draft">
    <summary>Set contents <span v-if="draft">· Saved count</span><span v-else-if="reusable">· List available</span></summary>
    <section aria-label="Set contents review">
      <div class="bar">
        <strong>{{ set.itemNumber }} · {{ [set.variant, set.name, set.condition].filter(Boolean).join(' · ') }}</strong>
        <span v-if="sheet">{{ sheet.units }} {{ sheet.units === 1 ? 'set' : 'sets' }} · {{ sheet.reference.source }} · {{ sheet.reference.observed }}</span>
      </div>
      <p v-if="error" class="warning" role="alert">{{ error }}</p>
      <p v-if="message" role="status">{{ message }}</p>
      <p v-if="!supported && !draft" class="warning">Verify this set’s catalog identity and receipt revision before using a contents list.</p>
      <template v-else-if="!sheet">
        <p v-if="!canStart">Finish the manual draft or reopen the position before using a list. Existing lines will be preserved.</p>
        <template v-else-if="draft">
          <p v-if="!saved || !supported" class="warning">The saved count is incomplete or belongs to an earlier receipt or bin revision. It cannot be applied.</p>
          <p v-else-if="saved.units > review.availableQuantity">Insufficient uncommitted stock to resume this count.</p>
          <div class="bar">
            <button v-if="saved" type="button" :disabled="!available || saved.units > review.availableQuantity" @click="resume">
              Resume count · {{ saved.units }} {{ saved.units === 1 ? 'set' : 'sets' }}
            </button>
            <button v-if="!discard" type="button" @click="discard = true">Discard saved count</button>
            <template v-else>
              <button type="button" :disabled="busy || !ready" @click="save('clear')">Confirm discard</button>
              <button type="button" @click="discard = false">Keep count</button>
            </template>
          </div>
        </template>
        <template v-else>
          <p>Start with one set or change <strong>Input units consumed</strong> below. Counts and prices never change inventory by themselves.</p>
          <div v-if="reusable && !replacing" class="bar">
            <span>{{ reusable.reference.source }} · {{ reusable.reference.observed }} · {{ reusable.items.length }} lines</span>
            <button type="button" :disabled="!starting" @click="reuse">Use saved contents</button>
            <button type="button" :disabled="busy" @click="replacing = true">Choose another list</button>
          </div>
          <fieldset v-else :disabled="busy">
            <legend>Expected contents of one set</legend>
            <p v-if="list && !reusable" class="warning">The saved list needs review. Import a current copy for this exact edition.</p>
            <small>Choose an INVENTORY XML file with parts or minifigures. Each row needs the item number, condition, quantity and applicable color.</small>
            <div class="fields">
              <label>Contents XML<input type="file" accept=".xml" @change="file = ($event.target as HTMLInputElement).files?.[0]" /></label>
              <label>List source and version<input v-model="referenceSource" maxlength="120" /></label>
              <label>List date<input type="date" :max="today" v-model="observed" /></label>
              <label>Right to use this list<select v-model="rights"><option value="">Choose…</option>
                <option value="operator-owned">I own this list</option><option value="permitted">Use permitted</option>
              </select></label>
            </div>
            <label class="tick"><input type="checkbox" v-model="confirmed" />This file describes one {{ set.itemNumber }}{{ set.variant ? ' · ' + set.variant : '' }} in the displayed edition.</label>
            <div class="bar">
              <button type="button" class="primary" :disabled="!starting || !confirmed || !file || !rights || !referenceSource.trim() || !observed" @click="loadFile">
                Load contents for {{ units }} {{ units === 1 ? 'set' : 'sets' }}
              </button>
              <button v-if="reusable" type="button" @click="replacing = false">Keep saved list</button>
            </div>
          </fieldset>
        </template>
      </template>
      <template v-else-if="report">
        <div class="totals" role="status">
          <strong>{{ report.found }} counted of {{ report.expected }} expected</strong>
          <span>{{ report.pending }} {{ report.pending === 1 ? 'line' : 'lines' }} to check</span>
          <button v-if="!staged && firstUnchecked && (report.rows.length > pageSize || search)"
            type="button" :disabled="!editable || changed || busy" @click="goToLine">Go to line {{ firstUnchecked.index+1 }}</button>
          <span :class="{ difference: report.missing }">{{ report.missing }} missing</span>
          <span :class="{ difference: report.extra }">{{ report.extra }} extra</span>
        </div>
        <p v-if="report.found > 1000000" class="warning">The counted total exceeds 1,000,000 pieces.</p>
        <p v-else-if="!report.pending && !report.found" class="warning">No pieces found. A part-out needs at least one physical output.</p>
        <p v-if="staged">Check the bins and assign costs under <strong>Identified outputs</strong>. Editing counts clears bin scans and final confirmation.</p>
        <template v-else>
          <small>Choose a variant when needed. Enter zero for a missing item. Use the expected quantity only after counting it.
            Until then the resale estimate assumes the listed number of pieces.</small>
          <div class="bar">
            <label>Find a component<input type="search" v-model="search" /></label>
            <template v-if="lastPage">
            <button type="button" @click="page--" :disabled="!page">Previous components</button>
            <span>{{ page+1 }} / {{ lastPage+1 }}</span>
            <button type="button" @click="page++" :disabled="page === lastPage">Next components</button>
            </template>
          </div>
          <p v-if="!visible.length">No components match this search.</p>
          <fieldset ref="physical" :disabled="!editable || changed || busy">
            <legend>Physical count</legend>
            <fieldset class="piece" v-for="r in visible" :key="r.index" :data-component="r.index">
              <legend>Line {{ r.index+1 }} · {{ r.spec?.number || r.item?.itemNumber || 'Extra item' }}</legend>
              <div>
                <small v-if="r.spec">{{ r.spec.kind === 'part' ? 'Part' : 'Minifigure' }} · {{ r.spec.condition }}{{ r.spec.color !== null ? ' · color ' + r.spec.color : '' }} · {{ r.spec.quantity }} per set</small>
                <label v-if="r.spec && (r.choices.length > 1 || !r.item || r.item.variant)">
                  Catalog match
                  <select :value="r.item?.id || ''" @change="choose(r.row, ($event.target as HTMLSelectElement).value)">
                    <option value="">Choose exact item</option>
                    <option v-for="c in r.choices" :key="c.id" :value="c.id">{{ label(c) }}</option>
                  </select>
                </label>
                <span v-else-if="r.item">{{ r.spec ? [r.item.name, r.item.source, 'rev '+r.item.revision].join(' · ') : label(r.item) }}</span>
                <small class="warning" v-if="r.row.match && !r.item">Catalog record changed. Verify this item again.</small>
                <small class="warning" v-if="r.spec && !r.choices.length">No eligible match. Check the catalog before recording any pieces.</small>
                <small class="warning" v-if="r.duplicate">Choose the listed variant first. Enter all matching pieces on one line.</small>
              </div>
              <div>
                <label>Counted<input v-model="r.row.found" inputmode="numeric" maxlength="7" /></label>
                <small v-if="r.actual !== undefined && r.actual !== r.target">{{ Math.abs(r.actual-r.target) }} {{ r.actual > r.target ? 'extra' : 'missing' }}</small>
                <small v-else-if="r.row.found && r.actual === undefined" class="warning">Enter a whole count.</small>
              </div>
              <button type="button" v-if="r.spec" :disabled="!r.item" @click="r.row.found = String(r.target)">Use expected {{ r.target }}</button>
              <button type="button" v-else @click="sheet.extra.splice(r.index-sheet.counts.length,1)">Remove extra</button>
              <label class="tick"><input type="checkbox" v-model="r.row.held" />Quarantine</label>
            </fieldset>
            <div class="fields">
              <label>Find an extra part or figure<input type="search" v-model="extraSearch" @input="extraChoice = ''" /></label>
              <label>Extra catalog item<select v-model="extraChoice"><option value="">Choose an exact item</option>
                <option v-for="c in matches" :key="c.id" :value="c.id">{{ label(c) }}</option>
              </select></label>
              <button type="button" @click="addExtra" :disabled="!extraChoice || !!existingLine || report.rows.length >= 2000">Add extra item</button>
            </div>
            <small v-if="existingLine" role="status"><template v-if="existingLine.item">Already on line {{ existingLine.index+1 }}. Enter the full count there, including any extras.</template>
              <template v-else>Choose the exact variant on line {{ existingLine.index+1 }} before adding this item.</template></small>
          </fieldset>
        </template>
        <small>Save progress on this browser to resume counts, chosen bins and assigned amounts. Recheck physical labels, any losses and final cost balance after resuming.</small>
        <div class="bar">
          <button v-if="!staged" type="button" class="primary" :disabled="!report.complete || !ready || busy || changed" @click="emit('apply')">Use counted pieces</button>
          <button v-else type="button" :disabled="!editable || busy" @click="emit('edit')">Edit counts</button>
          <button type="button" @click="save('count')" :disabled="busy || !ready || changed">Save progress</button>
          <button type="button" @click="save('reference')" :disabled="busy || !ready || changed || report.rows.some(r=>r.spec && !r.item)">
            {{ list ? 'Replace saved contents' : 'Remember contents for this set' }}
          </button>
          <button type="button" :disabled="busy || !editable" @click="leave">Close count without saving changes</button>
        </div>
      </template>
    </section>
  </details>
</template>

<style scoped>
.contents{padding:14px 16px;min-width:0}
summary{cursor:pointer;font-weight:650}
section,fieldset,label,.fields{display:grid;gap:8px;min-width:0}
section{margin-top:12px;gap:12px}
fieldset{padding:0;border:0}
legend{font-weight:600;padding:0;margin-bottom:6px}
.bar,.totals,.tick{display:flex;flex-wrap:wrap;align-items:center;gap:10px}
.totals{padding:12px;background:var(--surface);border:1px solid var(--line);border-radius:6px}
.totals .difference{font-weight:700;border-bottom:2px solid currentColor}
.bar strong{margin-right:auto}
.fields{grid-template-columns:repeat(auto-fit,minmax(min(210px,100%),1fr));align-items:end}
.piece{grid-template-columns:minmax(0,1fr) 110px 160px 134px;align-items:center;padding-top:4px;border-bottom:1px solid var(--line);padding-bottom:10px}
label{font-size:14px;gap:4px}
input,select{min-width:0;max-width:100%;width:100%;padding:7px;border-radius:5px;border:1px solid var(--line);background:var(--surface);color:var(--text)}
.piece small{display:block;margin-bottom:4px}
.piece small:not(.warning){color:var(--muted)}
.piece>div{min-width:0}
.tick input{margin:0;min-height:18px;width:18px;height:18px}
@media(max-width:850px){.piece{grid-template-columns:minmax(0,1fr)}.bar label{width:100%}}
</style>
