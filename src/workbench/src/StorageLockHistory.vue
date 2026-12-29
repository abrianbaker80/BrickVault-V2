<script setup lang="ts">
import { ref, shallowRef, watch } from 'vue'
import { ContractFailure, explain, read } from './api'
import type { BinLockPart } from './binLocks'
import type { components } from './schema'
import { StorageLockHistory as validHistory } from './validators.cjs'

const props = defineProps<{
  workspaceId: string; locationId: string; part: BinLockPart; version: number; ready: boolean; asOf: string
}>()
const emit = defineEmits<{ failure: [reason: unknown] }>()
const opened = ref(false), busy = ref(false), issue = ref(''), retry = ref(0)
const starts = ref([''])
const result = shallowRef<components['schemas']['StorageLockHistory']>()

watch([() => props.workspaceId, () => props.locationId, () => props.version, opened],
  () => { starts.value = [''] }, { flush: 'sync' })
watch([opened, () => props.ready, () => props.asOf, starts, retry], async (_, __, cleanup) => {
  let current = true
  cleanup(() => { current = false })
  issue.value = ''
  result.value = undefined
  busy.value = opened.value && props.ready
  if (!busy.value) return
  const { locationId, version, workspaceId, part } = props
  const params = new URLSearchParams({ locationId, version: String(version) })
  const after = starts.value.at(-1)!
  if (after) params.set('after', after)
  try {
    const page = await read('storage-rules/lock-history?' + params, validHistory, { headers: { 'X-Workspace-Id': workspaceId } })
    if (!current) return
    if (page.locationId !== locationId || page.version !== version ||
        page.part.catalogId !== part.catalogId || page.part.source !== part.source ||
        page.part.itemNumber !== part.itemNumber || page.part.colorId !== part.colorId ||
        page.part.variant !== part.variant ||
        page.positions.some((row, i, rows) => row.positionId <= (i ? rows[i - 1].positionId : after)) ||
        (page.nextAfter && (page.positions.length !== 25 || page.nextAfter !== page.positions.at(-1)?.positionId)))
      throw new ContractFailure()
    result.value = page
  } catch (error) {
    if (current) { issue.value = explain(error); emit('failure', error) }
  } finally { if (current) busy.value = false }
})
</script>

<template>
  <details @toggle="opened = ($event.currentTarget as HTMLDetailsElement).open">
    <summary>Part and color history</summary>
    <p v-if="!ready" role="status">Reconnect and refresh to see this part’s history.</p>
    <p v-else-if="busy" role="status">Reading stock positions…</p>
    <p v-else-if="issue" class="warning" role="alert">{{ issue }} <button type="button" @click="retry++">Retry history</button></p>
    <template v-else-if="result">
      <p>All bins and conditions, including empty positions. Moving the same pieces creates another position. Open a timeline to follow the moves.</p>
      <p v-if="!result.positions.length" role="status">No positions with a confirmed matching identity on this page.</p>
      <ul v-else aria-label="Matching stock positions">
        <li v-for="row of result.positions" :key="row.positionId">
          <strong>{{ row.code }} · {{ row.condition }}</strong>
          <span>{{ row.introduced }} placed · {{ row.remaining }} now in bin</span>
          <a v-if="row.origin === 'receipt'" :href="'#inventory/' + row.positionId">Position timeline</a>
          <a v-else :href="'#locations/' + row.locationId">Opening bin details</a>
        </li>
      </ul>
      <div v-if="result.nextAfter || starts.length > 1" class="pages">
        <button type="button" :disabled="starts.length === 1" @click="starts = starts.slice(0, -1)">Previous positions</button>
        <span role="status">Page {{ starts.length }}</span>
        <button type="button" :disabled="!result.nextAfter" @click="result.nextAfter && (starts = [...starts, result.nextAfter])">Next positions</button>
      </div>
    </template>
  </details>
</template>

<style scoped>
summary { cursor: pointer; font-weight: 650; padding: .5rem 0 }
ul { padding: 0; margin: 0; list-style: none }
li, .pages { display: flex; align-items: baseline; gap: .3rem .8rem; flex-wrap: wrap; overflow-wrap: anywhere; padding: .5rem 0 }
li + li { border-top: 1px solid var(--line) }
li a { margin-left: auto }
</style>
