<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, useId, watch } from 'vue'
import type { Catalog, CatalogControls, CatalogInput } from './api'
import { sourceLabel, type Color } from './catalogVisuals'
import CatalogMappingReview from './CatalogMappingReview.vue'
import { catalogFields, sameIdentity } from './catalogEntry'
import { label } from './presentation'

const props = defineProps<{
  item: Catalog; catalog: Catalog[]; palette?: Map<string, Color>; controls: CatalogControls
  intake?: boolean; disabled?: boolean
}>()
const emit = defineEmits<{ select: [item: Catalog] }>()
const titleId = useId()
const trigger = ref<HTMLButtonElement>(), dialog = ref<HTMLDialogElement>(), colorInput = ref<HTMLInputElement>()
const original = shallowRef<Catalog>()
const color = ref<number | ''>(''), condition = ref<Catalog['condition']>('unknown')
const license = ref<Catalog['license']>('unknown'), mapping = ref<Catalog['mapping']>('unmapped')
const busy = ref(false), message = ref(''), saved = ref(false)
const available = computed(() => props.controls.enabled && !props.disabled)
const current = computed(() => original.value?.id === props.item.id && original.value.revision === props.item.revision)
const colors = computed(() => Array.from(props.palette?.values() ?? [])
  .filter(c => c.catalogSource === original.value?.source && c.name)
  .sort((a, b) => a.name!.localeCompare(b.name!) || a.colorId - b.colorId))
const valid = computed(() => typeof color.value === 'number' && Number.isInteger(color.value) &&
  color.value >= 0 && color.value <= 2147483647 && (condition.value === 'new' || condition.value === 'used'))
// Match the complete catalog identity, including blocked entries and a nullable variant.
const matches = computed(() => {
  const base = original.value
  if (!base || !valid.value || color.value === '') return []
  const target = { ...catalogFields(base), colorId: color.value, condition: condition.value }
  return props.catalog.filter(row => sameIdentity(row, target))
})
const existing = computed(() => matches.value.length === 1 ? matches.value[0] : undefined)
const problem = computed(() => {
  if (!current.value) return 'The original part changed. Cancel and inspect it again.'
  if (!valid.value) return 'Enter a whole color ID from 0 to 2147483647 and choose a condition.'
  if (existing.value?.id === original.value?.id) return 'Choose a different color or condition.'
  if (matches.value.length > 1) return 'Multiple catalog entries match. Check the catalog before continuing.'
  if (existing.value && !existing.value.integrationEligible) return 'This variant is blocked. Check its source rights and catalog mapping.'
  return ''
})
const reviewed = computed(() => mapping.value === 'confirmed' && (license.value === 'permitted' || license.value === 'operator-owned'))
const canSelect = computed(() => available.value && !busy.value && !saved.value && !problem.value && (!!existing.value || reviewed.value))

function clearReview() {
  license.value = 'unknown'
  mapping.value = 'unmapped'
  message.value = ''
}
watch([color, condition], clearReview, { flush: 'sync' })
async function open() {
  if (!available.value || original.value || props.item.colorId === null) return
  original.value = props.item
  color.value = props.item.colorId
  condition.value = props.item.condition
  saved.value = false
  clearReview()
  await nextTick()
  dialog.value?.showModal()
  colorInput.value?.select()
}
function close(selected?: Catalog) {
  if (busy.value) return
  dialog.value?.close()
  original.value = undefined
  if (selected) emit('select', selected)
  else void nextTick(() => trigger.value?.focus())
}
onBeforeUnmount(() => { original.value = undefined; dialog.value?.close() })

