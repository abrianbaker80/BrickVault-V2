<script setup lang="ts">
import { computed, shallowRef } from 'vue'
import type { Location, TransferControls } from './api'
import { heldFor, credited, receiptPositions, type Project, type Requirement, type ProjectTarget } from './buildProjects'
import BuildHolds from './BuildHolds.vue'

const props = defineProps<{
  line: Requirement; project: Project; locations: Location[]; controls: TransferControls; asOf: string; ready: boolean
}>()
const emit = defineEmits<{ failure: [unknown]; refresh: [] }>()
const reserved = computed(() => heldFor(props.line))
const positions = computed(() => receiptPositions(props.line))
type Row = ReturnType<typeof receiptPositions>[number]
const target = shallowRef<{ position: Row; bin: Location; revision: number }>()
function bin(position: Row) {
  return props.locations.find(location => location.id === position.locationId && location.code === position.code)
}
function manage(position: Row) {
  const location = bin(position)
  if (!location || !props.ready || !props.controls.enabled) return
  target.value = { position, bin: location, revision: props.project.revision }
}
const context = computed<ProjectTarget | undefined>(() => {
  const active = target.value
  if (!active) return
  const { project, line } = props
  return {
    id: project.id, revision: active.revision, name: project.name, catalogId: line.catalog.id,
    catalogRevision: line.catalog.revision, purchaseId: active.position.purchaseId,
    remaining: line.quantity - reserved.value,
    stale: project.revision !== active.revision || !bin(active.position)
  }
})
function close() {
  target.value = undefined
  emit('refresh')
}
</script>

<template>
  <section v-if="positions.length || target" class="receipts" :aria-label="'Project holds for ' + line.catalog.itemNumber">
    <strong v-if="reserved">{{ reserved }} held for this project</strong>
    <p v-if="reserved !== credited(line)" class="changed">Review protected pieces before relying on coverage. Check the catalog, counts and buyer obligations.</p>
    <div v-for="position in positions" :key="position.positionId" class="receipt">
      <div>
        <b>{{ position.code }}</b> · {{ position.purchaseReference }} · {{ position.deliveryReference }}
        <small>{{ position.availableQuantity }} free at this receipt</small>
        <small v-for="hold in position.holds" :key="hold.holdId">
          {{ hold.remainingQuantity }} held · Project revision {{ hold.projectRevision }} · {{ hold.credited ? 'Counted toward coverage' : 'Review required' }}
        </small>
        <small v-if="!bin(position)">Refresh to verify this bin.</small>
      </div>
      <button type="button" :aria-label="'Manage holds in ' + position.code + ' · ' + position.purchaseReference + ' · ' + position.deliveryReference"
        :disabled="!ready || !controls.enabled || !bin(position) || (!position.holds.length && reserved === line.quantity)"
        @click="manage(position)">Manage holds</button>
    </div>
    <BuildHolds v-if="target && context" :location="target.bin" :position-id="target.position.positionId" :project="context"
      :as-of="asOf" :connected="ready" :controls="controls" @failure="emit('failure', $event)" @close="close" @recover="close" />
  </section>
</template>

<style scoped>
.receipts { margin-top: .8rem; display: grid; gap: .5rem; min-width: 0 }
.receipt { display: flex; align-items: center; flex-wrap: wrap; gap: .5rem; background: var(--soft); padding: .65rem; border-radius: .5rem }
.receipt > div { flex: 1 1 13rem; min-width: 0 }
small { display: block; color: var(--muted); margin-top: .22rem }
p { margin: 0; color: #854213 }
</style>
