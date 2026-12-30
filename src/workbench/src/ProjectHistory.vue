<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { ContractFailure, explain, read } from './api'
import { statusLabels, useLabels, type Project } from './buildProjects'
import type { components } from './schema'
import * as valid from './validators.cjs'
import { time } from './presentation'

const props = defineProps<{ workspaceId: string; project: Project }>()
const emit = defineEmits<{ failure: [unknown] }>()
const entries = shallowRef<components['schemas']['ProjectHistoryPage']['entries']>([])
const more = ref(true), reading = ref(false), error = ref('')
let active = true
async function load() {
  if (!more.value || reading.value) return
  reading.value = true
  error.value = ''
  try {
    const { id, revision, commandId } = props.project
    const before = entries.value.at(-1)?.revision
    const query = new URLSearchParams({ through: String(revision) })
    if (before) query.set('before', String(before))
    const page = await read('build-projects/' + encodeURIComponent(id) + '/history?' + query,
      valid.ProjectHistoryPage, { headers: { 'X-Workspace-Id': props.workspaceId } })
    if (!active) return
    if (page.projectId !== id || page.throughRevision !== revision ||
        (!before && page.entries[0].commandId !== commandId) ||
        page.entries.some((row, i) => row.revision !== (before ?? revision + 1) - i - 1) ||
        page.more !== (page.entries.at(-1)!.revision > 1)) throw new ContractFailure()
    entries.value = entries.value.concat(page.entries)
    more.value = page.more
  } catch (reason) {
    if (!active) return
    error.value = explain(reason)
    emit('failure', reason)
  } finally { reading.value = false }
}
onMounted(load)
onBeforeUnmount(() => { active = false })
</script>

<template>
  <section class="history" aria-label="Build history">
    <h3>Build history</h3>
    <ol>
      <li v-for="row in entries" :key="row.commandId">
        <strong>Revision {{ row.revision }} · {{ row.name }}</strong>
        <span v-if="row.archived"> · Archived</span>
        <p v-if="row.workflow">{{ statusLabels[row.workflow.status] }} · {{ useLabels[row.workflow.permanentUse] }}</p>
        <p v-else>Status and use were not recorded on this revision.</p>
        <small>{{ time(row.recordedAt) }} · Command ID {{ row.commandId }}</small>
      </li>
    </ol>
    <p v-if="error" role="alert">{{ error }}</p>
    <button v-if="more" type="button" :disabled="reading" @click="load">{{ reading ? 'Reading history…' : error ? 'Retry history' : 'Earlier revisions' }}</button>
  </section>
</template>

<style scoped>
.history { padding: 1rem; border-top: 1px solid var(--line); overflow-wrap: anywhere }
h3, ol, p { margin: 0 }
ol { list-style: none; padding: 0 }
li { margin-block: .8rem }
small { color: var(--muted) }
</style>
