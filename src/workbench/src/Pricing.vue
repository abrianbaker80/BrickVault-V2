<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, shallowRef, watch } from 'vue'
import { explain } from './api'
import { time, label } from './presentation'
import { clearPricing, finalPricingFailure, keepPricing, pendingPricing, pricingApi, type PricingBatch,
  type PricingLotHistory, type PricingPage, type PricingRequest, type PricingRule } from './pricingApi'
import { priceText, pricingBatchLink, pricingGuideName, pricingLotLink, pricingLotName,
  pricingPublicationLink, pricingReason } from './pricingPresentation'
import PricingLotEvidence from './PricingLotEvidence.vue'

const props = defineProps<{ workspaceId: string; csrf: string; enabled: boolean; refreshKey: number; batchId?: string; bindingId?: string }>()
const emit = defineEmits<{ failure: [unknown] }>()
const page = shallowRef<PricingPage>()
const lot = shallowRef<PricingLotHistory>()
const batch = shallowRef<PricingBatch>()
const rules = shallowRef<PricingRule[]>([])
const selected = ref<string[]>([])
const pageCursors = ref<string[]>([])
const lotCursors = ref<string[]>([])
const saved = shallowRef<PricingRequest[]>([])
const busy = ref(false)
const loading = ref(false)
const readError = ref('')
const actionError = ref('')
const storageError = ref('')
const status = ref('')
const batchReason = ref('')
const validAuthority = computed(() => props.enabled && !busy.value && !storageError.value && !saved.value.length)
const chosen = computed(() => selected.value.length)
const ruleForm = reactive({
  currency: '', guideType: '' as PricingRule['guideType'] | '', statistic: '' as PricingRule['statistic'] | '',
  multiplier: '', age: '', reason: ''
})
const control = reactive({ amount: '', locked: false, reason: '' })
const ruleCurrency = computed(() => ruleForm.currency.trim().toUpperCase())
const multiplier = computed(() => asMinor(ruleForm.multiplier, 2, 100000))
const ageHours = computed(() => asMinor(ruleForm.age, 0, 8760))
const controlMinor = computed(() => control.amount.trim() === '' ? null :
  asMinor(control.amount, lot.value?.lot.lot.scale ?? 2, 2147483647))
const savedNames = { rule: 'Save pricing rule', control: 'Save lot controls', refresh: 'Refresh price guide',
  preview: 'Preview selected prices', send: 'Authorize selected prices' }
let loadRevision = 0
let ruleRevision = 0

