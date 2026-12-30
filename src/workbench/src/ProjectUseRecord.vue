<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ContractFailure, explain, readProjectUse, type ProjectUseEvidence } from './api'
import type { Project } from './buildProjects'
import { time } from './presentation'
import ProjectUseCosts from './ProjectUseCosts.vue'
import ProjectUseSources from './ProjectUseSources.vue'

const props = defineProps<{ project: Project; workspaceId: string; ready: boolean }>()
const emit = defineEmits<{ failure: [unknown] }>()
const evidence = shallowRef<ProjectUseEvidence>()
const loading = ref(false), error = ref(''), checkedAt = ref('')
const total = computed(() => evidence.value?.command.inputs.reduce((sum, input) => sum + input.quantity, 0) ?? 0)
const materials = computed(() => {
  if (!evidence.value) return []
  const inputs = new Map(evidence.value.command.inputs.map(input => [input.holdId, input]))
  return evidence.value.materials.map(material => {
    const input = inputs.get(material.holdId)!
    return { ...material, key: material.holdId, quantity: input.quantity, positionId: input.positionId,
      confirmedLocationCode: input.confirmedLocationCode }
  })
})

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
    const expected = new Map(lines.map(line => [line.catalog.id, { revision: line.catalog.revision, remaining: line.quantity }]))
    const quantities = new Map(result.command.inputs.map(input => [input.holdId, input.quantity]))
    for (const item of result.materials) {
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
  <section class="recorded" aria-label="Recorded personal use">
    <header>
      <h3>Recorded personal use</h3>
      <button type="button" :aria-disabled="!ready || loading" @click="refresh">Refresh recorded costs</button>
    </header>
    <p v-if="loading" role="status">Checking posted materials and supplier costs…</p>
    <p v-else-if="error" role="alert" class="warning">{{ error }}</p>
    <p v-if="!ready && !loading" role="status">Connect to check recorded materials and current supplier adjustments.</p>
    <template v-if="evidence">
      <p>{{ total }} {{ total === 1 ? 'piece' : 'pieces' }} used · Posted {{ time(evidence.recordedAt) }} · Revision {{ evidence.receipt.revision }}</p>
      <small>Supplier costs checked {{ time(checkedAt) }}. Later charges and credits appear here after refresh.</small>
      <ProjectUseCosts :rows="materials" recorded />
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
h3, p { margin: 0 }
small { display: block; color: var(--muted) }
.warning { color: #854213 }
button[aria-disabled=true] { opacity: .65 }
</style>
