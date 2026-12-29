<script setup lang="ts">
import { computed } from 'vue'
import type { OccupancyFigures } from './storageOccupancy'

const props = defineProps<{
  figures: OccupancyFigures; packing: 'loose' | 'stacked'; ceiling: number;
  pieceLimit?: number | null; grouped?: boolean; binsMissingPieceLimit?: number; binsMissingMeasurement?: number
}>()
const compact = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 })
const integer = new Intl.NumberFormat()
const percent = new Intl.NumberFormat(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 })
const fill = computed(() => props.figures.fillPercent)
const level = computed(() => fill.value === null ? 'unknown' : fill.value < 70 ? 'low' : fill.value < 90 ? 'medium' : 'high')
const fillLabel = computed(() => fill.value === null ? 'Fill unknown' : 'Fill ' + percent.format(fill.value) + '%')
</script>

<template>
  <div class="figures">
    <div class="fill-line">
      <strong>{{ fillLabel }}</strong>
      <span v-if="fill !== null" role="meter" class="meter" :data-level="level" aria-label="Physical fill"
        :aria-valuenow="fill" :aria-valuemax="Math.max(100, fill)" :aria-valuetext="fillLabel">
        <span :style="{ width: Math.min(fill, 100) + '%' }"></span>
      </span>
    </div>
    <span>{{ compact.format(figures.knownMl) }} mL {{ fill === null ? 'known occupied' : 'occupied' }}
      · {{ figures.capacityMl === null ? 'Capacity unmeasured' : compact.format(figures.capacityMl) + ' mL capacity' }}</span>
    <span>{{ integer.format(figures.quantity) }} pieces · {{ grouped ? 'Bin lots' : 'Lots' }}
      {{ integer.format(figures.newLots) }} new / {{ integer.format(figures.usedLots) }} used /
      <span :class="{ caution: figures.unknownLots > 0 }">{{ integer.format(figures.unknownLots) }} unknown</span></span>
    <span>{{ packing === 'loose' ? 'Loose' : 'Stacked' }} packing · {{ ceiling }}% placement ceiling</span>
    <span v-if="figures.unmeasuredQuantity" class="caution">{{ integer.format(figures.unmeasuredQuantity) }} unmeasured pieces</span>
    <span v-if="binsMissingMeasurement" class="caution">{{ integer.format(binsMissingMeasurement) }} {{ binsMissingMeasurement === 1 ? 'bin' : 'bins' }} with unknown fill</span>
    <span v-if="binsMissingPieceLimit" class="caution">{{ integer.format(binsMissingPieceLimit) }} {{ binsMissingPieceLimit === 1 ? 'bin' : 'bins' }} with no piece limit</span>
    <span v-if="!grouped">{{ pieceLimit === undefined ? 'Piece limit unavailable' :
      pieceLimit === null ? 'No piece limit set' : 'Piece limit ' + integer.format(pieceLimit) }}</span>
  </div>
</template>

<style scoped>
.figures { display: grid; gap: .22rem; min-width: 0; overflow-wrap: anywhere; font-size: .83rem }
.fill-line { display: grid; grid-template-columns: auto minmax(3rem, 1fr); align-items: center; gap: .5rem }
.meter { display: block; height: .55rem; border: 1px solid #7e8980; border-radius: .3rem; background: #e9ede9; overflow: hidden }
.meter span { display: block; height: 100%; background: #286343 }
.meter[data-level=medium] span { background: #996800 }
.meter[data-level=high] span { background: #b32d24 }
.caution { color: #6d4900 }
</style>
