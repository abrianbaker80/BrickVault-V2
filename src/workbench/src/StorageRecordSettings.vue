<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { Catalog, Location } from './api'
import StorageMeasurements from './StorageMeasurements.vue'
import StorageRulesStatus from './StorageRulesStatus.vue'
import type { StorageBin } from './storageRules'
import { occupancyTypeLabel } from './storageOccupancy'
import { useStorageRules } from './useStorageRules'

const props = defineProps<{ record: Catalog | Location; editable: boolean }>()
const { snapshot, canEdit, save } = useStorageRules()
const bin = computed(() => 'code' in props.record)
const row = computed(() => bin.value
  ? snapshot.value?.bins.find(settings => settings.locationId === props.record.id)
  : snapshot.value?.items.find(settings => settings.catalogId === props.record.id))
const binRule = computed(() => row.value && 'locationId' in row.value ? row.value : undefined)
const itemRule = computed(() => row.value && 'catalogId' in row.value ? row.value : undefined)
const common = ref({ length: '', width: '', height: '' })
const address = ref({ cabinet: '', drawer: '', slot: '' })
const rules = ref({ sortOrder: 0, separateSpace: false, skuLimit: '', storageType: 'any' as StorageBin['storageType'],
  condition: 'any' as StorageBin['condition'], mixParts: '', mixColors: '', mixConditions: '' })
const packing = ref({ loosePercent: 65, stackedPercent: 65, keepUpright: true })
const issue = ref('')
const savedDraft = ref('')
const draftKey = computed(() => JSON.stringify([common.value, bin.value ? [address.value, rules.value] : packing.value]))
const older = computed(() => row.value && ('locationRevision' in row.value ? row.value.locationRevision : row.value.catalogRevision) !== props.record.revision)
const changed = computed(() => older.value || savedDraft.value !== draftKey.value)
watch([() => props.record.id, () => props.record.revision, () => row.value?.version], () => {
  const current = row.value, settings = binRule.value
  common.value = { length: String(current?.lengthMm ?? ''), width: String(current?.widthMm ?? ''), height: String(current?.heightMm ?? '') }
  address.value = { cabinet: settings?.cabinet ?? '', drawer: String(settings?.drawer ?? ''), slot: String(settings?.slot ?? '') }
  rules.value = { sortOrder: settings?.sortOrder ?? 0, separateSpace: settings?.separateSpace ?? false, skuLimit: String(settings?.skuLimit ?? ''),
    storageType: settings?.storageType ?? 'any', condition: settings?.condition ?? 'any',
    mixParts: String(settings?.mixParts ?? ''), mixColors: String(settings?.mixColors ?? ''), mixConditions: String(settings?.mixConditions ?? '') }
  packing.value = { loosePercent: itemRule.value?.loosePercent ?? 65, stackedPercent: itemRule.value?.stackedPercent ?? 65,
    keepUpright: itemRule.value?.keepUpright ?? true }
  savedDraft.value = draftKey.value
  issue.value = ''
}, { immediate: true })

const choice = (value: string) => value === '' ? null : value === 'true'
function submit() {
  if (!canEdit.value || !props.editable || !changed.value) return
  issue.value = ''
  const dimensions = [common.value.length.trim(), common.value.width.trim(), common.value.height.trim()]
  if (dimensions.some(Boolean) && !dimensions.every(value =>
    /^\d+(?:[.,]\d{1,2})?$/.test(value) && Number(value.replace(',', '.')) >= .01 && Number(value.replace(',', '.')) <= 100_000)) {
    issue.value = 'Enter all three dimensions between 0.01 and 100000 mm, with up to two decimal places.'
    return
  }
  const [lengthMm, widthMm, heightMm] = dimensions.map(value => value ? Number(value.replace(',', '.')) : null)
  const command = { commandId: crypto.randomUUID(), expectedVersion: row.value?.version ?? 0, lengthMm, widthMm, heightMm }
  if (bin.value) {
    const cabinet = address.value.cabinet.trim() || null
    const drawer = Number(address.value.drawer) || null, slot = Number(address.value.slot) || null
    if ((drawer === null) !== (slot === null) || (!cabinet && drawer !== null)) {
      issue.value = 'Enter a cabinet before assigning both drawer and slot.'
      return
    }
    void save({ ...command, locationId: props.record.id, locationRevision: props.record.revision, cabinet, drawer, slot,
      sortOrder: rules.value.sortOrder, storageType: rules.value.storageType, condition: rules.value.condition,
      mixParts: choice(rules.value.mixParts), mixColors: choice(rules.value.mixColors), mixConditions: choice(rules.value.mixConditions),
      separateSpace: rules.value.separateSpace, skuLimit: Number(rules.value.skuLimit) || null })
  } else {
    void save({ ...command, catalogId: props.record.id, catalogRevision: props.record.revision, ...packing.value })
  }
}
</script>

