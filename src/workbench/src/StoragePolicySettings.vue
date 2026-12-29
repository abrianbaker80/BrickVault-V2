<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import StorageRulesStatus from './StorageRulesStatus.vue'
import { useStorageRules } from './useStorageRules'

const { snapshot, canEdit, save } = useStorageRules()
const policy = computed(() => snapshot.value?.policy)
const draft = ref({ resultCount: 5, consolidate: true, mixParts: true, mixColors: true, mixConditions: true,
  maxFillPercent: 90, packingMode: 'loose' as 'loose' | 'stacked' })
watch(() => policy.value?.version, () => {
  const current = policy.value
  if (!current) return
  const { commandId, version, ...fields } = current
  draft.value = fields
}, { immediate: true })

const changed = computed(() => policy.value && (
  Object.entries(draft.value) as [keyof typeof draft.value, string | boolean | number][]
).some(([key, value]) => policy.value?.[key] !== value))

function prepareSeparation() {
  draft.value = { ...draft.value, mixParts: false, mixColors: false, mixConditions: false }
}

function submit() {
  if (canEdit.value && changed.value && policy.value)
    void save({ commandId: crypto.randomUUID(), expectedVersion: policy.value.version, ...draft.value })
}
</script>

<template>
  <section class="panel storage-policy" aria-label="Placement recommendations">
    <header class="panel-head"><h2>Placement recommendations</h2><span class="count">All workstations</span></header>
    <form class="form-body" @submit.prevent="submit">
      <StorageRulesStatus />
      <fieldset v-if="policy" class="policy-fields" :disabled="!canEdit">
        <div class="limits">
          <label>Maximum suggestions
            <input v-model.number="draft.resultCount" required type="number" min="1" max="10" step="1">
          </label>
          <label>Maximum measured fill (%)
            <input v-model.number="draft.maxFillPercent" required type="number" min="1" max="100" step="1">
          </label>
          <label>Packing method
            <select v-model="draft.packingMode">
              <option value="loose">Loose</option><option value="stacked">Stacked</option>
            </select>
          </label>
        </div>
        <label class="check"><input v-model="draft.consolidate" type="checkbox"> Prefer bins with the same item, color and condition</label>
        <label class="check"><input v-model="draft.mixParts" type="checkbox"> Allow different items in one bin</label>
        <label class="check"><input v-model="draft.mixColors" type="checkbox"> Allow different colors in one bin</label>
        <label class="check"><input v-model="draft.mixConditions" type="checkbox"> Allow new and used stock in one bin</label>
        <button type="button" @click="prepareSeparation">Separate items, colors and conditions</button>
        <p class="field-hint">Review your choices before saving. Individual bins can set their own mixing rules. Enter usable bin dimensions in Locations and item measurements in Catalog.</p>
        <button class="primary" :disabled="!canEdit || !changed">Save placement policy</button>
      </fieldset>
    </form>
  </section>
</template>

<style scoped>
.storage-policy { max-width: 42rem; margin-top: 1rem }
.policy-fields { display: grid; gap: .65rem; border: 0; padding: 0; margin: 0; min-width: 0 }
.limits { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 10rem), 1fr)); gap: .65rem }
.limits input, .limits select { min-width: 0; width: 100% }
.check { display: flex; gap: .5rem; align-items: start; line-height: 1.4 }
.check input { min-height: 0; width: auto; margin-top: .25rem }
.policy-fields button { justify-self: start }
</style>
