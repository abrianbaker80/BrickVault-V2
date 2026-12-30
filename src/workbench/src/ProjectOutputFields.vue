<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import type { Catalog, Location, ProjectUseCommand } from './api'
import { partDescription } from './buildProjects'
import { recordedContents, type Presence } from './setContents'
import { useBinRegistry } from './useBinRegistry'
import SetContentsFields from './SetContentsFields.vue'

type Output = NonNullable<ProjectUseCommand['output']>
const props = defineProps<{ catalog: Catalog[]; disabled: boolean }>()
const emit = defineEmits<{ output: [Output | undefined]; change: [] }>()
const query = ref(''), limit = ref(12)
const selectedHeading = ref<HTMLElement>()
const item = shallowRef<Catalog>(), bin = shallowRef<Location>()
const box = ref<Presence>(''), instructions = ref<Presence>('')
const code = ref('')
const registry = useBinRegistry(() => [code.value])
const matches = computed(() => {
  const search = query.value.trim().toLowerCase()
  if (!search) return []
  const terms = search.split(/\s+/)
  return props.catalog.filter(row => {
    if (!row.integrationEligible) return false
    const text = [row.itemNumber, row.name, partDescription(row)].join(' ').toLowerCase()
    return terms.every(term => text.includes(term))
  })
})
const current = computed(() => props.catalog.find(row => row.id === item.value?.id))
const itemChanged = computed(() => !!item.value && (!current.value?.integrationEligible || current.value.revision !== item.value.revision))
const activeBin = computed(() => registry.destinations.value.find(row => row.id === bin.value?.id))
const binChanged = computed(() => !!bin.value && registry.confirmed.value &&
  (activeBin.value?.revision !== bin.value.revision || activeBin.value?.code !== bin.value.code))
const labelMatches = computed(() => !registry.pending(code.value) && registry.matches(bin.value, code.value))
const output = computed<Output | undefined>(() => {
  const selected = item.value, destination = bin.value
  if (!selected || itemChanged.value || !destination || binChanged.value ||
      !registry.isActive(destination.id) || !labelMatches.value) return
  const setContents = selected.itemType === 'set' ? recordedContents(box.value, instructions.value) : undefined
  if (selected.itemType === 'set' && !setContents) return
  return { catalogId: selected.id, catalogRevision: selected.revision, locationId: destination.id,
    confirmedLocationCode: code.value, ...(setContents ? { setContents } : {}) }
})
watch(output, value => emit('output', value), { immediate: true, flush: 'sync' })
watch([item, bin, code, box, instructions], () => emit('change'), { flush: 'sync' })

function select(row: Catalog) {
  item.value = row
  query.value = ''
  box.value = instructions.value = ''
  code.value = ''
  void nextTick(() => selectedHeading.value?.focus())
}

function selectBin(event: Event) {
  const id = (event.target as HTMLSelectElement).value
  bin.value = registry.destinations.value.find(row => row.id === id)
  code.value = ''
}
</script>

<template>
  <fieldset class="output" :disabled="disabled">
    <legend>Finished item details</legend>
    <label>Find finished item
      <input v-model="query" type="search" autocomplete="off" @input="limit = 12"
        @keydown.enter.prevent="matches.length === 1 && select(matches[0])" />
    </label>
    <p v-if="query.trim() && !matches.length" role="status">No eligible catalog entries match.</p>
    <div v-if="matches.length" class="matches">
      <button v-for="row in matches.slice(0, limit)" :key="row.id" type="button"
        :aria-label="'Select finished item ' + row.itemNumber + ' · ' + row.name"
        :aria-describedby="'output-catalog-' + row.id" @click="select(row)">
        <strong>{{ row.itemNumber }} · {{ row.name }}</strong>
        <small :id="'output-catalog-' + row.id">{{ partDescription(row) }} · Revision {{ row.revision }}</small>
      </button>
      <button v-if="limit < matches.length" type="button" @click="limit += 12">Show more finished items</button>
    </div>
    <section v-if="item" class="selected" aria-label="Selected finished item">
      <h3 ref="selectedHeading" tabindex="-1">Selected finished item</h3>
      <strong>{{ item.itemNumber }} · {{ item.name }}</strong>
      <span>{{ partDescription(item) }} · Catalog revision {{ item.revision }}</span>
      <p v-if="itemChanged" class="warning" role="alert">The selected catalog entry changed. Find and select the current entry after inspecting the finished item again.</p>
    </section>
    <template v-if="item && !itemChanged">
      <SetContentsFields v-if="item.itemType === 'set'" v-model:box="box" v-model:instructions="instructions" />
      <label>Finished item bin
        <select :value="binChanged ? '' : bin?.id ?? ''" required @change="selectBin">
          <option value="">Choose an active bin</option>
          <option v-for="location in registry.destinations.value" :key="location.id" :value="location.id">
            {{ location.code }} · {{ location.name }}
          </option>
        </select>
      </label>
      <p v-if="binChanged" class="warning" role="alert">The selected bin changed. Choose the bin again and recheck its physical label.</p>
      <label>Confirm finished item bin label
        <input v-model="code" required maxlength="48" autocomplete="off" spellcheck="false" :disabled="!bin || binChanged" />
      </label>
      <p v-if="bin && !binChanged && code && !registry.pending(code) && !labelMatches" class="warning" role="status">Check the label on the finished item bin.</p>
    </template>
  </fieldset>
</template>

<style scoped>
.output, .matches, .selected, .matches button { display: grid; gap: .55rem; min-width: 0 }
.matches button { text-align: left; overflow-wrap: anywhere }
.matches { max-height: 13rem; overflow-y: auto; padding: .15rem }
.selected { border-left: 3px solid var(--line); padding-left: .65rem }
h3, p { margin: 0 }
h3 { font-size: 1rem }
label :is(input,select) { display: block; max-width: 100% }
small { color: var(--muted) }
.warning { color: #854213 }
</style>
