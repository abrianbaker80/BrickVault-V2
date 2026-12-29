<script setup lang="ts">
import { computed, nextTick, ref, useId, watch } from 'vue'
import type { Location } from './api'
import type { AddPartBins } from './addPart'
import RankedBinEvidence from './RankedBinEvidence.vue'

const props = defineProps<{
  rows: AddPartBins['bins']; selected: string; scope: string; disabled?: boolean;
  lockStatus: (id: string) => 'unrestricted' | 'match' | 'conflict'
}>()
const emit = defineEmits<{ choose: [bin: Location] }>()
const current = computed(() => props.rows.find(row => row.location.id === props.selected))
const alternatives = computed(() => props.rows.filter(row => row.location.id !== current.value?.location.id))
const collapsed = ref(false), hideAlternatives = ref(false)
const detailsId = useId(), alternativesId = useId()
const selectedToggle = ref<HTMLButtonElement>()
watch([() => props.selected, () => props.scope], () => {
  collapsed.value = false
  hideAlternatives.value = false
})

async function choose(bin: Location) {
  emit('choose', bin)
  await nextTick()
  if (props.selected === bin.id) {
    hideAlternatives.value = true
    selectedToggle.value?.focus()
  }
}
</script>

<template>
  <div v-if="rows.length" role="group" aria-label="Ranked bins" class="ranked">
    <div v-if="current" class="selected">
      <button ref="selectedToggle" type="button" class="selected-toggle" :aria-expanded="!collapsed"
        :aria-label="current.location.code + ' · Selected bin'" :aria-controls="detailsId" @click="collapsed = !collapsed">
        <span><strong>{{ current.location.code }}</strong> · Selected bin</span>
        <span class="detail-action" aria-hidden="true">{{ collapsed ? 'Show details' : 'Hide details' }}</span>
      </button>
      <div v-show="!collapsed" :id="detailsId" class="selected-details">
        <span>{{ current.location.name }}</span>
        <RankedBinEvidence :row="current" :locked="lockStatus(current.location.id) === 'match'" />
      </div>
    </div>
    <button v-if="current && alternatives.length" type="button" class="alternatives-toggle"
      :aria-expanded="!hideAlternatives" :aria-controls="alternativesId" @click="hideAlternatives = !hideAlternatives">
      {{ hideAlternatives ? 'Show alternatives' : 'Hide alternatives' }} ({{ alternatives.length }})
    </button>
    <div v-if="alternatives.length" v-show="!current || !hideAlternatives" :id="alternativesId" class="alternatives">
      <button v-for="row in alternatives" :key="row.location.id" type="button" class="bin-card"
        :disabled="disabled || lockStatus(row.location.id) === 'conflict'" @click="choose(row.location)">
        <strong>{{ row.location.code }}</strong><span>{{ row.location.name }}</span>
        <RankedBinEvidence in-button :row="row" :locked="lockStatus(row.location.id) === 'match'" />
      </button>
    </div>
  </div>
</template>

<style scoped>
.ranked { display: grid; gap: .5rem; min-width: 0 }
.alternatives { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 12rem), 1fr)); gap: .45rem }
.bin-card, .selected-details { display: grid; text-align: left; gap: .25rem; padding: .6rem .7rem; white-space: normal; overflow-wrap: anywhere; min-width: 0 }
.bin-card { align-content: start }
.bin-card > strong, .selected-toggle strong { font-size: 1.08rem }
.selected { border: 1px solid #588367; border-radius: .55rem; background: #edf6ef; min-width: 0 }
.selected-toggle { display: flex; justify-content: space-between; align-items: center; gap: .45rem; flex-wrap: wrap; width: 100%;
  text-align: left; padding: .55rem .7rem; border-color: transparent; background: transparent; color: #173d2b; white-space: normal; overflow-wrap: anywhere }
.selected-details { border-top: 1px solid #bdccbf }
.detail-action { color: var(--muted); font-size: .82rem }
.alternatives-toggle { justify-self: start }
</style>