function asMinor(input: string, scale: number, maximum: number) {
  const match = /^(\d+)(?:\.(\d+))?$/.exec(input.trim())
  if (!match || (match[2]?.length ?? 0) > scale) return undefined
  const result = Number(match[1] + (match[2] || '').padEnd(scale, '0'))
  return Number.isSafeInteger(result) && result > 0 && result <= maximum ? result : undefined
}
function restorePending() {
  try {
    saved.value = pendingPricing(props.workspaceId)
    storageError.value = ''
  } catch (cause) {
    storageError.value = explain(cause)
  }
}
async function load(background = false) {
  const rev = ++loadRevision
  if (!background) loading.value = true
  try {
    if (props.batchId) {
      const result = await pricingApi.batch(props.workspaceId, props.batchId)
      if (rev === loadRevision) batch.value = result
    } else if (props.bindingId) {
      const result = await pricingApi.lot(props.workspaceId, props.bindingId, lotCursors.value.at(-1))
      if (rev === loadRevision) {
        if (lot.value?.lot.control?.id !== result.lot.control?.id || lot.value?.lot.lot.bindingId !== result.lot.lot.bindingId) {
          const price = result.lot.control?.override
          control.amount = price ? (price.minor / 10 ** price.scale).toFixed(price.scale) : ''
          control.locked = result.lot.control?.locked ?? false
          control.reason = ''
        }
        lot.value = result
      }
    } else {
      const result = await pricingApi.page(props.workspaceId, pageCursors.value.at(-1))
      if (rev === loadRevision) page.value = result
    }
    if (rev === loadRevision) readError.value = ''
  } catch (cause) {
    if (rev === loadRevision) {
      readError.value = explain(cause)
      emit('failure', cause)
    }
  } finally {
    if (rev === loadRevision) loading.value = false
  }
}
async function loadRules(older = false) {
  const revision = ++ruleRevision
  if (!/^[A-Z]{3}$/.test(ruleCurrency.value)) {
    rules.value = []
    return
  }
  const before = older ? rules.value.at(-1)?.revision : undefined
  try {
    const result = await pricingApi.rules(props.workspaceId, ruleCurrency.value, before)
    if (revision !== ruleRevision) return
    if (older) rules.value = [...rules.value, ...result]
    else {
      rules.value = result
      const current = result[0]
      ruleForm.guideType = current?.guideType ?? ''
      ruleForm.statistic = current?.statistic ?? ''
      ruleForm.multiplier = current ? String(current.multiplierBasisPoints / 100) : ''
      ruleForm.age = current ? String(current.maxAgeHours) : ''
      ruleForm.reason = ''
    }
  } catch (cause) {
    if (revision === ruleRevision) {
      actionError.value = explain(cause)
      emit('failure', cause)
    }
  }
}
watch(ruleCurrency, () => { rules.value = []; void loadRules() })
watch(() => [props.workspaceId, props.bindingId, props.batchId], () => {
  ++loadRevision
  page.value = undefined
  lot.value = undefined
  batch.value = undefined
  lotCursors.value = []
  batchReason.value = ''
  restorePending()
  void load()
}, { immediate: true })
watch(() => props.refreshKey, () => void load())

function refreshWhileOpen() {
  if (!document.hidden && !busy.value && batch.value?.sentAt &&
      batch.value.lines.some(line => ['queued', 'dispatching', 'uncertain', 'observed-converged'].includes(line.state)))
    void load(true)
}
let refresh: number | undefined
onMounted(() => {
  refresh = window.setInterval(refreshWhileOpen, 5000)
  window.addEventListener('storage', restorePending)
})
onUnmounted(() => {
  ++loadRevision
  ++ruleRevision
  window.clearInterval(refresh)
  window.removeEventListener('storage', restorePending)
})

async function submit(request: PricingRequest, retry = false) {
  if (!props.enabled || busy.value || storageError.value || (!retry && saved.value.length)) return
  const workspace = props.workspaceId
  busy.value = true
  actionError.value = ''
  status.value = ''
  try {
    keepPricing(workspace, request)
    restorePending()
    const receipt = await pricingApi.write(workspace, props.csrf, request)
    clearPricing(workspace, request)
    if (workspace !== props.workspaceId) return
    status.value = request.kind === 'refresh' ? 'Guide refresh recorded.' : 'Pricing request recorded.'
    if (receipt.batchId) {
      if (receipt.batchId !== props.batchId) window.location.hash = pricingBatchLink(receipt.batchId)
      else if ('lines' in receipt.result) batch.value = receipt.result
      selected.value = []
    } else if (receipt.bindingId && receipt.bindingId !== props.bindingId) {
      window.location.hash = pricingLotLink(receipt.bindingId)
    }
    if (request.kind === 'rule') await loadRules()
    await load()
  } catch (cause) {
    if (finalPricingFailure(cause)) clearPricing(workspace, request)
    if (workspace === props.workspaceId) {
      actionError.value = explain(cause)
      emit('failure', cause)
    }
  } finally {
    busy.value = false
    restorePending()
  }
}

