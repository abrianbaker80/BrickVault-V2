<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import type { Catalog, ProjectCommand } from './api'
import { sameIdentity } from './catalogEntry'
import WantedListImport from './WantedListImport.vue'
import { protectedFor, openingReservedFor, partDescription, statusLabels, useLabels, type Project, type Workflow } from './buildProjects'

const props = defineProps<{
  original?: Project; catalog: Catalog[]; stale: boolean; enabled: boolean; locked: boolean
}>()
const emit = defineEmits<{ cancel: []; save: [body: ProjectCommand['body']] }>()
type Line = { catalog: Catalog; quantity: number | '' }
const id = props.original?.id ?? crypto.randomUUID()
const status = ref<Workflow['status']>(props.original?.workflow?.status ?? 'planned')
const use = ref<'personal' | 'resale' | ''>(props.original?.workflow?.permanentUse === 'undecided' ? '' : props.original?.workflow?.permanentUse ?? '')
const name = ref(props.original?.name ?? ''), priority = ref<number | ''>(props.original?.priority ?? 5)
const notes = ref(props.original?.notes ?? ''), archived = ref(props.original?.archived ?? false)
const lines = ref<Line[]>(props.original?.lines.map(line => ({ catalog: line.catalog, quantity: line.quantity })) ?? [])
const catalog = computed(() => new Map(props.catalog.map(item => [item.id, item])))
const query = ref(''), search = ref<HTMLInputElement>(), limit = ref(12)
const requirements = ref<HTMLElement>()
const importing = ref(false)
const selected = computed(() => new Set(lines.value.map(line => line.catalog.id)))
const matches = computed(() => {
  const terms = query.value.trim().toLowerCase().split(/\s+/)
  if (!terms[0]) return []
  return props.catalog.filter(item => {
    if (!item.integrationEligible) return false
    const words = [item.itemNumber, item.name, partDescription(item)].join(' ').toLowerCase()
    return terms.every(term => words.includes(term))
  })
})
function add(item: Catalog) {
  if (props.locked || importing.value || selected.value.has(item.id) || lines.value.length === 500) return
  lines.value.push({ catalog: item, quantity: 1 })
  query.value = ''
  void nextTick(() => {
    const field = requirements.value?.querySelectorAll<HTMLInputElement>('input[type=number]')[lines.value.length - 1]
    field?.focus()
    field?.select()
  })
}
function remove(index: number) {
  lines.value.splice(index, 1)
  void nextTick(() => search.value?.focus())
}
function newer(item: Catalog) {
  const current = catalog.value.get(item.id)
  return current && current.revision !== item.revision ? current : undefined
}
function canUpdate(item: Catalog) {
  const current = newer(item)
  return current?.integrationEligible && sameIdentity(item, current)
}
function update(line: Line) {
  const current = newer(line.catalog)
  if (current && canUpdate(line.catalog)) line.catalog = current
}
const whole = (n: number | '', max: number) => typeof n === 'number' && Number.isSafeInteger(n) && n >= 1 && n <= max
const retainingOriginal = computed(() => {
  const old = props.original
  const pauseOnly = status.value === 'paused' && (old?.workflow?.status === 'planned' || old?.workflow?.status === 'in-progress') &&
    (use.value || 'undecided') === old.workflow.permanentUse
  return old && !old.archived && (archived.value || pauseOnly) && old.name === name.value.trim() &&
    old.notes === notes.value.trim() && old.priority === priority.value && old.lines.length === lines.value.length &&
    old.lines.every((line, i) => line.catalog.id === lines.value[i].catalog.id &&
      line.catalog.revision === lines.value[i].catalog.revision && line.quantity === lines.value[i].quantity)
})
const issue = computed(() => {
  if (props.stale) return 'Another save changed this project or its holds. Cancel to review the latest plan before editing again.'
  if (importing.value) return 'Finish or cancel the wanted list import.'
  for (const original of props.original?.lines ?? []) {
    const reserved = protectedFor(original)
    if (!reserved) continue
    if (status.value === 'completed') return original.linkedOpeningQuantity
      ? 'Unlink the opening holds for ' + original.catalog.itemNumber + ' before completing this build.'
      : 'Resolve the outstanding holds before completing this build.'
    const line = lines.value.find(entry => entry.catalog.id === original.catalog.id)
    if (archived.value || !line || line.catalog.revision !== original.catalog.revision || Number(line.quantity) < reserved) {
      if (original.linkedOpeningQuantity) return 'Review the ' + original.linkedOpeningQuantity + ' linked opening pieces for ' +
        original.catalog.itemNumber + ' before making this change. Unlinking leaves the historical holds protected.'
      if (openingReservedFor(original)) return 'Review or release the opening reservations for ' + original.catalog.itemNumber + ' before making this change.'
      return 'Release or review the ' + reserved + ' held for ' + original.catalog.itemNumber + ' before making this change.'
    }
  }
  if (retainingOriginal.value) return ''
  if (!name.value.trim()) return 'Enter a project name.'
  if (!whole(priority.value, 10)) return 'Choose a priority from 1 to 10.'
  if (!lines.value.length) return 'Add at least one catalog item.'
  for (const { catalog: item, quantity } of lines.value) {
    if (!whole(quantity, 1000000)) return 'Use whole quantities between 1 and 1,000,000.'
    if (catalog.value.get(item.id)?.revision !== item.revision || !catalog.value.get(item.id)?.integrationEligible)
      return 'Review each changed catalog entry before saving.'
  }
  return ''
})
function submit() {
  if (!props.enabled || props.locked || issue.value) return
  emit('save', { commandId: crypto.randomUUID(), id, expectedRevision: props.original?.revision ?? 0,
    name: name.value.trim(), priority: Number(priority.value), notes: notes.value.trim(), archived: archived.value,
    workflow: { status: status.value, permanentUse: use.value || 'undecided' },
    lines: lines.value.map(line => ({ catalogId: line.catalog.id, catalogRevision: line.catalog.revision, quantity: Number(line.quantity) })) })
}
</script>

