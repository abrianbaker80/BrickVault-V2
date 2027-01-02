<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ApiFailure, type Catalog, type PartOutReview } from './api'
import { suggestAddPartPrice } from './addPart'
import { componentGuide } from './componentGuide'
import { minorText, scaledMinor } from './minorAmounts'
import { time } from './presentation'
import { itemLabel, money } from './receiving'
import { contentLabel, inspectionLink } from './setContents'
import { componentPlan, itemBasis, priceComponents, quotedPrice, type OutputPlan, type Reference } from './setEstimate'

const props = defineProps<{ review: PartOutReview; workspaceId: string; source: string; catalog: Catalog[]
  lines: OutputPlan[]; assisted: boolean; eligible: boolean; ready: boolean }>()
const emit = defineEmits<{ failure: [unknown] }>()
const expanded = ref(false), comparing = ref(false), busy = ref(false)
const date = ref(''), note = ref(''), intact = ref(''), sealed = ref(false)
const quotes = ref<Record<string, string>>({})
const guides = shallowRef(new Map<string, Reference>())
const guideNotice = ref('')
// The server rejected this exact identity. Resetting prices cannot make it current.
const staleCatalog = ref(new Set<string>())
const layer = computed(() => props.review.position.layer)
const set = computed(() => layer.value.currentCatalog)
const currency = computed(() => props.review.currency)
const basis = computed(() => itemBasis(props.review))
const adjustment = computed(() => props.review.setCost ? scaledMinor(props.review.setCost.invoiceAdjustmentMinor) : undefined)
const adjusted = computed(() => basis.value !== undefined && adjustment.value !== undefined && props.review.setCost?.adjustmentsComplete
  ? basis.value + adjustment.value : undefined)
const canQuote = computed(() => !!layer.value.setContents && set.value.revision === layer.value.catalogRevision &&
  set.value.integrationEligible && set.value.condition !== 'unknown' && ['complete', 'incomplete'].includes(set.value.completeness))
const canSeal = computed(() => canQuote.value && set.value.condition === 'new' && set.value.completeness === 'complete' &&
  layer.value.setContents?.includesBox && layer.value.setContents.includesInstructions)
const plan = computed(() => componentPlan(props.lines, props.catalog))
const maxDate = computed(() => {
  const asOf = new Date(props.review.asOf)
  return new Date(asOf.getTime() - asOf.getTimezoneOffset() * 60_000).toISOString().slice(0, 10)
})
const dated = computed(() => !!note.value.trim() && /^\d{4}-\d{2}-\d{2}$/.test(date.value) &&
  date.value <= maxDate.value && Number.isFinite(Date.parse(date.value)) &&
  new Date(date.value).toISOString().slice(0, 10) === date.value)
const amount = (value: bigint) => money(minorText(value), currency.value)
const prices = computed(() => priceComponents(plan.value, currency.value, quotes.value, dated.value, guides.value, staleCatalog.value))
const whole = computed(() => {
  if (!canQuote.value || !dated.value) return
  const unit = quotedPrice(intact.value, currency.value)
  if (unit !== undefined) return unit * BigInt(props.review.requestedQuantity)
})
const delta = computed(() => whole.value !== undefined && prices.value.complete ?
  prices.value.subtotal - whole.value : undefined)
watch(() => props.review.requestedQuantity, () => { sealed.value = false })
watch(sealed, () => { intact.value = '' })
const scope = computed(() => JSON.stringify([props.workspaceId, currency.value, props.review.purchaseRevision,
  props.review.requestedQuantity, props.lines.map(line => [line.catalog, line.revision, line.quantity, line.disposition])]))
watch([scope, date, note, intact, sealed, quotes, guides, basis, adjustment, adjusted, () => props.eligible], () => { comparing.value = false },
  { deep: true, flush: 'sync' })

const result = ref<HTMLElement>()
async function compare() {
  if (!props.ready || !props.eligible || busy.value) return
  // A clock jump or wake from sleep can precede a queued expiry timer.
  expireOverdue()
  if (delta.value === undefined) return
  comparing.value = true
  await nextTick()
  result.value?.focus()
}

let generation = 0, timer: number | undefined
function invalidate() {
  generation++
  window.clearTimeout(timer)
  guides.value = new Map()
  guideNotice.value = ''
  busy.value = false
}
onBeforeUnmount(invalidate)
watch(() => JSON.stringify([props.workspaceId, currency.value, props.lines.map(line =>
    [line.catalog, line.revision, line.disposition])]),
  () => {
    invalidate()
    // A temporary blank while editing a quantity leaves the item unchanged.
    const keys = new Set(props.lines.filter(row => row.disposition === 'stock').map(row => row.catalog + '/' + row.revision))
    for (const key of Object.keys(quotes.value)) if (!keys.has(key)) delete quotes.value[key]
  }, { flush: 'sync' })

function expireOverdue() {
  const now = Date.now()
  if ([...guides.value.values()].some(row => row.value && Date.parse(row.value.until) <= now))
    publish(new Map(guides.value))
}
watch([expanded, () => props.ready], expireOverdue, { flush: 'sync' })
document.addEventListener('visibilitychange', expireOverdue)
onBeforeUnmount(() => document.removeEventListener('visibilitychange', expireOverdue))

