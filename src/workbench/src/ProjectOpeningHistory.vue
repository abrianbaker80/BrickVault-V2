<script setup lang="ts">
import { onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ContractFailure, explain, read, verifyOpeningReservation } from './api'
import { time } from './presentation'
import type { components } from './schema'
import * as valid from './validators.cjs'

const props = defineProps<{ workspaceId: string; projectId: string; asOf: string; ready: boolean }>()
const emit = defineEmits<{ failure: [unknown] }>()
const labels = { hold: 'Reserved', release: 'Released', checkout: 'Checked out', return: 'Inspected return' } as const
type Entry = components['schemas']['ProjectOpeningReservationEvidence']
const rows = shallowRef<Entry[]>([]), after = ref<string | null>(null)
const open = ref(false), loading = ref(false), loaded = ref(false), error = ref('')
let generation = 0
async function load(older = false) {
  if (!props.ready || !open.value || (older && !after.value)) return
  const run = ++generation
  loading.value = true; error.value = ''
  const query = older && after.value ? '?' + new URLSearchParams({ after: after.value }) : ''
  try {
    const page = await read('build-projects/' + encodeURIComponent(props.projectId) + '/opening-reservations' + query,
      valid.ProjectOpeningReservationHistory, { headers: { 'X-Workspace-Id': props.workspaceId } })
    if (run !== generation) return
    const prior = older ? rows.value : []
    const seen = new Set(prior.map(e => e.command.commandId))
    if (page.projectId !== props.projectId || (older && !page.rows.length) ||
        (page.nextAfter && (page.rows.length !== 25 || page.rows.at(-1)?.command.commandId !== page.nextAfter))) throw new ContractFailure()
    for (const entry of page.rows) {
      const c = entry.command
      if (c.projectId !== props.projectId || seen.has(c.commandId)) throw new ContractFailure()
      verifyOpeningReservation(c, entry.receipt)
      if ((c.action === 'checkout' || c.action === 'return') && (!c.projectLocationId || c.projectLocationId === c.locationId ||
          !c.projectLocationRevision || !c.locationRevision || !c.confirmedProjectBinCode || c.inspected !== (c.action === 'return'))) throw new ContractFailure()
      seen.add(c.commandId)
    }
    rows.value = [...prior, ...page.rows]; after.value = page.nextAfter; loaded.value = true
  } catch (reason) {
    if (run === generation) { error.value = explain(reason); emit('failure', reason) }
  } finally { if (run === generation) loading.value = false }
}
watch([open, () => props.ready, () => props.asOf], () => {
  ++generation; loading.value = false
  if (open.value && props.ready) void load()
})
onBeforeUnmount(() => { ++generation })
</script>
<template>
  <section class="opening-history" aria-label="Opening reservation history">
    <button type="button" :aria-expanded="open" :disabled="!ready && !open" @click="open = !open">Opening reservation history</button>
    <template v-if="open">
      <p v-if="loading" role="status">Reading opening reservation history…</p>
      <p v-if="error" role="alert">{{ error }} <button type="button" :disabled="!ready || loading" @click="load()">Retry history</button></p>
      <p v-if="loaded && !loading && !error && !rows.length">No opening reservation decisions recorded for this project.</p>
      <ol v-if="rows.length">
        <li v-for="{ command, receipt, recordedAt } in rows" :key="command.commandId">
          <strong>{{ labels[command.action] }} · {{ command.quantity }} opening pieces</strong>
          <p v-if="command.action === 'checkout'">{{ command.confirmedBinCode }} → {{ command.confirmedProjectBinCode }}</p>
          <p v-else-if="command.action === 'return'">{{ command.confirmedProjectBinCode }} → {{ command.confirmedBinCode }}</p>
          <p v-else>{{ command.confirmedBinCode }}</p>
          <p>Listing {{ command.inventoryId }} · Project revision {{ command.projectRevision }} · {{ command.reason }}</p>
          <small>{{ time(recordedAt) }} · Reservation {{ command.holdId }} · Revision {{ receipt.revision }}</small>
          <small>Command {{ command.commandId }} · Correlation {{ receipt.correlationId }}</small>
        </li>
      </ol>
      <button v-if="after && !error" type="button" :disabled="!ready || loading" @click="load(true)">Earlier opening decisions</button>
    </template>
  </section>
</template>
<style scoped>
.opening-history { border-top: 1px solid var(--line); padding: 1rem; overflow-wrap: anywhere }
li { margin-block: .75rem } p { margin-block: .2rem } small { display: block }
</style>
