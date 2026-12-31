<script setup lang="ts">
import { computed } from 'vue'
import type { AddPartBins } from './addPart'

const props = defineProps<{ row: AddPartBins['bins'][number]; locked: boolean; inButton?: boolean }>()
const fit = computed(() => props.row.fit)
const percent = new Intl.NumberFormat(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 })
const currentLabel = computed(() => fit.value?.currentFill != null
  ? 'Current fill ' + percent.format(fit.value.currentFill) + '%' : 'Current fill unmeasured')
const projectedLabel = computed(() => fit.value?.projectedFill != null
  ? 'Projected fill ' + percent.format(fit.value.projectedFill) + '%' : 'Projected fill unmeasured')
const bar = computed(() => {
  if (!fit.value || fit.value.currentFill === null || fit.value.projectedFill === null) return
  const current = Math.min(100, fit.value.currentFill)
  const incoming = Math.max(0, Math.min(100, fit.value.projectedFill) - current)
  return { current: current + '%', incoming: incoming ? incoming + '%' : null }
})
</script>

<template>
  <span class="evidence">
    <small v-if="locked">Matches bin lock</small>
    <small>{{ row.matchingQuantity ? row.matchingQuantity + (row.matchingQuantity === 1 ? ' matching piece' : ' matching pieces') : 'No matching pieces' }}
      · {{ row.remainingQuantity === null ? 'No piece limit set' : row.remainingQuantity + (row.remainingQuantity === 1 ? ' space' : ' spaces') }}</small>
    <template v-if="fit">
      <span class="fill">
        <span v-if="bar" class="fill-bar" :role="inButton ? undefined : 'img'"
          :aria-hidden="inButton ? true : undefined" :aria-label="inButton ? undefined : currentLabel + '. ' + projectedLabel">
          <span class="current" :style="{ width: bar.current }"></span>
          <span v-if="bar.incoming" class="incoming" :style="{ width: bar.incoming }"></span>
        </span>
        <span class="fill-labels" :aria-hidden="bar && !inButton ? true : undefined">
          <small>{{ currentLabel }}</small><small>{{ projectedLabel }}</small>
        </span>
      </span>
      <small><strong>Score {{ fit.score }}</strong></small>
      <small v-for="(reason, index) in fit.reasons" :key="index">{{ reason }}</small>
    </template>
  </span>
</template>

<style scoped>
.evidence, .fill { display: grid; gap: .25rem; min-width: 0 }
.evidence small { color: var(--muted); line-height: 1.35 }
.fill-labels { display: flex; justify-content: space-between; gap: .25rem .6rem; flex-wrap: wrap; font-variant-numeric: tabular-nums }
.fill-bar { display: flex; height: .6rem; overflow: hidden; border-radius: .25rem; background: #ebefea; outline: 1px solid #8c9b90 }
.fill-bar span { height: 100%; display: block }
.current { background: #286343 }
.incoming { background: #84ba98; border-inline-start: 1px solid #f5fff6 }
</style>