<template>
  <section class="panel editor" aria-label="Project editor">
    <header class="panel-head">
      <h2>{{ original ? 'Edit project' : 'New project' }}</h2>
      <span v-if="original" class="count">Editing revision {{ original.revision }}</span>
    </header>
    <form class="form-body" @submit.prevent="submit">
      <fieldset class="fields" :disabled="locked">
        <legend>Plan</legend>
        <label>Project name<input v-model="name" required maxlength="120" /></label>
        <label>Priority<input v-model.number="priority" type="number" min="1" :max="retainingOriginal && original ? Math.max(10, original.priority) : 10" required aria-describedby="priority-help" /></label>
        <small id="priority-help" class="span">Use 1 to 10. Priority 10 comes first. Ordering the queue does not reserve stock.</small>
        <label>Build status<select v-model="status">
          <option v-for="(text, value) in statusLabels" :key="value" :value="value">{{ text }}</option>
        </select></label>
        <label>Permanent use<select v-model="use">
          <option value="">Decide later</option>
          <option value="personal">{{ useLabels.personal }}</option>
          <option value="resale">{{ useLabels.resale }}</option>
        </select></label>
        <small v-if="status === 'paused'" class="span">Existing holds stay reserved. Leave its missing pieces off combined wanted lists until you resume.</small>
        <small v-if="status === 'completed'" class="span">Completion removes this plan from sourcing. It does not consume any pieces.</small>
        <small class="span" v-if="use">{{ use === 'personal' ? 'Keep the cost of used pieces on this project.' : 'Assign the cost to one finished inventory item for resale.' }}
          Saving a plan records your choice. Stock, costs and listings stay unchanged.</small>
        <label class="span">Notes<input v-model="notes" maxlength="500" /></label>
        <label v-if="original" class="archive span"><input v-model="archived" type="checkbox" />Archive this plan</label>
      </fieldset>
      <WantedListImport v-if="!original && !lines.length" :catalog="props.catalog" :locked="locked"
        @pending="importing = $event" @apply="lines = $event" />
      <div ref="requirements">
        <h3>Requirements · {{ lines.length }} / 500</h3>
        <div v-for="(line, index) in lines" :key="line.catalog.id" class="requirement">
          <div><strong>{{ line.catalog.itemNumber }} · {{ line.catalog.name }}</strong><small>{{ partDescription(line.catalog) }}</small></div>
          <label>Required quantity<input v-model.number="line.quantity" required type="number" min="1" max="1000000"
            :disabled="locked" @keydown.enter.prevent="search?.focus()" /></label>
          <button type="button" :disabled="locked" :aria-label="'Remove ' + line.catalog.name" @click="remove(index)">Remove</button>
          <div v-if="!catalog.has(line.catalog.id)" class="changed">Current catalog entry unavailable. Replace the requirement or pause or archive the unchanged plan.</div>
          <div v-else-if="newer(line.catalog)" class="changed">
            <strong>Review catalog change</strong>
            <small>Saved revision {{ line.catalog.revision }} · Current revision {{ newer(line.catalog)?.revision }}</small>
            <template v-if="canUpdate(line.catalog)">
              <p>Current name · {{ newer(line.catalog)?.name }}</p>
              <button type="button" :disabled="locked" @click="update(line)">Use current revision</button>
            </template>
            <p v-else>Identity or eligibility changed. Remove this requirement and check the catalog.</p>
          </div>
        </div>
      </div>
      <div v-if="!importing">
        <label>Find catalog item<input ref="search" v-model="query" type="search" :disabled="locked"
          placeholder="Number, name or color ID" @input="limit = 12"
          @keydown.enter.prevent="matches.length === 1 && add(matches[0])" /></label>
        <p v-if="query.trim() && !matches.length" role="status">No eligible catalog items match.</p>
        <div v-if="matches.length" class="results">
          <button v-for="item in matches.slice(0, limit)" :key="item.id" type="button"
            :disabled="locked || selected.has(item.id) || lines.length >= 500" @click="add(item)">
            <strong>{{ selected.has(item.id) ? 'Added' : 'Add' }} {{ item.itemNumber }} · {{ item.name }}</strong>
            <small>{{ partDescription(item) }}</small>
          </button>
          <button v-if="limit < matches.length" type="button" @click="limit += 12">Show more results</button>
        </div>
      </div>
      <p v-if="retainingOriginal && !issue" role="status">{{ archived ? 'Archiving' : 'Pausing' }} keeps the original requirements, including any changed catalog entries.</p>
      <p v-if="issue" role="status">{{ issue }}</p>
      <footer class="actions">
        <button type="button" :disabled="locked" @click="emit('cancel')">Cancel</button>
        <button type="submit" class="primary" :disabled="!enabled || locked || !!issue">Save project</button>
      </footer>
    </form>
  </section>
</template>

<style scoped>
.editor { overflow-wrap: anywhere }
.fields label,.requirement label,.editor input { min-width: 0; width: 100% }
.fields .archive { display: flex; align-items: center; gap: .5rem }
.archive input { width: auto; min-height: 0 }
h3 { font-size: 1rem; margin: 0 }
small { display: block; color: var(--muted) }
.requirement { display: grid; grid-template-columns: minmax(0,1fr) 9rem auto; align-items: center; gap: .7rem; padding: .7rem 0; border-bottom: 1px solid var(--line) }
.changed { grid-column: 1/-1; padding: .8rem; background: #fbf0d9; border-radius: .5rem }
.results { display: grid; gap: .4rem; margin-top: .6rem }
.results button { text-align: left; white-space: normal; overflow-wrap: anywhere }
@media(max-width: 1100px) {
  .requirement { grid-template-columns: minmax(0,1fr) auto }
  .requirement > div:first-child { grid-column: 1/-1 }
}
</style>