function saveRule() {
  if (!ruleForm.guideType || !ruleForm.statistic || !multiplier.value || !ageHours.value) return
  void submit({ kind: 'rule', body: { commandId: crypto.randomUUID(), currency: ruleCurrency.value,
    expectedRevision: rules.value[0]?.revision ?? 0, guideType: ruleForm.guideType, statistic: ruleForm.statistic,
    multiplierBasisPoints: multiplier.value, maxAgeHours: ageHours.value, reason: ruleForm.reason.trim() } })
}
function saveControls() {
  if (!lot.value || controlMinor.value === undefined) return
  void submit({ kind: 'control', bindingId: lot.value.lot.lot.bindingId, body: { commandId: crypto.randomUUID(),
    expectedRevision: lot.value.lot.control?.revision ?? 0, overrideMinor: controlMinor.value, locked: control.locked,
    reason: control.reason.trim() } })
}
function refreshGuide() {
  if (!lot.value?.lot.rule) return
  void submit({ kind: 'refresh', bindingId: lot.value.lot.lot.bindingId,
    body: { commandId: crypto.randomUUID(), ruleId: lot.value.lot.rule.id } })
}
function preview() {
  void submit({ kind: 'preview', body: { commandId: crypto.randomUUID(), bindingIds: [...selected.value] } })
}
function send() {
  if (!batch.value || batch.value.sentAt || !batchReason.value.trim()) return
  void submit({ kind: 'send', batchId: batch.value.id,
    body: { commandId: crypto.randomUUID(), token: batch.value.token, reason: batchReason.value.trim() } })
}
</script>

