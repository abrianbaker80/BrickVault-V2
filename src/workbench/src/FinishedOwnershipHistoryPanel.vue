<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { ContractFailure, explain, readFinishedOwnership, type FinishedOwnershipHistory } from './api'
import { time } from './presentation'
import { contentLabel } from './setContents'
import { money } from './receiving'

const props = defineProps<{ latest: FinishedOwnershipHistory; workspaceId: string; current: boolean }>()
const emit = defineEmits<{ failure: [unknown] }>()
const open = ref(false), cursors = ref<number[]>([]), before = computed(() => cursors.value.at(-1))
const older = shallowRef<FinishedOwnershipHistory>(), error = ref(''), retry = ref(0)
const page = computed(() => before.value ? older.value : props.latest)
watch([before, () => props.latest, () => props.current, open, retry], async ([cursor], _, cleanup) => {
  let current = true
  cleanup(() => { current = false })
  older.value = undefined
  error.value = ''
  if (!cursor || !open.value || !props.current) return
  try {
    const result = await readFinishedOwnership(props.workspaceId, props.latest.positionId, cursor)
    if (!current) return
    if (result.ownershipVersion !== props.latest.ownershipVersion) throw new ContractFailure()
    older.value = result
  } catch (problem) {
    if (current) { error.value = explain(problem); emit('failure', problem) }
  }
})
</script>

<template>
  <details @toggle="open = ($event.target as HTMLDetailsElement).open">
    <summary>Listing ownership history</summary>
    <p v-if="error" role="alert">{{ error }} <button type="button" @click="retry++">Retry history</button></p>
    <ul v-if="page"><li v-for="row in page.rows" :key="row.command.commandId">
      <strong>{{ row.command.action === 'bind' ? 'Linked' : 'Retired' }} simulator inventory {{ row.command.inventoryId }} · Version {{ row.version }}</strong>
      <span>{{ time(row.recordedAt) }} · {{ row.command.confirmedLocationCode }} · {{ money(row.command.unitPriceMinor, row.command.currency) }}</span>
      <span v-if="row.command.setContents">{{ contentLabel(row.command.setContents) }}</span>
      <span class="terms">Buyer description · {{ row.command.description || 'None recorded' }}</span>
      <span>{{ row.command.reason }}</span>
      <small>Offer {{ row.command.offerId }} · Read {{ row.command.sweepId }} · Receipt {{ row.correlationId }}</small>
    </li></ul>
    <button v-if="before" type="button" @click="cursors.pop()">Newer ownership decisions</button>
    <button v-if="page?.nextBefore" type="button" @click="cursors.push(page.nextBefore)">Earlier ownership decisions</button>
  </details>
</template>
<style scoped>
li { display: grid; gap: .3rem; padding-block: .4rem }
.terms { white-space: pre-wrap; unicode-bidi: isolate }
</style>
