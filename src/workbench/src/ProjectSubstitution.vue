<script setup lang="ts">
import { computed, ref } from 'vue'
import type { Catalog, ProjectCommand } from './api'
import { heldFor, openingReservedFor, protectedFor, partDescription, type Project, type Requirement } from './buildProjects'
import { alternateColor } from './projectColors'

const props = defineProps<{
  project: Project; original: Requirement; revision: number; catalog: Catalog[]
  enabled: boolean; locked: boolean
}>()
const emit = defineEmits<{ cancel: []; save: [body: ProjectCommand['body']] }>()
const selected = ref(''), reason = ref('')
const pickedRevision = ref<number>()
const quantity = ref<number | ''>('')
const source = computed(() => props.original.catalog)
const current = computed(() => props.project.lines.find(line => line.catalog.id === source.value.id))
const receiptHolds = computed(() => current.value ? heldFor(current.value) : 0)
const openingHolds = computed(() => current.value ? openingReservedFor(current.value) : 0)
const linked = computed(() => current.value?.linkedOpeningQuantity ?? 0)
const reserved = computed(() => current.value ? protectedFor(current.value) : 0)
const options = computed(() => props.catalog.filter(item => alternateColor(source.value, item))
  .sort((a, b) => a.colorId! - b.colorId!))
const target = computed(() => options.value.find(item => item.id === selected.value))
const existing = computed(() => props.project.lines.find(line => line.catalog.id === selected.value))
const before = computed(() => existing.value?.quantity ?? 0)
const maximum = computed(() => Math.min(props.original.quantity - reserved.value, 1000000 - before.value))
const stale = computed(() => props.project.revision !== props.revision || props.project.archived ||
  !current.value || props.project.lines.some(line => line.currentRevision !== line.catalog.revision) ||
  !props.catalog.some(item => item.id === source.value.id && item.revision === source.value.revision && item.integrationEligible))
const issue = computed(() => {
  if (stale.value) return 'The project or catalog changed. Cancel and review the latest requirements.'
  if (!options.value.length) return 'No other eligible color matches this exact part. Check the catalog and source.'
  if (!target.value) return selected.value ? 'The selected catalog entry changed. Choose a replacement again.' : ''
  if (pickedRevision.value !== target.value.revision) return 'The selected color changed. Cancel to review the latest catalog entry.'
  if (existing.value && existing.value.catalog.revision !== target.value.revision)
    return 'Review the replacement catalog revision before changing colors.'
  if (maximum.value < 1) return 'No units can change color within the current holds and quantity limits.'
  if (quantity.value === '') return ''
  if (!Number.isSafeInteger(quantity.value) || quantity.value < 1 || quantity.value > maximum.value)
    return 'Enter a whole quantity between 1 and ' + maximum.value + '.'
  if (!existing.value && props.project.lines.length === 500 && quantity.value < props.original.quantity)
    return 'A split would exceed 500 requirements. Choose a color already on the project or replace the entire line.'
  return ''
})
const ready = computed(() => props.enabled && target.value && quantity.value !== '' && !issue.value && !!reason.value.trim())
function save() {
  if (!ready.value || !target.value || !quantity.value) return
  const { id, name, notes, priority } = props.project
  const from = source.value, to = target.value, amount = quantity.value
  const lines = props.project.lines.map(({ catalog, quantity }) => ({
    catalogId: catalog.id, catalogRevision: catalog.revision,
    quantity: quantity + (catalog.id === from.id ? -amount : catalog.id === to.id ? amount : 0)
  })).filter(line => line.quantity > 0)
  if (!existing.value) lines.push({ catalogId: to.id, catalogRevision: to.revision, quantity: amount })
  emit('save', { commandId: crypto.randomUUID(), expectedRevision: props.revision, id, name, notes, priority, archived: false, lines,
    substitution: { fromCatalogId: from.id, fromRevision: from.revision, toCatalogId: to.id, toRevision: to.revision,
      quantity: amount, reason: reason.value.trim() } })
}
</script>

<template>
  <section class="panel" aria-label="Color substitution">
    <header class="panel-head"><h2 tabindex="-1">Substitute color</h2>
      <button type="button" :disabled="locked" @click="emit('cancel')">Cancel</button>
    </header>
    <form @submit.prevent="save">
      <strong>{{ project.name }} · {{ source.itemNumber }} · {{ source.name }}</strong>
      <small>{{ partDescription(source) }}</small>
      <p>{{ original.quantity }} required · {{ receiptHolds }} held in this color<span v-if="openingHolds"> · {{ openingHolds }} reserved from opening stock</span><span v-if="linked"> · {{ linked }} linked opening pieces</span> · {{ original.quantity - reserved }} can change</p>
      <label>Replacement color
        <select v-model="selected" @change="pickedRevision = target?.revision" required :disabled="!enabled || stale || !options.length">
          <option disabled value="">Choose a matching part</option>
          <option v-for="item in options" :key="item.id" :value="item.id">Color ID {{ item.colorId }} · {{ item.name }}</option>
        </select>
      </label>
      <small v-if="target">{{ partDescription(target) }}</small>
      <label>Quantity to substitute
        <input v-model="quantity" type="number" min="1" :max="maximum" required step="1" :disabled="!enabled || stale || !target || !maximum" />
      </label>
      <label>Reason for substitution
        <input v-model="reason" type="text" required maxlength="200" :disabled="!enabled || stale" />
      </label>
      <div aria-live="polite">
        <p v-if="issue" class="warning">{{ issue }}</p>
        <template v-else-if="target && quantity">
          <strong>Revised requirements</strong>
          <p>Color ID {{ source.colorId }} · {{ original.quantity }} → {{ original.quantity - quantity }}</p>
          <p>Color ID {{ target.colorId }} · {{ before }} → {{ before + quantity }}</p>
        </template>
      </div>
      <p>Only this project's requirements change. Stock, cost and existing holds stay where they are.</p>
      <button class="primary" :disabled="!ready">Confirm substitution</button>
    </form>
  </section>
</template>

<style scoped>
form, label { display: grid; gap: .45rem; min-width: 0; overflow-wrap: anywhere }
form { padding: 0 1rem 1rem; gap: 1rem }
input, select { width: 100%; max-width: 32rem; min-width: 0 }
form button { justify-self: start }
small { color: var(--muted); font-size: .875rem }
p { margin: 0 }
</style>