<template>
  <div class="pricing">
    <nav v-if="bindingId || batchId" aria-label="Pricing navigation"><a href="#pricing">Back to pricing</a></nav>
    <p v-if="loading" class="message" role="status">Checking pricing…</p>
    <p v-if="status" class="message" role="status">{{ status }}</p>
    <p v-if="readError" class="warning" role="alert">{{ readError }} <button type="button" @click="load()">Check again</button></p>
    <p v-if="actionError" class="warning" role="alert">{{ actionError }}</p>
    <p v-if="storageError" class="warning" role="alert">{{ storageError }}</p>
    <section v-if="saved.length && !busy" class="panel" aria-label="Saved pricing requests">
      <header class="panel-head"><h2>Saved pricing requests</h2></header>
      <div class="body">
        <p>Check each saved request by retrying its original command.</p>
        <div v-for="request in saved" :key="request.body.commandId" class="actions">
          <button type="button" :disabled="!enabled || busy" @click="submit(request, true)">Retry {{ savedNames[request.kind] }}</button>
          <span>{{ request.body.commandId }}</span>
        </div>
      </div>
    </section>

    <template v-if="!batchId && !bindingId && page">
      <section class="panel" aria-label="Lots for pricing">
        <header class="panel-head">
          <h2>Lots for pricing</h2>
          <button type="button" :disabled="!validAuthority || !chosen || chosen > 50 || loading" @click="preview">Preview selected prices ({{ chosen }})</button>
        </header>
        <p v-if="!page.lots.length" class="empty">No currently bound simulator lots on this page.</p>
        <div v-else class="lot-list">
          <article v-for="row in page.lots" :key="row.lot.bindingId" class="lot-row">
            <label class="check">
              <input v-model="selected" type="checkbox" :value="row.lot.bindingId"
                :disabled="busy || (chosen >= 50 && !selected.includes(row.lot.bindingId))" />
              <span>Include {{ pricingLotName(row) }}</span>
            </label>
            <div><a :href="pricingLotLink(row.lot.bindingId)">{{ pricingLotName(row) }}</a>
              <p class="muted">{{ row.locations.join(', ') || 'No verified backing location' }}</p></div>
            <dl class="compact-prices">
              <div><dt>Observed</dt><dd>{{ priceText(row.observed?.price) }}</dd></div>
              <div><dt>Proposed</dt><dd>{{ priceText(row.recommendation?.price) }}</dd></div>
              <div><dt>Confirmed</dt><dd>{{ priceText(row.confirmed?.price) }}</dd></div>
            </dl>
            <p v-if="row.reasons.length" class="muted row-reason">{{ pricingReason(row.reasons[0]!) }}</p>
          </article>
        </div>
        <div v-if="pageCursors.length || page.nextAfter" class="body actions">
          <button v-if="pageCursors.length" type="button" :disabled="loading" @click="pageCursors.pop(); load()">Previous lots</button>
          <button v-if="page.nextAfter" type="button" :disabled="loading" @click="pageCursors.push(page.nextAfter); load()">Next lots</button>
        </div>
      </section>
      <section class="panel" aria-label="Pricing batches">
        <header class="panel-head"><h2>Recent pricing batches</h2></header>
        <p v-if="!page.recentBatches.length" class="empty">No pricing batches recorded.</p>
        <ul v-else class="records">
          <li v-for="record in page.recentBatches" :key="record.id">
            <a :href="pricingBatchLink(record.id)">Batch from <time :datetime="record.createdAt">{{ time(record.createdAt) }}</time></a>
            <span>{{ record.selectedCount }} selected · {{ record.sentAt ? record.authorizedCount + ' authorized · ' + record.confirmedCount + ' confirmed' : 'Awaiting approval' }}</span>
          </li>
        </ul>
      </section>
      <section class="panel" aria-label="Currency pricing rules">
        <header class="panel-head"><h2>Currency pricing rules</h2></header>
        <div class="body">
          <div v-if="page.rules.length" class="actions">
            <button v-for="rule in page.rules" :key="rule.id" type="button" @click="ruleForm.currency = rule.currency">{{ rule.currency }} · revision {{ rule.revision }}</button>
          </div>
          <form class="fields" @submit.prevent="saveRule">
            <label>Currency code <input v-model="ruleForm.currency" maxlength="3" required autocomplete="off" /></label>
            <label>Guide source
              <select v-model="ruleForm.guideType" required><option disabled value="">Select a source</option>
                <option value="sold">{{ pricingGuideName('sold') }}</option><option value="stock">{{ pricingGuideName('stock') }}</option>
              </select>
            </label>
            <label>Statistic
              <select v-model="ruleForm.statistic" required><option disabled value="">Select a statistic</option>
                <option value="minimum">Minimum</option><option value="maximum">Maximum</option>
                <option value="average">Average</option><option value="quantity-weighted">Quantity weighted average</option>
              </select>
            </label>
            <label>Multiplier (%) <input v-model="ruleForm.multiplier" inputmode="decimal" required /></label>
            <label>Maximum guide age (hours) <input v-model="ruleForm.age" inputmode="numeric" required /></label>
            <label>Reason for rule <input v-model="ruleForm.reason" maxlength="200" required /></label>
            <p>Calculations round half away from zero to the currency’s minor unit.</p>
            <div><button type="submit" :disabled="!validAuthority || !/^[A-Z]{3}$/.test(ruleCurrency) || !multiplier || !ageHours || !ruleForm.guideType || !ruleForm.statistic || !ruleForm.reason.trim()">Save rule version</button></div>
          </form>
          <details v-if="rules.length">
            <summary>Recorded rule versions for {{ ruleCurrency }}</summary>
            <ul class="records rule-history"><li v-for="rule in rules" :key="rule.id">
              <strong>Revision {{ rule.revision }}</strong> · <time :datetime="rule.recordedAt">{{ time(rule.recordedAt) }}</time>
              <span>{{ pricingGuideName(rule.guideType) }} · {{ label(rule.statistic) }} · {{ rule.multiplierBasisPoints / 100 }}% · {{ rule.maxAgeHours }} hours</span>
              <span>{{ rule.reason }}</span>
            </li></ul>
            <button v-if="rules.length % 25 === 0 && rules.at(-1)?.revision !== 1" type="button" @click="loadRules(true)">Older rule versions</button>
          </details>
        </div>
      </section>
    </template>

    <template v-if="bindingId && lot">
      <section class="panel" aria-label="Lot price evidence">
        <header class="panel-head">
          <h2>{{ pricingLotName(lot.lot) }}</h2>
          <button type="button" :disabled="!validAuthority || !lot.lot.current || !lot.lot.rule" @click="refreshGuide">Refresh price guide</button>
        </header>
        <div class="body">
          <p>{{ lot.lot.lot.condition === 'N' ? 'New' : 'Used' }} {{ lot.lot.lot.itemType.toLowerCase() }}
            · {{ lot.lot.locations.join(', ') || 'No verified backing location' }}</p>
          <p v-if="lot.lot.lot.setContents">{{ lot.lot.lot.completeness === 'C' ? 'Complete set' : 'Incomplete set' }}
            · Box {{ lot.lot.lot.setContents.includesBox ? 'included' : 'absent' }}
            · Instructions {{ lot.lot.lot.setContents.includesInstructions ? 'included' : 'absent' }}</p>
          <PricingLotEvidence :row="lot.lot" :as-of="lot.asOf" />
        </div>
      </section>
      <section v-if="lot.lot.current" class="panel" aria-label="Lot price controls">
        <header class="panel-head"><h2>Lot price controls</h2></header>
        <form class="body fields" @submit.prevent="saveControls">
          <label>Manual price ({{ lot.lot.lot.currency }})
            <input v-model="control.amount" inputmode="decimal" aria-describedby="control-description" />
          </label>
          <label class="check"><input v-model="control.locked" type="checkbox" /> Lock this lot’s price</label>
          <label>Reason for controls <input v-model="control.reason" maxlength="200" required /></label>
          <p id="control-description">Leave the manual price blank to remove the override.</p>
          <div><button type="submit" :disabled="!validAuthority || !control.reason.trim() || controlMinor === undefined">Save lot controls</button></div>
        </form>
      </section>
      <section class="panel" aria-label="Lot price history">
        <header class="panel-head"><h2>Lot price history</h2></header>
        <p v-if="!lot.events.length" class="empty">No pricing history for this lot.</p>
        <ul v-else class="records">
          <li v-for="entry in lot.events" :key="entry.id">
            <time :datetime="entry.recordedAt">{{ time(entry.recordedAt) }}</time>
            <template v-if="entry.control">
              <strong>Controls revision {{ entry.control.revision }}</strong>
              <span>{{ entry.control.locked ? 'Locked' : 'Unlocked' }} · {{ entry.control.override ? priceText(entry.control.override) : 'No manual override' }}</span>
              <span>{{ entry.control.reason }}</span>
            </template>
            <template v-if="entry.guide">
              <strong>Guide refresh · {{ label(entry.guide.status) }}</strong>
              <span>{{ pricingGuideName(entry.guide.scope.guideType) }} · {{ entry.guide.scope.currency }}</span>
              <span v-if="entry.guide.finishedAt">Finished {{ time(entry.guide.finishedAt) }}</span>
              <span v-if="entry.guide.evidence">Minimum {{ entry.guide.evidence.minimum }} · Maximum {{ entry.guide.evidence.maximum }}
                · Average {{ entry.guide.evidence.average }} · Quantity weighted {{ entry.guide.evidence.quantityWeighted }}
                · {{ entry.guide.evidence.sampleCount }} samples</span>
              <span v-if="entry.guide.failure">{{ pricingReason(entry.guide.failure) }}</span>
            </template>
            <template v-if="entry.batchLine">
              <a :href="pricingBatchLink(entry.id)">Pricing batch · {{ label(entry.batchLine.state) }}</a>
              <span>Proposed {{ priceText(entry.batchLine.snapshot.recommendation?.price) }} · Confirmed {{ priceText(entry.batchLine.confirmation?.price) }}</span>
            </template>
          </li>
        </ul>
        <div v-if="lotCursors.length || lot.nextBefore" class="body actions">
          <button v-if="lotCursors.length" type="button" :disabled="loading" @click="lotCursors.pop(); load()">Newer events</button>
          <button v-if="lot.nextBefore" type="button" :disabled="loading" @click="lotCursors.push(lot.nextBefore); load()">Older events</button>
        </div>
      </section>
    </template>

    <template v-if="batchId && batch">
      <section class="panel" aria-label="Exact pricing selection">
        <header class="panel-head">
          <h2>{{ batch.sentAt ? 'Pricing batch progress' : 'Pricing batch preview' }}</h2>
          <div class="actions">
            <a href="#observations/publication">Publication journal</a>
            <button type="button" :disabled="loading || busy" @click="load()">Check batch progress</button>
          </div>
        </header>
        <div class="body">
          <p>{{ batch.lines.length }} selected · Previewed <time :datetime="batch.createdAt">{{ time(batch.createdAt) }}</time></p>
          <template v-if="batch.sentAt">
            <p>Authorized at <time :datetime="batch.sentAt">{{ time(batch.sentAt) }}</time> · {{ batch.sendReason }}</p>
            <p>{{ batch.lines.filter(line => line.intentId).length }} authorized · {{ batch.lines.filter(line => line.confirmation).length }} confirmed by readback</p>
          </template>
          <p v-else>Review the exact selection. A locked or changed lot will show its own outcome.</p>
        </div>
        <div class="batch-lines">
          <article v-for="line in batch.lines" :key="line.bindingId" class="body batch-line">
            <div class="actions">
              <h3><a :href="pricingLotLink(line.bindingId)">{{ pricingLotName(line.snapshot) }}</a></h3>
              <strong v-if="line.state !== 'preview'">{{ label(line.state) }}</strong>
            </div>
            <PricingLotEvidence :row="line.snapshot" :as-of="batch.createdAt" at-preview />
            <p v-if="line.reason && !line.snapshot.reasons.includes(line.reason)">{{ pricingReason(line.reason) }}</p>
            <p v-if="line.confirmation">
              Confirmed price {{ priceText(line.confirmation.price) }} · revision {{ line.confirmation.revision }}
              · <time :datetime="line.confirmation.confirmedAt">{{ time(line.confirmation.confirmedAt) }}</time>
            </p>
            <a v-if="line.intentId" :href="pricingPublicationLink(line.intentId)">Review publication request for lot {{ line.snapshot.lot.inventoryId }}</a>
          </article>
        </div>
        <form v-if="!batch.sentAt" class="body fields" @submit.prevent="send">
          <label>Reason for simulator send <input v-model="batchReason" maxlength="200" required /></label>
          <div><button class="primary" type="submit" :disabled="!validAuthority || !batchReason.trim()">Authorize selected prices</button></div>
        </form>
      </section>
    </template>
  </div>
