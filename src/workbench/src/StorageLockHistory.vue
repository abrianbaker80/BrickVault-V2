<script setup lang="ts">
import { ref, shallowRef, watch } from 'vue'
import { ApiFailure, ContractFailure, explain, read } from './api'
import type { BinLockPart } from './binLocks'
import type { components } from './schema'
import { StorageLockHistory as validHistory } from './validators.cjs'

const props = defineProps<{
  workspaceId: string; locationId: string; part: BinLockPart; version: number; ready: boolean; asOf: string
}>()
const emit = defineEmits<{ failure: [reason: unknown]; reload: [] }>()
const opened = ref(false), busy = ref(false), issue = ref(''), retry = ref(0)
const stale = ref(false)
const starts = ref([''])
const result = shallowRef<components['schemas']['StorageLockHistory']>()

watch([() => props.workspaceId, () => props.locationId, () => props.version, opened],
  () => { starts.value = [''] }, { flush: 'sync' })
watch([opened, () => props.ready, () => props.asOf, starts, retry], async (_, __, cleanup) => {
  let current = true
  cleanup(() => { current = false })
  issue.value = ''
  stale.value = false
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
    if (current) {
      stale.value = error instanceof ApiFailure && error.detail?.code === 'bin_lock_stale'
      issue.value = explain(error)
      emit('failure', error)
    }
  } finally { if (current) busy.value = false }
})
</script>

<template>
  <details @toggle="opened = ($event.currentTarget as HTMLDetailsElement).open">
    <summary>Part and color history</summary>
    <p v-if="!ready" role="status">Reconnect and refresh to see this part’s history.</p>
    <p v-else-if="busy" role="status">Reading stock positions…</p>
    <p v-else-if="issue" class="warning" role="alert">{{ issue }}
      <button v-if="stale" type="button" @click="emit('reload')">Reload bin lock</button>
      <button v-else type="button" @click="retry++">Retry history</button>
    </p>
    <template v-else-if="result">
      <p>Confirmed matches in all bins and conditions, including empty positions. Older positions without a confirmed identity are excluded. Receipt transfers create new positions. A finished item keeps one position. Open the item to see its previous bins.</p>
      <p v-if="!result.positions.length" role="status">No positions with a confirmed matching identity on this page.</p>
      <ul v-else aria-label="Matching stock positions">
        <li v-for="row of result.positions" :key="row.positionId">
          <strong>{{ row.code }} · {{ row.condition }}</strong>
          <template v-if="row.origin === 'opening-project'">
            <span>{{ row.introduced }} checked out here · {{ row.remaining }} now in bin</span>
            <a :href="'#locations/' + row.locationId">Project bin details</a>
          </template>
          <template v-else>
            <span>{{ row.introduced }} placed · {{ row.remaining }} now in bin</span>
            <a v-if="row.origin === 'receipt'" :href="'#inventory/' + row.positionId">Position timeline</a>
            <a v-else-if="row.origin === 'project-output'" :href="'#inventory/finished/' + row.positionId">Finished item</a>
            <a v-else :href="'#locations/' + row.locationId">Opening bin details</a>
          </template>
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