function publish(current: Map<string, Reference>) {
  window.clearTimeout(timer)
  const now = Date.now()
  let next = Infinity
  for (const [key, entry] of current) {
    if (!entry.value) continue
    const until = Date.parse(entry.value.until)
    if (!(until > now)) current.set(key, { reason: 'Guide expired.' })
    else next = Math.min(next, until)
  }
  guides.value = new Map(current)
  if (next !== Infinity) timer = window.setTimeout(() => publish(current), Math.min(next - now, 2_147_483_647))
}
async function load() {
  if (!props.ready || !props.eligible || busy.value || !plan.value.components.length) return
  invalidate()
  const request = generation, rows = plan.value.components, results = new Map<string, Reference>()
  const workspace = props.workspaceId, code = currency.value
  busy.value = true
  let cursor = 0
  async function next() {
    while (request === generation && cursor < rows.length) {
      const { item, key } = rows[cursor++]
      if (item.variant !== null) {
        results.set(key, { reason: 'This variant needs an exact quote.' })
        continue
      }
      try {
        const guide = await suggestAddPartPrice(workspace, item.id, item.revision, code)
        if (request === generation) results.set(key, componentGuide(item, guide, code))
      } catch (error) {
        if (request !== generation) return
        if (error instanceof ApiFailure && error.status === 409 && error.detail?.code === 'catalog_reconfirmation_required') {
          // A stale catalog identity affects this component alone.
          staleCatalog.value.add(key)
          continue
        }
        if (error instanceof ApiFailure && (error.status === 401 || error.detail?.code === 'workspace_mismatch')) {
          invalidate()
          guideNotice.value = 'Reopen the set in its original workspace before checking prices.'
        } else {
          results.set(key, { reason: 'Could not read the recorded guide.' })
        }
        emit('failure', error)
        return
      }
    }
  }
  try {
    await Promise.all([next(), next(), next()])
    if (request === generation) publish(results)
  } finally { if (request === generation) busy.value = false }
}
</script>

