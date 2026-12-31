<script setup lang="ts">
import { computed } from 'vue'
import type { components } from './schema'
import { ContractFailure, read, type Catalog, type Location } from './api'
import * as valid from './validators.cjs'
import { useDestinationLock } from './useDestinationLock'
import { useRankedBins } from './useRankedBins'
import RankedBinCards from './RankedBinCards.vue'

const props = defineProps<{
  item: Catalog; workspaceId: string; csrf: string; asOf: string; ready: boolean; selected: string
  request?: components['schemas']['StockPartOutBinRequest']; destinations: Location[]
}>()
const emit = defineEmits<{ choose: [bin: Location]; failure: [reason: unknown] }>()
const failure = (reason: unknown) => emit('failure', reason)
const lock = useDestinationLock(() => props.workspaceId, () => props.ready, failure,
  () => props.selected, () => props.item, () => props.asOf)
const scope = computed(() => JSON.stringify(props.request) ?? '')
const ranking = useRankedBins(() => props.workspaceId, () => props.item, () => props.request?.incoming,
  () => props.ready, lock, failure, {
    key: () => scope.value,
    async load() {
      const result = await read('receiving/part-out/bins', valid.AddPartBinSuggestions, {
        method: 'POST', body: scope.value, headers: {
          'Content-Type': 'application/json', 'X-Workspace-Id': props.workspaceId, 'X-CSRF-Token': props.csrf
        }
      })
      const active = new Map(props.destinations.map(l => [l.id, l]))
      const seen = new Set<string>()
      for (const { location } of result.bins) {
        const entry = active.get(location.id)
        if (seen.has(location.id) || !entry || entry.revision !== location.revision ||
            entry.code !== location.code || entry.name !== location.name) throw new ContractFailure()
        seen.add(location.id)
      }
      return result
    }
  })
</script>

<template>
  <section class="suggestions" aria-label="Suggested output bins">
    <p v-if="!request" role="status">Check the input and the items and quantities on all assigned outputs to see suggestions.</p>
    <template v-else>
      <div class="summary">
        <strong>Place {{ request.incoming }} × {{ item.itemNumber }}</strong>
        <button type="button" :disabled="!ready || ranking.busy.value" @click="ranking.refresh()">Refresh suggestions</button>
      </div>
      <small>Includes {{ request.assigned.length }} other assigned {{ request.assigned.length === 1 ? 'line' : 'lines' }}.
        Current fill assumes the inputs are removed and those pieces are in place. Confirm the physical label after choosing.</small>
      <p v-if="ranking.error.value || lock.error.value" class="warning" role="status">{{ ranking.error.value || lock.error.value }}</p>
      <p v-else-if="!ready || !ranking.page.value" role="status">Checking bins and space…</p>
      <p v-else-if="!ranking.rows.value.length" role="status">No available bins fit this output with the other assigned pieces.
        <template v-if="request.assigned.length">Check the other labels and restrictions. Choose <strong>Clear destination</strong> on any line that needs a new bin.</template></p>
      <RankedBinCards v-else :rows="ranking.rows.value" :scope="scope" :selected="selected"
        :disabled="!lock.ready.value" :lock-status="lock.lockStatus" @choose="emit('choose', $event)" />
    </template>
  </section>
</template>

<style scoped>
.suggestions{display:grid;gap:8px;min-width:0}
.summary{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}
.suggestions p{margin:0}
</style>
