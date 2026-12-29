<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import type { Catalog } from './api'
import { suggestAddPartPrice, type AddPartGuide } from './addPart'
import type { PieceCheck } from './figureInspection'
import { pricingGuideName, pricingReason } from './pricingPresentation'
import { fractionDigits, money } from './receiving'
import { time } from './presentation'

const props = defineProps<{ workspaceId: string; checks: PieceCheck[]; catalog: Catalog[]; currency: string }>()
const emit = defineEmits<{ failure: [unknown] }>()
type Value = { minor: number; rule: string; source: string; until: string }
type Result = { item?: Catalog; required: number; value?: Value; reason?: string }
const rows = computed(() => {
  const catalog = new Map(props.catalog.map(item => [item.id, item]))
  return props.checks.map(check => {
    const part = catalog.get(check.catalogId)
    const item = check.alternateId ? catalog.get(check.alternateId) : part
    const revision = check.alternateId ? check.alternateRevision : check.catalogRevision
    return { required: check.required, item: part?.revision === check.catalogRevision && item?.revision === revision ? item : undefined }
  })
})

const busy = ref(false)
const results = shallowRef<Result[]>([])
let generation = 0
let expiryTimer: number | undefined
function invalidate() {
  generation++
  results.value = []
  window.clearTimeout(expiryTimer)
}
const scopeKey = computed(() => JSON.stringify([props.workspaceId, props.currency, props.checks,
  rows.value.map(row => row.item?.revision)]))
watch(scopeKey, invalidate, { flush: 'sync' })
onBeforeUnmount(invalidate)

function reference(item: Catalog, guide: AddPartGuide, currency: string): Pick<Result, 'value' | 'reason'> {
  const { recommendation, rule, observation } = guide
  if (guide.reason) return { reason: pricingReason(guide.reason) }
  const scope = observation?.scope
  if (!rule || !scope || !observation?.evidence || observation.status !== 'observed' || !observation.finishedAt ||
      !recommendation?.validUntil || recommendation.source !== 'guide-rule' || recommendation.decisionId !== rule.id ||
      recommendation.guideAttemptId !== observation.id || scope.source !== 'bricklink-simulator' ||
      scope.itemType !== 'PART' || scope.itemNumber !== item.itemNumber || scope.coverage !== 'item-condition-color' ||
      scope.condition !== (item.condition === 'new' ? 'N' : 'U') || scope.colorId !== item.colorId || scope.guideType !== rule.guideType ||
      scope.currency !== currency || rule.currency !== currency || recommendation.price.currency !== currency ||
      recommendation.price.scale !== fractionDigits(currency)) return { reason: 'No verified matching guide.' }
  if (!(Date.parse(recommendation.validUntil) > Date.parse(guide.asOf))) return { reason: 'Guide expired.' }
  return { value: { minor: recommendation.price.minor, rule: rule.id, until: recommendation.validUntil,
    source: 'BrickLink simulator · ' + pricingGuideName(scope.guideType) + ' · Recorded ' + time(observation.finishedAt) } }
}

// Remove expired references even when the inspection stays open between checks.
function showCurrent(values: Result[]) {
  const now = Date.now()
  let next = Infinity
  results.value = values.map(row => {
    if (!row.value) return row
    const until = Date.parse(row.value.until)
    if (until <= now) return { ...row, value: undefined, reason: 'Guide expired.' }
    next = Math.min(next, until)
    return row
  })
  if (next !== Infinity)
    expiryTimer = window.setTimeout(() => showCurrent(results.value), Math.min(next - now, 2_147_483_647))
}
const total = computed(() => {
  const first = results.value[0]?.value
  if (!first || !results.value.every(row => row.value?.rule === first.rule)) return
  return results.value.reduce((sum, row) => sum + row.required * row.value!.minor, 0)
})

async function load() {
  if (busy.value || !rows.value.length || !/^[A-Z]{3}$/.test(props.currency)) return
  invalidate()
  busy.value = true
  const request = generation
  const { workspaceId, currency } = props
  const values: Result[] = rows.value.map(row => ({ ...row }))
  let cursor = 0
  async function readNext() {
    while (request === generation && cursor < values.length) {
      const row = values[cursor++], item = row.item
      if (!item?.integrationEligible || item.itemType !== 'part' || item.colorState !== 'known' ||
          item.colorId === null || item.condition === 'unknown') {
        row.reason = 'Review the catalog revision.'
        continue
      }
      if (item.variant !== null) {
        row.reason = 'The guide cannot verify this variant.'
        continue
      }
      try {
        const guide = await suggestAddPartPrice(workspaceId, item.id, item.revision, currency)
        if (request === generation) Object.assign(row, reference(item, guide, currency))
      } catch (reason) {
        if (request !== generation) return
        row.reason = 'Could not read the recorded guide.'
        emit('failure', reason)
      }
    }
  }
  try {
    await Promise.all([readNext(), readNext(), readNext()])
    if (request === generation) showCurrent(values)
  } finally { busy.value = false }
}
</script>

<template>
  <details v-if="checks.length">
    <summary>Component reference values</summary>
    <small>Recorded selling price suggestions for every required piece. Checking prices leaves receipt costs and listings unchanged.</small>
    <button type="button" :disabled="busy || !/^[A-Z]{3}$/.test(currency)" @click="load">Check recorded prices</button>
    <small v-if="!currency">Choose a purchase to set the currency.</small>
    <p v-if="busy" role="status">Checking recorded guides…</p>
    <template v-else-if="results.length">
      <p role="status">
        <strong v-if="total !== undefined">All required pieces · {{ money(total, currency) }}</strong>
        <span v-else-if="results.every(row => !row.value)">No current recorded values for these pieces.</span>
        <span v-else>A total needs a current value for every piece under the same pricing rule.</span>
      </p>
      <div v-for="(row, index) in results" :key="index">
        <strong>{{ row.required }} × {{ row.item ? row.item.itemNumber + ' · ' + row.item.name : 'Changed piece' }}</strong>
        <small v-if="row.item">{{ [row.item.variant, 'Color ID ' + row.item.colorId, row.item.condition, row.item.source].filter(Boolean).join(' · ') }}</small>
        <template v-if="row.value">
          <p>{{ money(row.value.minor, currency) }} each<span v-if="row.required > 1"> · {{ money(row.value.minor * row.required, currency) }} for {{ row.required }}</span></p>
          <small>{{ row.value.source }} · Expires {{ time(row.value.until) }}</small>
        </template>
        <small v-else>{{ row.reason }}</small>
      </div>
    </template>
  </details>
</template>

<style scoped>
details{min-width:0;overflow-wrap:anywhere}
summary{font-weight:600;cursor:pointer}
small{display:block;color:var(--muted)}
details>small,button,p,div{margin-top:.4rem}
div{padding-top:.4rem;border-top:1px solid var(--line)}
</style>
