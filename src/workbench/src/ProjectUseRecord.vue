<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ContractFailure, explain, readProjectUse, type ProjectUseEvidence } from './api'
import { partDescription, type Project } from './buildProjects'
import { time } from './presentation'
import { money } from './receiving'
import { contentLabel } from './setContents'
import ProjectUseCosts from './ProjectUseCosts.vue'
import ProjectUseSources from './ProjectUseSources.vue'

const props = defineProps<{ project: Project; workspaceId: string; ready: boolean }>()
const emit = defineEmits<{ failure: [unknown] }>()
const evidence = shallowRef<ProjectUseEvidence>()
const loading = ref(false), error = ref(''), checkedAt = ref('')
const finished = computed(() => props.project.workflow?.permanentUse === 'resale')
const title = computed(() => finished.value ? 'Recorded finished item' : 'Recorded personal use')
const total = computed(() => [...(evidence.value?.command.inputs ?? []), ...(evidence.value?.command.openingInputs ?? [])]
  .reduce((sum, input) => sum + input.quantity, 0))
const materials = computed(() => {
  if (!evidence.value) return []
  const inputs = new Map(evidence.value.command.inputs.map(input => [input.holdId, input]))
  return evidence.value.materials.map(material => {
    const input = inputs.get(material.holdId)!
    return { ...material, key: material.holdId, quantity: input.quantity, positionId: input.positionId,
      confirmedLocationCode: input.confirmedLocationCode }
  })
})
const opening = computed(() => (evidence.value?.openingMaterials ?? []).map((material, index) => ({
  ...material, input: evidence.value!.command.openingInputs![index]
})))

let generation = 0
onBeforeUnmount(() => ++generation)
async function refresh() {
  const { id, useCommandId, revision, lines } = props.project
  if (!props.ready || !useCommandId || loading.value) return
  const request = ++generation
  loading.value = true
  error.value = ''
  try {
    const result = await readProjectUse(props.workspaceId, id, useCommandId, true)
    if (request !== generation) return
    const { output } = result.command
    const catalog = result.outputCatalog
    if (finished.value !== !!output || !!output !== !!catalog || (output && catalog &&
        (output.catalogId !== catalog.id || output.catalogRevision !== catalog.revision || !catalog.integrationEligible ||
          !!output.setContents !== (catalog.itemType === 'set')))) throw new ContractFailure()
    const expected = new Map(lines.map(line => [line.catalog.id, { revision: line.catalog.revision, remaining: line.quantity }]))
    const inputs = [...result.command.inputs, ...(result.command.openingInputs ?? [])]
    const quantities = new Map(inputs.map(input => [input.holdId, input.quantity]))
    for (const item of [...result.materials, ...(result.openingMaterials ?? [])]) {
      const line = expected.get(item.catalog.id)
      if (!line || line.revision !== item.catalog.revision) throw new ContractFailure()
      line.remaining -= quantities.get(item.holdId)!
    }
    if (result.receipt.revision > revision || [...expected.values()].some(line => line.remaining !== 0)) throw new ContractFailure()
    evidence.value = result
    checkedAt.value = new Date().toISOString()
  } catch (reason) {
    if (request === generation) { error.value = explain(reason); emit('failure', reason) }
  } finally { if (request === generation) loading.value = false }
}
watch(() => props.ready, ready => { if (ready && !evidence.value) void refresh() }, { immediate: true })
</script>

<template>
  <section class="recorded" :aria-label="title">
    <header>
      <h3 :id="'project-use-' + project.id" tabindex="-1">{{ title }}</h3>
      <button type="button" :aria-disabled="!ready || loading" @click="refresh">Refresh recorded costs</button>
    </header>
    <p v-if="loading" role="status">Checking posted materials and costs…</p>
    <p v-else-if="error" role="alert" class="warning">{{ error }}</p>
    <p v-if="!ready && !loading" role="status">Connect to check recorded materials and current supplier adjustments.</p>
    <template v-if="evidence">
      <section v-if="finished && evidence.command.output && evidence.outputCatalog" class="finished" aria-label="Finished item">
        <h4>{{ evidence.outputCatalog.itemNumber }} · {{ evidence.outputCatalog.name }}</h4>
        <p>{{ partDescription(evidence.outputCatalog) }} · Catalog revision {{ evidence.outputCatalog.revision }}</p>
        <p v-if="evidence.command.output.setContents">{{ contentLabel(evidence.command.output.setContents) }}</p>
        <p>One unlisted unit was recorded in {{ evidence.command.output.confirmedLocationCode }}.</p>
        <a :href="'#inventory/finished/' + evidence.receipt.commandId">Inspect finished item</a>
        <p v-if="opening.length">Opening materials have no source purchase. The finished item carries their declared basis and its sale amount stays unallocated.</p>
      </section>
      <p>{{ total }} {{ total === 1 ? 'piece' : 'pieces' }} used · Posted {{ time(evidence.recordedAt) }} · Revision {{ evidence.receipt.revision }}</p>
      <small v-if="materials.length">Supplier costs checked {{ time(checkedAt) }}. Later charges and credits appear here after refresh.</small>
      <ProjectUseCosts v-if="materials.length" :rows="materials" :receipt-only="!!opening.length" recorded />
      <section v-if="opening.length" aria-label="Recorded opening materials">
        <h4>Opening materials</h4>
        <ul><li v-for="row in opening" :key="row.holdId">
          <strong>{{ row.catalog.itemNumber }} · {{ row.catalog.name }}</strong>
          <small>{{ partDescription(row.catalog) }} · Catalog revision {{ row.catalog.revision }}</small>
          <p>{{ row.input.quantity }} used from {{ row.input.confirmedLocationCode }} · Opening listing {{ row.inventoryId }}</p>
          <p>Owner-declared opening basis · {{ money(row.itemCostMinor, row.currency) }}</p>
          <a :href="'#inventory/opening-count/' + row.input.positionId">Inspect original opening position</a>
          <small>Reservation {{ row.holdId }} · Revision {{ row.input.expectedRevision }}</small>
        </li></ul>
      </section>
      <ProjectUseSources v-if="evidence.sources?.length" :sources="evidence.sources" />
      <details><summary>Use receipt references</summary>
        <small>Command ID {{ evidence.receipt.commandId }}</small>
        <small>Correlation ID {{ evidence.receipt.correlationId }}</small>
      </details>
    </template>
  </section>
</template>

<style scoped>
.recorded { display: grid; gap: .7rem; padding: 1rem; min-width: 0; overflow-wrap: anywhere }
header { display: flex; justify-content: space-between; gap: .65rem; flex-wrap: wrap; align-items: center }
h3, h4, p { margin: 0 }
.finished { display: grid; gap: .4rem; min-width: 0; padding: .65rem; background: var(--surface-muted, #f1f5f4); border-radius: .45rem }
small { display: block; color: var(--muted) }
.warning { color: #854213 }
button[aria-disabled=true] { opacity: .65 }
</style>