</template>

<style scoped>
.pricing { display: grid; gap: 14px; min-width: 0; overflow-wrap: anywhere }
.pricing a { color: #295844; text-underline-offset: 2px }
.body { display: grid; gap: 12px; padding: 14px 17px }
.body p, .lot-row p, .batch-line h3 { margin: 0 }
.panel-head, .actions, .check { display: flex; gap: 8px 14px; align-items: center; flex-wrap: wrap }
.check { align-items: baseline }
.check input { width: auto; padding: 0 }
.fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); align-items: end; gap: 12px 14px }
.fields label:not(.check) { display: grid; gap: 6px }
.fields input:not([type=checkbox]), .fields select { width: 100%; min-width: 0 }
.fields p { grid-column: 1 / -1 }
.lot-row { display: grid; grid-template-columns: minmax(150px, 1fr) minmax(150px, 1fr) minmax(220px, 1.75fr); gap: 8px 16px; align-items: start; padding: 13px 17px }
.lot-row + .lot-row, .records li, .batch-line { border-top: 1px solid var(--line) }
.compact-prices { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; margin: 0 }
.compact-prices dt, .muted { color: var(--muted); font-size: 13px }
.compact-prices dd { margin: 3px 0 0; font-weight: 600 }
.row-reason { grid-column: 2 / -1 }
.records { list-style: none; margin: 0; padding: 0 }
.records li { display: flex; align-items: baseline; flex-wrap: wrap; gap: 5px 13px; padding: 10px 17px }
.rule-history { margin-top: 8px }
@media (max-width: 890px) {
  .lot-row { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) }
  .compact-prices, .row-reason { grid-column: 1 / -1 }
}
@media (max-width: 560px) {
  .lot-row, .fields { grid-template-columns: minmax(0, 1fr) }
  .compact-prices { gap: 3px }
}
</style>
