<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { explain } from './api'
import { colorChanges, type ColorChange } from './projectColors'
import { partDescription } from './buildProjects'

const props = defineProps<{ workspaceId: string; id: string; revision: number }>()
const emit = defineEmits<{ failure: [unknown] }>()
const changes = shallowRef<ColorChange[]>([])
const more = ref(true), reading = ref(false), error = ref('')
let active = true

async function load() {
  if (reading.value || !more.value) return
  reading.value = true
  error.value = ''
  try {
    const result = await colorChanges(props.workspaceId, props.id, props.revision, changes.value.at(-1)?.revision)
    if (!active) return
    changes.value = changes.value.concat(result.changes)
    more.value = result.more
  } catch (reason) {
    if (active) {
      error.value = explain(reason)
      emit('failure', reason)
    }
  } finally { reading.value = false }
}
onMounted(load)
onBeforeUnmount(() => { active = false })
</script>

<template>
  <section v-if="changes.length || error" aria-label="Color changes" class="changes">
    <h3>Color changes</h3>
    <ol>
      <li v-for="{ commandId, revision: saved, change } in changes" :key="commandId">
        <b>Revision {{ saved }} · {{ change.original.itemNumber }} × {{ change.quantity }}</b>
        <p>Color ID {{ change.original.colorId }} → Color ID {{ change.replacement.colorId }}</p>
        <p>{{ change.reason }}</p>
        <details><summary>Recorded identities</summary>
          <p v-for="part in [change.original, change.replacement]" :key="part.id">
            {{ part.name }} · {{ partDescription(part) }} · {{ part.id }} · Revision {{ part.revision }}
          </p>
          <p>Command ID {{ commandId }}</p>
        </details>
      </li>
    </ol>
    <p v-if="error" role="alert">{{ error }}</p>
    <button v-if="more" :disabled="reading" @click="load">{{ error ? 'Retry color history' : 'Older color changes' }}</button>
  </section>
</template>

<style scoped>
.changes { padding: 1rem; border-top: 1px solid var(--line); overflow-wrap: anywhere }
h3, ol, p { margin: 0 }
ol { padding-left: 1.25rem }
li { margin-block: .75rem }
summary { color: #225737; cursor: pointer; padding-block: .4rem }
</style>