async function select() {
  const base = original.value
  if (!base || !canSelect.value || color.value === '') return
  if (existing.value) return close(existing.value)
  const fields: CatalogInput = {
    ...catalogFields(base), colorId: color.value,
    condition: condition.value, license: license.value, mapping: mapping.value
  }
  const { workspaceId, dispatch } = props.controls
  busy.value = true
  message.value = ''
  try {
    const receipt = await dispatch({ kind: 'catalog', workspaceId, body: {
      ...fields, commandId: crypto.randomUUID(), expectedRevision: 0, variantOf: { catalogId: base.id, revision: base.revision }
    } })
    await nextTick()
    if (!original.value || props.controls.workspaceId !== workspaceId) return
    if (!receipt) {
      message.value = props.controls.pending ? 'Close this dialog and resolve Pending confirmations before selecting the variant.'
        : props.controls.feedback || 'Check the catalog before retrying.'
      return
    }
    saved.value = true
    const row = matches.value.find(item => item.id === receipt.entityId)
    if (!available.value || !current.value || receipt.revision !== 1 || matches.value.length !== 1 || !row?.integrationEligible ||
        row.revision !== receipt.revision || row.name !== fields.name || row.license !== fields.license || row.mapping !== fields.mapping) {
      message.value = 'Catalog save recorded. Refresh and inspect the variant before selecting it.'
      return
    }
    busy.value = false
    close(row)
  } finally { busy.value = false }
}
</script>

<template>
  <button ref="trigger" type="button" class="variant-trigger" :disabled="!available" @click="open">Add another color or condition</button>
  <Teleport to="body">
    <dialog v-if="original" ref="dialog" :aria-labelledby="titleId" @cancel.prevent="close()">
      <header class="panel-head"><h2 :id="titleId">Part color and condition</h2></header>
      <form class="form-body" @submit.prevent="select">
        <div class="summary">
          <strong>{{ original.itemNumber }} · {{ original.name }}</strong>
          <small>{{ sourceLabel(original) }} · {{ original.variant ? 'Variant ' + original.variant : 'No variant' }} · {{ label(original.completeness) }}</small>
        </div>
        <fieldset class="fields" :disabled="busy || saved || !current">
          <legend>Choose the part in hand</legend>
          <label v-if="colors.length" class="span">Saved color
            <select :value="colors.some(entry => entry.colorId === color) ? color : ''" @change="color = Number(($event.target as HTMLSelectElement).value)">
              <option value="" disabled>Choose by name or enter an ID below</option>
              <option v-for="entry in colors" :key="entry.colorId" :value="entry.colorId">{{ entry.name }} · ID {{ entry.colorId }}</option>
            </select>
          </label>
          <label>Color ID<input ref="colorInput" v-model.number="color" type="number" min="0" max="2147483647" step="1" required autofocus /></label>
          <label>Condition<select v-model="condition"><option value="new">New</option><option value="used">Used</option></select></label>
        </fieldset>
        <p v-if="problem" role="status">{{ problem }}</p>
        <p v-else-if="existing" role="status">Already registered as <strong>{{ existing.name }}</strong>.</p>
        <fieldset v-else class="fields" :disabled="busy || saved">
          <legend>Verify this new catalog entry</legend>
          <label>Source license<select v-model="license">
            <option value="unknown" disabled>Choose license</option>
            <option value="operator-owned">Operator owned</option><option value="permitted">Permitted</option>
          </select></label>
          <label>Catalog mapping<select v-model="mapping">
            <option value="unmapped" disabled>Check mapping</option><option value="confirmed">Confirmed</option>
          </select></label>
        </fieldset>
        <CatalogMappingReview v-if="existing && current && existing.id !== original.id" :key="existing.id"
          :item="existing" :controls="controls" @finished="colorInput?.focus()" />
        <p v-if="intake" class="hint">Switching keeps the purchase and station. Count again and choose a bin. Entry notes, offer and station readings will clear.</p>
        <p v-else class="hint">This changes the catalog selection only. Stock stays in place.</p>
        <p v-if="message" class="warning" role="alert">{{ message }}</p>
        <footer class="actions">
          <button type="button" :disabled="busy" @click="close()">Cancel</button>
          <button type="submit" class="primary" :disabled="!canSelect">{{ busy ? 'Saving…' : existing ? 'Use existing variant' : 'Save and select variant' }}</button>
        </footer>
      </form>
    </dialog>
  </Teleport>
</template>

<style scoped>
.variant-trigger { justify-self: start }
.summary { display: grid; gap: 4px; overflow-wrap: anywhere }
.summary small { color: var(--muted) }
</style>
