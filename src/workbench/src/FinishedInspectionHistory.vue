<script setup lang="ts">
import { ref } from 'vue'
import type { readFinishedInspections } from './api'
import { time } from './presentation'
import { contentKey, contentLabel, type Contents } from './setContents'

type InspectionPage = Awaited<ReturnType<typeof readFinishedInspections>>
const props = defineProps<{
  recordedContents?: Contents
  page?: InspectionPage; pageNumber: number; verified: boolean
  loading: boolean; error: string; connected: boolean; current: boolean
}>()
const emit = defineEmits<{ refresh: []; page: [direction: 'newer' | 'older'] }>()
const heading = ref<HTMLElement>()
const assessments: Record<string, string> = {
  missing: 'Missing', extra: 'Extra units', match: 'Item matches', damaged: 'Damaged',
  mismatch: 'Item differs', uncertain: 'Uncertain'
}

function assessmentLabel(entry: InspectionPage['rows'][number]) {
  if (entry.assessment === 'match' && contentKey(entry.observedContents) !== contentKey(props.recordedContents)) {
    return 'Box or instructions differ'
  }
  return assessments[entry.assessment]
}

function changePage(direction: 'newer' | 'older') {
  heading.value?.focus()
  emit('page', direction)
}
</script>

<template>
  <section class="inspection-history" aria-label="Finished item inspection history">
    <div class="history-actions">
      <h3 ref="heading" tabindex="-1">Count and inspection history</h3>
      <button type="button" :disabled="!connected || !current || loading" @click="emit('refresh')">Refresh inspection history</button>
    </div>
    <p v-if="error" class="warning" role="status">{{ error }}</p>
    <p v-else-if="!connected" role="status">Connect to read inspection history.</p>
    <p v-else-if="loading" role="status">Reading inspection history…</p>
    <p v-else-if="!current" role="status">Verify the position to read its inspection history.</p>
    <template v-else-if="page">
      <div v-if="verified" class="inspection-status" :class="{ warning: page.reviewRequired }" role="status">
        <strong>{{ page.disposition?.state === 'lost' ? 'Lost · inspection history retained' : page.reviewRequired ? 'Review required' : 'No open review' }}</strong>
        <span>Inspection version {{ page.inspectionVersion }}</span>
        <p v-if="page.reviewRequired">Transfer is on hold until a clean physical recheck closes the review.</p>
      </div>
      <p v-if="!page.rows.length">No inspections recorded.</p>
      <ul v-else role="list">
        <li v-for="entry in page.rows" :key="entry.commandId">
          <strong>{{ assessmentLabel(entry) }} · Counted {{ entry.countedQuantity }}</strong>
          <span>{{ entry.locationCode }} · <time :datetime="entry.recordedAt">{{ time(entry.recordedAt) }}</time></span>
          <p v-if="entry.observedContents">Observed contents · {{ contentLabel(entry.observedContents) }}</p>
          <p>{{ entry.reason }}</p>
          <span v-if="entry.closedReview">Review closed by this inspection</span>
          <span v-else-if="entry.reviewRequired">Review required after this inspection</span>
          <details>
            <summary>Inspection receipt</summary>
            <span>Inspection version {{ entry.version }} · Position revision {{ entry.stockRevision }}</span>
            <span>Bin label revision {{ entry.locationRevision }}</span>
            <span>Command ID {{ entry.commandId }}</span>
            <span>Receipt reference {{ entry.correlationId }}</span>
            <span v-if="entry.discrepancyId">Discrepancy ID {{ entry.discrepancyId }}</span>
          </details>
        </li>
      </ul>
      <div v-if="pageNumber > 1 || page.nextBefore !== undefined" class="history-actions">
        <button type="button" :disabled="pageNumber === 1" @click="changePage('newer')">Newer inspections</button>
        <button type="button" :disabled="page.nextBefore === undefined" @click="changePage('older')">Older inspections</button>
      </div>
    </template>
  </section>
</template>

<style scoped>
.inspection-history { display: grid; gap: .6rem; margin-top: .45rem; padding: .65rem; border: 1px solid var(--line); border-radius: 6px }
.history-actions { display: flex; align-items: center; flex-wrap: wrap; gap: .5rem }
h3 { margin: 0 auto 0 0; font-size: 1rem }
.inspection-status { display: grid; gap: .25rem; padding: .55rem; border-radius: 6px }
.inspection-status:not(.warning) { background: var(--soft) }
ul { display: grid; gap: .5rem; padding: 0; margin: 0; list-style: none }
li { display: grid; gap: .25rem; border-top: 1px solid var(--line); padding-top: .5rem }
li p { white-space: pre-wrap }
p { margin: 0 }
details span { display: block }
</style>