<template>
  <details class="storage-record">
    <summary>{{ bin ? 'Storage settings' : 'Item measurements' }}</summary>
    <form class="form-body" :aria-label="bin ? 'Bin storage settings' : 'Catalog item measurements'" @submit.prevent="submit">
      <StorageRulesStatus />
      <p v-if="older" class="warning" role="status">These settings were recorded for an earlier revision. Verify the values against the current record before saving.</p>
      <fieldset v-if="snapshot" :disabled="!canEdit || !editable">
        <template v-if="bin">
          <div class="fields">
            <label>Cabinet<input v-model="address.cabinet" maxlength="48"></label>
            <label>Drawer<input v-model="address.drawer" type="number" min="1" max="999999" step="1"></label>
            <label>Slot<input v-model="address.slot" type="number" min="1" max="999999" step="1"></label>
            <label>Sort order<input v-model.number="rules.sortOrder" required type="number" min="0" max="999999" step="1"></label>
            <label>Allowed item type<select v-model="rules.storageType">
              <option v-for="(label, key) in occupancyTypeLabel" :key="key" :value="key">
                {{ key === 'container' ? 'Grouping only (room, cabinet or shelf)' : label }}
              </option>
            </select></label>
            <label>Allowed condition<select v-model="rules.condition">
              <option value="any">Any</option><option value="new">New</option><option value="used">Used</option>
            </select></label>
            <label>Distinct item limit<input v-model="rules.skuLimit" type="number" min="1" max="1000000" step="1" placeholder="No limit"></label>
            <label>Mix items<select v-model="rules.mixParts"><option value="">Use workspace rule</option><option value="true">Allow</option><option value="false">Prevent</option></select></label>
            <label>Mix colors<select v-model="rules.mixColors"><option value="">Use workspace rule</option><option value="true">Allow</option><option value="false">Prevent</option></select></label>
            <label>Mix conditions<select v-model="rules.mixConditions"><option value="">Use workspace rule</option><option value="true">Allow</option><option value="false">Prevent</option></select></label>
          </div>
          <label class="upright"><input type="checkbox" v-model="rules.separateSpace"> Reserve separate space for each piece</label>
          <p v-if="rules.storageType.includes('+')" class="field-hint">Only the selected types can enter this bin. Mixing rules still apply.</p>
          <p class="field-hint">Choose this for items that cannot nest. Check mixed shapes and nesting by hand. The fill limit always applies.</p>
        </template>
        <StorageMeasurements v-model:length="common.length" v-model:width="common.width" v-model:height="common.height" :scope="bin ? 'Usable' : 'Item'" />
        <template v-if="!bin">
          <div class="fields">
            <label>Loose packing efficiency (%)<input v-model.number="packing.loosePercent" required type="number" min="1" max="100" step="1"></label>
            <label>Stacked packing efficiency (%)<input v-model.number="packing.stackedPercent" required type="number" min="1" max="100" step="1"></label>
            <label class="upright"><input type="checkbox" v-model="packing.keepUpright"> Keep upright</label>
          </div>
          <p class="field-hint">Estimate the percentage of the occupied space that the items themselves fill. Both estimates start at 65%.</p>
        </template>
        <p v-if="issue" class="warning" role="alert">{{ issue }}</p>
        <button class="primary" :disabled="!canEdit || !editable || !changed">{{ bin ? 'Save bin settings' : 'Save item measurements' }}</button>
      </fieldset>
    </form>
  </details>
</template>

<style scoped>
.upright { display: flex; align-items: center; gap: .5rem }
.upright input[type=checkbox] { width: auto; min-height: 0 }
.storage-record { margin: .8rem 1rem; border: 1px solid var(--line); border-radius: .5rem; overflow-wrap: anywhere }
summary { cursor: pointer; padding: .6rem .75rem; font-weight: 650 }
.form-body { padding: .6rem .75rem .75rem }
fieldset { display: grid; gap: .65rem; border: 0; padding: 0; margin: 0; min-width: 0 }
.fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 8rem), 1fr)); gap: .5rem }
.fields input, .fields select { width: 100%; min-width: 0 }
fieldset button { justify-self: start }
</style>