<template>
  <details class="panel compare" @toggle="expanded = ($event.target as HTMLDetailsElement).open">
    <summary>Compare intact and part-out resale</summary>
    <section v-if="expanded" aria-label="Set resale comparison">
      <small>Estimates stay on this page. They never change stock, costs or listings.</small>
      <p v-if="!eligible" role="status">Enter the number of sets under <strong>Input units consumed</strong> below. Use available stock and resolve any warnings first.</p>
      <template v-else>
        <p v-if="!ready" role="status">Verifying input stock and costs. You can keep editing quotes.</p>
        <div v-else class="strip">
          <div><span>Receipt item cost · {{ review.requestedQuantity }} {{ review.requestedQuantity === 1 ? 'set' : 'sets' }}</span>
            <strong>{{ basis === undefined ? 'Cost unverified' : amount(basis) }}</strong>
            <small v-if="adjustment !== undefined">Known invoice adjustments · {{ amount(adjustment) }}</small>
            <small v-if="adjusted !== undefined">Adjusted cost · {{ amount(adjusted) }}</small>
            <small v-else>Adjusted cost incomplete</small></div>
          <div><span>{{ sealed && canSeal ? 'Sealed' : 'Intact' }} resale</span>
            <strong>{{ whole === undefined ? 'Quote needed' : amount(whole) }}</strong></div>
          <div><span>Parts · {{ prices.covered }} of {{ prices.quantity }} priced</span>
            <strong>{{ prices.mixed ? 'Rules differ' : prices.covered ? amount(prices.subtotal) : 'Prices needed' }}</strong>
            <small v-if="prices.covered && !prices.complete && !prices.mixed">Partial subtotal</small></div>
        </div>
        <div v-if="comparing && delta !== undefined && whole !== undefined" role="status" aria-label="Comparison result" class="result" ref="result" tabindex="-1">
          <span v-if="!ready">Checking the comparison…</span>
          <template v-else>
            <strong v-if="delta > 0n">Parts would bring {{ amount(delta) }} more.</strong>
            <strong v-else-if="delta < 0n">An intact sale would bring {{ amount(-delta) }} more.</strong>
            <strong v-else>Estimated gross sales are equal.</strong>
            <p v-if="adjusted !== undefined">Gross sales less adjusted cost · Intact {{ amount(whole - adjusted) }} · Parts {{ amount(prices.subtotal - adjusted) }}</p>
            <p v-else>Adjusted cost is incomplete. Only gross sales are compared.</p>
          </template>
        </div>
        <div>
          <h3>Intact set</h3>
          <p>{{ [set.itemNumber, set.variant, set.name, set.condition, set.completeness].filter(Boolean).join(' · ') }} · {{ contentLabel(layer.setContents) }}</p>
          <p v-if="!layer.setContents"><a :href="inspectionLink(source)">Inspect the box and instructions</a> before comparing an intact sale.</p>
          <p v-else-if="!canQuote" class="warning">Verify the set’s catalog revision, condition, completeness and mapping.</p>
          <label v-if="canSeal" class="check"><input type="checkbox" v-model="sealed" />
            I verified the factory seal on every selected set and the quote is for sealed sets.</label>
        </div>
        <div>
          <h3>Comparable prices in {{ currency }}</h3>
          <small>Use one dated source for all entered prices. Match the exact item, condition and contents. Entered prices take priority over recorded guides for current items.</small>
          <div class="fields">
            <label>Quote source<input v-model="note" maxlength="160" autocomplete="off" /></label>
            <label>Observed on<input type="date" v-model="date" :max="maxDate" /></label>
            <label>Intact price per set<input v-model="intact" :disabled="!canQuote" maxlength="16" inputmode="decimal" /></label>
          </div>
          <small v-if="(intact || prices.rows.some(row => row.quote)) && !dated" class="warning">
            Enter a source and a date through {{ maxDate }} for these quotes.</small>
          <small v-if="intact && dated && canQuote && whole === undefined" class="warning">Check the intact unit price.</small>
        </div>
        <div>
          <h3>Expected parts and minifigures</h3>
          <p v-if="assisted">Blank counts use expected quantities. Counted pieces replace those estimates.</p>
          <p v-if="assisted && plan.unresolved" class="warning">Resolve unmatched components in the set contents review.</p>
          <p v-else-if="plan.unresolved" class="warning">Under <strong>Identified outputs</strong> below, enter each part or minifigure, quantity and disposition.
            Keep the total within 1,000,000 pieces. Leave bin confirmations for the physical work.</p>
          <p v-if="plan.retained">{{ plan.retained }} retained in quarantine · excluded from resale</p>
          <button type="button" :disabled="!ready || busy || !prices.quantity" @click="load">Check recorded guides</button>
          <small v-if="busy" role="status">Checking local price records…</small>
          <p v-if="guideNotice" role="status" class="warning">{{ guideNotice }}</p>
          <p v-if="prices.mixed" class="warning">The pricing rule changed during review. Check the guides again.</p>
          <div v-for="row in prices.rows" :key="row.key" class="entry">
            <div>
              <strong>{{ row.quantity }} × {{ itemLabel([row.item], row.item.id) }}</strong>
              <small v-if="row.stale" class="warning">Check the current catalog entry before pricing this item.</small>
              <small v-else-if="row.quote && row.unit !== undefined">Entered quote · {{ note }} · {{ date }}</small>
              <small v-else-if="row.quote">Check the unit price, source and date.</small>
              <small v-else-if="row.guide?.value">{{ amount(row.unit!) }} each · {{ row.guide.value.source }} · Expires {{ time(row.guide.value.until) }}</small>
              <small v-else>{{ row.guide?.reason || 'Check the guide or enter a quote.' }}</small>
            </div>
            <label>Unit quote <span class="identity">{{ row.item.itemNumber }} {{ row.item.variant }}</span>
              <input inputmode="decimal" maxlength="16" v-model="quotes[row.key]" /></label>
            <strong>{{ row.amount === undefined ? 'Unpriced' : amount(row.amount) }}</strong>
          </div>
        </div>
        <small>Review all quantities and prices, including missing and extra pieces. An estimate assumes all accepted pieces sell.
          Adjusted cost includes allocated invoice entries. Selling fees, outbound shipping and labor are excluded.</small>
        <button type="button" :disabled="!ready || delta === undefined || busy" @click="compare">Compare reviewed quantities</button>
      </template>
    </section>
  </details>
</template>

<style scoped>
.compare{padding:14px 16px;min-width:0}
summary{font-weight:650;cursor:pointer}
section,.fields,.strip,.entry,label{display:grid;gap:12px;min-width:0}
section{margin-top:14px;gap:14px}
.strip,.fields{grid-template-columns:repeat(3,minmax(0,1fr))}
.strip>div,.result{padding:12px;background:var(--surface);border:1px solid var(--line);border-radius:7px;min-width:0}
.strip span{font-size:13px;color:var(--muted)}
.strip strong{display:block;font-size:18px;margin-top:5px}
.entry{grid-template-columns:minmax(0,1fr) minmax(90px,140px) minmax(90px,auto);align-items:center;border-top:1px solid var(--line);padding-top:10px}
label{gap:4px;font-size:14px}
input{min-width:0;padding:7px;background:var(--surface);color:var(--text);border:1px solid var(--line);border-radius:5px}
.check{display:flex;align-items:center;gap:8px}
.check input{flex:0 0 18px;width:18px;height:18px;min-height:18px;margin:0}
.entry small{display:block;margin-top:4px;color:var(--muted)}
.result{border-left:4px solid #427558}
.result p{margin-top:4px}
.identity{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
h3{font-size:16px;margin:0}
h3+*,.entry,.fields,button,.check{margin-top:8px}
button{justify-self:start}
@media(max-width:700px){.fields,.strip,.entry{grid-template-columns:minmax(0,1fr);gap:7px}}
</style>
