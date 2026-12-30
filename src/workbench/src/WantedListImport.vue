<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import type { Catalog } from './api'
import { partDescription } from './buildProjects'
import { matches, maxFileBytes, parseWantedList, type WantedItem } from './wantedList'

const props = defineProps<{ catalog: Catalog[]; locked: boolean }>()
const emit = defineEmits<{ apply: [lines: { catalog: Catalog; quantity: number }[]]; pending: [value: boolean] }>()
const picker = ref<HTMLInputElement>()
const reading = ref(false), error = ref('')
const items = shallowRef<WantedItem[]>([])
const choices = ref<string[]>([])
const candidates = computed(() => {
  const byNumber = new Map<string, Catalog[]>()
  for (const item of props.catalog) {
    const list = byNumber.get(item.itemNumber) ?? []
    list.push(item)
    byNumber.set(item.itemNumber, list)
  }
  return items.value.map(row => (byNumber.get(row.number) ?? []).filter(item => matches(item, row)))
})
const signature = computed(() => JSON.stringify(candidates.value.map(group => group.map(item => [item.id, item.revision]))))
watch(signature, () => {
  choices.value = items.value.map(() => '')
}, { flush: 'sync' })
const selected = computed(() => candidates.value.map((group, index) => group.find(item => item.id === choices.value[index])))
const reviewed = computed(() => items.value.flatMap((row, index) => {
  const catalog = selected.value[index]
  return catalog ? [{ catalog, quantity: row.quantity }] : []
}))
function clear() {
  if (picker.value) picker.value.value = ''
  items.value = []
  error.value = ''
  emit('pending', false)
}
async function load(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file || reading.value || props.locked) return
  items.value = []
  error.value = ''
  reading.value = true
  emit('pending', true)
  try {
    if (file.size > maxFileBytes) throw new Error('Choose an XML file no larger than 512 KiB.')
    let text: string
    try { text = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer()) }
    catch { throw new Error('Choose a readable UTF-8 XML file.') }
    items.value = parseWantedList(text)
  } catch (reason) {
    input.value = ''
    error.value = reason instanceof Error ? reason.message : 'Cannot read the wanted list.'
    emit('pending', false)
  } finally { reading.value = false }
}
function apply() {
  if (props.locked || reading.value || !items.value.length || items.value.length !== reviewed.value.length) return
  emit('apply', reviewed.value)
  clear()
}
</script>

<template>
  <section aria-label="Wanted list import">
    <label>Import wanted list<input ref="picker" type="file" accept=".xml,application/xml,text/xml" :disabled="locked || reading" @change="load" /></label>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="reading" role="status">Reading wanted list…</p>
    <template v-if="items.length">
      <p>Check every match, including source, color and variant. This creates a separate plan using the quantities in the file. Saving it adds demand alongside existing projects.</p>
      <div v-for="(row, index) in items" :key="index">
        <strong>{{ row.number }} · Color {{ row.color }} · {{ row.condition }} · {{ row.quantity }} needed</strong>
        <label v-if="candidates[index].length">Match row {{ index + 1 }}
          <select v-model="choices[index]" :aria-label="'Match row ' + (index + 1)" :disabled="locked">
            <option value="">Select a catalog item</option>
            <option v-for="item in candidates[index]" :key="item.id" :value="item.id">{{ item.name }} · {{ partDescription(item) }}</option>
          </select>
        </label>
        <p v-else>No matching catalog entry. Check the part, color, condition and source in Catalog.</p>
        <small v-if="selected[index]">{{ selected[index].name }} · {{ partDescription(selected[index]) }}</small>
      </div>
      <div class="actions">
        <button type="button" :disabled="locked" @click="clear">Cancel import</button>
        <button type="button" :disabled="locked || reviewed.length !== items.length" @click="apply">Add to draft</button>
      </div>
    </template>
  </section>
</template>

<style scoped>
section,section > div:not(.actions),label { display: grid; gap: .5rem; min-width: 0 }
section { border-block: 1px solid var(--line); padding-block: .85rem; overflow-wrap: anywhere }
p { margin: 0; font-size: .92rem }
input,select { max-width: 100%; width: 100%; min-width: 0 }
small { color: var(--muted) }
[role=alert] { color: #854213 }
</style>
