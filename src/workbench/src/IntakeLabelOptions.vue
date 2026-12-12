<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { labelMedia, stationStates, type IntakeLabelIntent, type Station } from './intakeStation'

const props = defineProps<{ stations: Station[]; catalogId: string; catalogRevision: number; preferredStation?: string }>()
const emit = defineEmits<{ change: [intent: IntakeLabelIntent | null, valid: boolean] }>()
const mode = ref<'none' | IntakeLabelIntent['mode']>('none')
const stationId = ref(props.preferredStation ?? '')
const media = ref(false), notes = ref(''), price = ref(''), currency = ref('')
const printers = computed(() => props.stations.filter(station => station.capabilities.includes('minifig_label') &&
  (station.state === 'offline' || station.state === 'online')))
const named = computed(() => printers.value.find(station => station.id === stationId.value))
const labelPrice = computed(() => price.value.trim() ? Number(price.value) : undefined)
const labelCurrency = computed(() => currency.value.trim().toUpperCase() || undefined)
const validPrice = computed(() => labelPrice.value === undefined ? labelCurrency.value === undefined :
  /^[0-9]{1,7}(?:\.[0-9]{1,4})?$/.test(price.value.trim()) && labelPrice.value <= 1_000_000 &&
  /^[A-Z]{3}$/.test(labelCurrency.value ?? ''))
watch([stationId, mode], () => { media.value = false }, { flush: 'sync' })
watch([mode, named, media, notes, labelPrice, labelCurrency, validPrice], () => {
  if (mode.value === 'none') { emit('change', null, true); return }
  if (!named.value || (mode.value === 'direct' && !media.value) || !validPrice.value) {
    emit('change', null, false)
    return
  }
  emit('change', { catalogId: props.catalogId, catalogRevision: props.catalogRevision, stationId: named.value.id,
    mode: mode.value, confirmedMedia: mode.value === 'direct' ? labelMedia : undefined,
    labelNotes: notes.value.trim() || undefined, labelPrice: labelPrice.value, labelCurrency: labelCurrency.value }, true)
}, { immediate: true, flush: 'sync' })
</script>

<template>
  <div class="label-options" role="group" aria-label="Label after receiving">
    <label>Minifigure label after saving<select v-model="mode">
      <option value="none">No label</option><option value="direct" :disabled="!printers.length">Print when saved</option>
      <option value="queued" :disabled="!printers.length">Hold when saved</option>
    </select></label>
    <template v-if="mode !== 'none'">
      <label>Label station<select v-model="stationId" required>
        <option value="">Choose a station</option>
        <option v-for="station in printers" :key="station.id" :value="station.id">{{ station.name }} · {{ stationStates[station.state] }}</option>
      </select></label>
      <label>Bag notes (optional)<input v-model="notes" maxlength="80"></label>
      <label>Selling price (optional)<input v-model="price" inputmode="decimal" maxlength="12"></label>
      <label>Price currency (optional)<input v-model="currency" maxlength="3"></label>
      <label v-if="mode === 'direct'" class="check"><input type="checkbox" v-model="media" required>
        I verified that 2.25 × 1.25 in labels are loaded.
      </label>
      <p v-if="!validPrice" class="warning" role="status">Enter an explicit price and its currency together, or leave both blank.</p>
    </template>
  </div>
</template>

<style scoped>
.label-options{grid-column:1/-1;display:flex;align-items:end;flex-wrap:wrap;gap:.6rem;padding:.65rem;border:1px solid var(--line);border-radius:.35rem}
.label-options label{display:grid;gap:.25rem}.label-options .check{display:flex;align-items:center;gap:.45rem}
.check input{width:auto;min-height:0}.label-options p{width:100%}
</style>
