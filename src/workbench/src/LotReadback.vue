<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { api, type InventoryObservationPage, type LotReadbackPage } from './api'
import { contentLabel } from './setContents'
import { time } from './presentation'
import { recordedOfferPrice } from './receiving'

const props = defineProps<{ workspaceId: string; sweepId: string; refreshKey: InventoryObservationPage; connected: boolean; selected: boolean }>()
const emit = defineEmits<{ failure: [unknown] }>()
const title = 'Bound lot comparison'
const heading = ref<HTMLElement>()
const page = shallowRef<LotReadbackPage>()
const error = ref('')
const cursors = ref<string[]>([])
const cursor = computed(() => cursors.value.at(-1) || '')
const stateNames = {
  matched: 'Matches recorded terms', mismatch: 'Terms differ', missing: 'Missing from complete sweep',
  unverified: 'Needs verification'
}
const reasons: Record<string, string> = {
  no_sweep: 'No inventory sweep is available.',
  incomplete_sweep: 'Coverage is incomplete.',
  sweep_predates_binding_evidence: 'This sweep predates the evidence for the binding.',
  lot_not_observed: 'This lot ID was not observed.',
  local_offer_unverified: 'The local offer could not be verified.',
  local_quantity_baseline_unverified: 'The confirmed listing quantity did not establish a target for all backed units.',
  local_backing_unverified: 'The current receipt backing needs review.',
  local_price_unverified: 'The local price needs verification.',
  price_currency_unverified: 'The local price and the simulator price have no verified common currency.',
  observed_price_unknown: 'No verified listing price was recorded.',
  catalog_identity_mismatch: 'Catalog details differ.',
  description_mismatch: 'The buyer-visible description changed.',
  quantity_mismatch: 'The quantities differ.',
  unit_price_mismatch: 'The unit prices differ.',
  scope_mismatch: 'The available or stockroom status changed.'
}
function scopeName(scope: string) { return scope === 'Y' ? 'Available' : 'Stockroom A' }

watch([() => props.sweepId, () => props.workspaceId, () => props.refreshKey, () => props.connected, cursor], async (_, __, onCleanup) => {
  let active = true
  onCleanup(() => { active = false })
  page.value = undefined
  error.value = ''
  if (!props.connected) return
  try {
    const result = await api.lotReadback(props.workspaceId, props.sweepId, cursor.value)
    if (active) page.value = result
  } catch (reason) {
    if (active) {
      error.value = 'Could not verify the lot comparison. Refresh to try again.'
      emit('failure', reason)
    }
  }
}, { immediate: true })

async function turnPage(after?: string) {
  if (after) cursors.value.push(after)
  else cursors.value.pop()
  await nextTick()
  heading.value?.focus()
}
</script>

<template>
  <section class="panel readback" :aria-label="title">
    <header class="panel-head"><h2 ref="heading" tabindex="-1">{{ title }}</h2></header>
    <p v-if="error" class="warning" role="alert">{{ error }}</p>
    <p v-else-if="!page" class="empty" role="status">{{ connected ? 'Reading bound lots…' : 'Lot comparison unavailable.' }}</p>
    <template v-else>
      <p v-if="page.attempt && page.rows.length" class="context">{{ selected ? 'Selected sweep' : 'Latest attempt' }} · {{ page.attempt.status }} · started
        <time :datetime="page.attempt.startedAt">{{ time(page.attempt.startedAt) }}</time>.
        Compared with local offers as of <time :datetime="page.asOf">{{ time(page.asOf) }}</time>.
      </p>
      <p v-if="!page.rows.length" class="empty">{{ cursor ? 'No more bound lots.' : 'No active lot bindings to compare.' }}</p>
      <article v-for="row in page.rows" :key="row.bindingId" :aria-label="'Bound lot ' + row.inventoryId">
        <div class="summary"><h3>Lot {{ row.inventoryId }}</h3><strong :class="{ attention: row.state !== 'matched' }">{{ stateNames[row.state] }}</strong></div>
        <p v-if="row.expected.setContents">{{ contentLabel(row.expected.setContents) }}</p>
        <ul v-if="row.issues.length" class="issues">
          <li v-for="issue in row.issues" :key="issue">{{ reasons[issue] || issue }}</li>
        </ul>
        <details>
          <summary>Compare terms for lot {{ row.inventoryId }}</summary>
          <div class="terms">
            <div><h4>Local offer</h4>
              <p>Expected quantity {{ row.expected.quantity ?? 'unknown' }} · {{ row.expected.backedQuantity ?? 'Unknown' }} currently backed</p>
              <p>Unit price {{ recordedOfferPrice(row.expected) }}</p>
              <p>Expected scope {{ scopeName(row.expected.scope) }} · Original confirmed quantity {{ row.expected.initialQuantity }}</p>
              <p class="description">{{ row.expected.description || 'No buyer-visible description at confirmation.' }}</p>
            </div>
            <div><h4>Simulator observation</h4>
              <template v-if="row.lot">
                <p>Observed quantity {{ row.lot.quantity }} · {{ scopeName(row.lot.scope) }}</p>
                <p>Unit price {{ row.lot.unitPrice ? 'USD ' + row.lot.unitPrice : 'unknown' }}</p>
                <p class="description">{{ row.lot.description || 'No buyer-visible description recorded.' }}</p>
              </template>
              <p v-else>Quantity, price and description unknown for this sweep.</p>
            </div>
          </div>
          <p>Local offer {{ row.offerId }}</p>
          <a :href="'#observations/publication/' + row.offerId">Manage listing for lot {{ row.inventoryId }}</a>
          <a :href="'#observations/' + row.bindingSweepId + '/lots/' + row.inventoryId">View binding and receipt sources for lot {{ row.inventoryId }}</a>
        </details>
      </article>
      <div v-if="cursor || page.nextAfter" class="paging">
        <button v-if="cursor" @click="turnPage()">Previous bound lots</button>
        <button v-if="page.nextAfter" @click="turnPage(page.nextAfter)">Next bound lots</button>
      </div>
    </template>
  </section>
</template>

<style scoped>
.readback { margin-bottom: 16px; overflow-wrap: anywhere }
.context, article, .paging { padding: 12px 17px; border-top: 1px solid var(--line) }
article { display: grid; gap: 6px }
.summary, .paging { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px 16px }
h3, h4 { margin: 0; font-size: 15px }
.summary strong { font-size: 13px }
.attention { color: #81420d }
.issues { margin: 0; padding-left: 20px }
summary { cursor: pointer; padding-block: 4px; width: fit-content; max-width: 100% }
.terms { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; margin-block: 6px }
.terms > div { display: grid; align-content: start; gap: 4px; padding: 10px 12px; background: var(--soft) }
.description { white-space: pre-wrap }
@media (max-width: 580px) { .terms { grid-template-columns: 1fr } }
</style>
