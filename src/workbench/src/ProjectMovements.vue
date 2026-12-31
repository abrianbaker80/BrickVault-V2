<script setup lang="ts">
import { onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ContractFailure, explain, read } from './api'
import { partDescription, type Project } from './buildProjects'
import { lossReceiptLink, quarantineLink } from './countLinks'
import type { components } from './schema'
import * as valid from './validators.cjs'
import { time } from './presentation'

const props = defineProps<{ workspaceId: string; project: Project; ready: boolean }>()
const emit = defineEmits<{ failure: [unknown] }>()
type Page = components['schemas']['ProjectMovementPage']
type Movement = Page['entries'][number]
const labels = {
  'project-checkout': 'Checked out', 'project-return': 'Inspected return', 'project-use': 'Personal use', 'project-output': 'Finished item',
  'quarantine': 'Quarantined', 'stock-loss': 'Witnessed loss'
}
const opened = ref(false), reading = ref(false), error = ref('')
const rows = shallowRef<Movement[]>([]), next = ref<string | null>(null), asOf = ref('')
let generation = 0
function link(row: Movement) {
  if (row.kind === 'quarantine') return quarantineLink(row.locationId, row.positionId, row.receiptId)
  if (row.kind === 'stock-loss') return lossReceiptLink(row.locationId, row.positionId, row.receiptId)
  return '#inventory/' + row.receiptId
}
async function load(earlier = false) {
  if (!props.ready || reading.value) return
  const request = ++generation
  const { id, revision } = props.project
  reading.value = true
  error.value = ''
  try {
    const query = new URLSearchParams({ through: String(revision) })
    if (earlier && next.value) query.set('before', next.value)
    const page = await read('build-projects/' + encodeURIComponent(id) + '/custody?' + query,
      valid.ProjectMovementPage, { headers: { 'X-Workspace-Id': props.workspaceId, 'X-BrickVault-Project-Use': '1' } })
    if (request !== generation) return
    const prior = earlier ? rows.value : []
    const seen = new Set(prior.map(row => row.commandId))
    if (page.projectId !== id || page.throughRevision !== revision || (earlier && !page.entries.length) ||
        (page.nextBefore && (page.entries.length !== 25 || page.entries.at(-1)?.commandId !== page.nextBefore))) throw new ContractFailure()
    for (const row of page.entries) {
      const move = row.kind === 'project-checkout' || row.kind === 'project-return'
      if (seen.has(row.commandId) || row.projectRevision > revision || move !== !!row.destinationId ||
          move !== !!row.destinationCode || row.destinationId === row.locationId ||
          (row.kind === 'project-checkout') !== (row.checkoutCommandId === row.commandId)) throw new ContractFailure()
      seen.add(row.commandId)
    }
    rows.value = prior.concat(page.entries)
    next.value = page.nextBefore
    if (!earlier) asOf.value = page.asOf
  } catch (reason) {
    if (request === generation) { error.value = explain(reason); emit('failure', reason) }
  } finally {
    if (request === generation) reading.value = false
  }
}
function showUse() {
  document.getElementById('project-use-' + props.project.id)?.focus()
}
onBeforeUnmount(() => { ++generation })
watch(opened, visible => {
  if (visible) void load()
  else { ++generation; reading.value = false }
})
</script>

<template>
  <section class="movements" aria-label="Project movements">
    <button type="button" :aria-expanded="opened" :disabled="!ready && !opened" @click="opened = !opened">Project movements</button>
    <template v-if="opened">
      <button type="button" :disabled="reading || !ready" @click="load()">Refresh movements</button>
      <p v-if="error" role="alert">{{ error }}</p>
      <p v-if="reading" role="status">Reading movements…</p>
      <small v-if="asOf">Read {{ time(asOf) }} · Through revision {{ project.revision }}</small>
      <p v-if="project.useCommandId && project.workflow?.permanentUse === 'personal'">
        These movements cover purchased pieces. <button type="button" @click="showUse">View all materials used</button>
        Opening reservation history lists opening checkouts and returns.
      </p>
      <p v-if="!rows.length && !reading && !error && asOf">{{ project.useCommandId ? 'No receipt movements recorded for this build.' : 'No checkout, return, quarantine or loss recorded for this build.' }}</p>
      <ol v-if="rows.length">
        <li v-for="row in rows" :key="row.commandId">
          <strong>{{ labels[row.kind] }} · {{ row.quantity }} × {{ row.catalog.itemNumber }} · {{ row.catalog.name }}</strong>
          <p>{{ partDescription(row.catalog) }}</p>
          <p>{{ row.sourceCode }}<template v-if="row.destinationCode"> → {{ row.destinationCode }}</template>
            · {{ row.projectName }} · Revision {{ row.projectRevision }}</p>
          <p v-if="!row.destinationCode">{{ row.reason }}</p>
          <a :href="'#inventory/lot/' + row.deliveryId">{{ row.purchaseReference }} · {{ row.deliveryReference }}</a>
          <a v-if="row.kind !== 'project-use' && row.kind !== 'project-output'" :href="link(row)">{{ row.destinationCode ? 'Inspect destination' : 'View receipt' }}</a>
          <small>{{ time(row.recordedAt) }} · Checkout {{ row.checkoutCommandId }}</small>
          <small v-if="row.commandId !== row.checkoutCommandId">Command ID {{ row.commandId }}</small>
          <small>Correlation ID {{ row.correlationId }}</small>
        </li>
      </ol>
      <button v-if="next" type="button" :disabled="reading || !ready" @click="load(true)">Earlier movements</button>
    </template>
  </section>
</template>

<style scoped>
.movements { border-top: 1px solid var(--line); padding: 1rem; overflow-wrap: anywhere }
button, a { margin: .25rem .6rem .25rem 0 }
ol { list-style: none; padding: 0; margin: 0 }
li { border-top: 1px solid var(--line); padding: .8rem 0; margin-top: .7rem }
small { display: block; color: var(--muted) }
p { margin: .2rem 0 }
</style>
