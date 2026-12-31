<script setup lang="ts">
import { computed, shallowRef } from 'vue'
import type { Catalog, Location, TransferControls } from './api'
import { heldFor, protectedFor, creditedReceipt, receiptPositions, type Project, type Requirement, type ProjectTarget } from './buildProjects'
import ProjectQuarantine from './ProjectQuarantine.vue'
import { lossCaseLink } from './countLinks'
import ProjectCustody from './ProjectCustody.vue'
import BuildHolds from './BuildHolds.vue'

const props = defineProps<{
  line: Requirement; project: Project; catalog: Catalog[]; locations: Location[]; controls: TransferControls; asOf: string; ready: boolean
}>()
const emit = defineEmits<{ failure: [unknown]; refresh: [] }>()
type Hold = Requirement['holds'][number]
const moving = shallowRef<{ hold: Hold; source: Location; quarantine: boolean; reviewName: boolean }>()
const currentCatalog = computed(() => props.catalog.find(item => item.id === props.line.catalog.id))
const renamedCatalog = computed(() => {
  const recorded = props.line.catalog, current = currentCatalog.value
  if (!recorded.integrationEligible || !current?.integrationEligible || current.revision <= recorded.revision ||
      current.revision !== props.line.currentRevision) return
  const fields = new Set<keyof Catalog>([...Object.keys(recorded), ...Object.keys(current)] as (keyof Catalog)[])
  fields.delete('name')
  fields.delete('revision')
  if ([...fields].every(field => recorded[field] === current[field])) return current
})
function canReviewName(hold: Hold) {
  return hold.checkedOut === true && !hold.credited && !hold.shortageId && !!renamedCatalog.value
}
function move(hold: Hold, quarantine = false) {
  const source = props.locations.find(l => l.id === hold.locationId && l.code === hold.code)
  const reviewName = !quarantine && canReviewName(hold)
  if (source && (quarantine ? hold.checkedOut && !hold.shortageId : !hold.shortageId && (hold.credited || reviewName)) &&
      props.ready && props.controls.enabled && !props.controls.pending)
    moving.value = { hold, source, quarantine, reviewName }
}
const reserved = computed(() => heldFor(props.line))
const atLimit = computed(() => protectedFor(props.line) >= props.line.quantity)
const positions = computed(() => receiptPositions(props.line))
type Row = ReturnType<typeof receiptPositions>[number]
const target = shallowRef<{ position: Row; bin: Location; revision: number }>()
function bin(position: Row) {
  return props.locations.find(location => location.id === position.locationId && location.code === position.code)
}
function manage(position: Row) {
  const location = bin(position)
  if (!location || !props.ready || !props.controls.enabled || (!position.holds.length && atLimit.value)) return
  target.value = { position, bin: location, revision: props.project.revision }
}
const context = computed<ProjectTarget | undefined>(() => {
  const active = target.value
  if (!active) return
  const { project, line } = props
  return {
    id: project.id, revision: active.revision, name: project.name, catalogId: line.catalog.id,
    catalogRevision: line.catalog.revision, purchaseId: active.position.purchaseId,
    remaining: line.quantity - protectedFor(line),
    stale: project.revision !== active.revision || !bin(active.position)
  }
})
function close() {
  target.value = undefined
  moving.value = undefined
  emit('refresh')
}
</script>

<template>
  <section v-if="positions.length || target || moving" class="receipts" :aria-label="'Project holds for ' + line.catalog.itemNumber">
    <strong v-if="reserved">{{ reserved }} held for this project</strong>
    <p v-if="reserved !== creditedReceipt(line)" class="changed">Review protected pieces before relying on coverage. Check the catalog, counts and buyer obligations.</p>
    <div v-for="position in positions" :key="position.positionId" class="receipt">
      <div>
        <b>{{ position.code }}</b> · {{ position.purchaseReference }} · {{ position.deliveryReference }}
        <small>{{ position.availableQuantity }} free at this receipt</small>
        <small v-for="hold in position.holds" :key="hold.holdId">
          {{ hold.remainingQuantity }} held · Project revision {{ hold.projectRevision }} · {{ hold.credited ? 'Counted toward coverage' : 'Review required' }}
          <span v-if="hold.checkedOut"> · Checked out</span>
          <span v-if="position.holds.length > 1"> · Hold {{ hold.holdId }}</span>
          <button v-if="!hold.shortageId && (hold.credited || canReviewName(hold))" type="button"
            :disabled="!ready || !controls.enabled || controls.pending || !bin(position)"
            @click="move(hold)">{{ hold.checkedOut ? 'Return pieces' : 'Check out' }}</button>
          <a v-if="hold.checkedOut && hold.shortageId" :href="lossCaseLink(hold.locationId, hold.positionId, hold.shortageId)">Review shortage</a>
          <button v-else-if="hold.checkedOut" type="button" :disabled="!ready || !controls.enabled || !bin(position)"
            @click="move(hold, true)">Quarantine pieces</button>
        </small>
        <small v-if="position.availableQuantity && position.holds.some(h => h.checkedOut)">Transfer free pieces to another bin
          to back an offer while this receipt position has a checkout.</small>
        <small v-if="!bin(position)">Refresh to verify this bin.</small>
      </div>
      <button type="button" :aria-label="'Manage holds in ' + position.code + ' · ' + position.purchaseReference + ' · ' + position.deliveryReference"
        :disabled="!ready || !controls.enabled || !bin(position) || (!position.holds.length && atLimit)"
        @click="manage(position)">Manage holds</button>
    </div>
    <ProjectQuarantine v-if="moving?.quarantine" :hold="moving.hold" :source="moving.source" :line="line" :project="project"
      :current="currentCatalog" :controls="controls" :ready="ready" @close="close" />
    <ProjectCustody v-else-if="moving" :hold="moving.hold" :source="moving.source" :line="line" :project="project"
      :reviewed-catalog="moving.reviewName ? renamedCatalog : undefined"
      :controls="controls" :ready="ready" @failure="emit('failure', $event)" @close="close" />
    <BuildHolds v-if="target && context" :location="target.bin" :position-id="target.position.positionId" :project="context"
      :as-of="asOf" :connected="ready" :controls="controls" @failure="emit('failure', $event)" @close="close" @recover="close" />
  </section>
</template>

<style scoped>
.receipts { margin-top: .8rem; display: grid; gap: .5rem; min-width: 0 }
.receipt { display: flex; align-items: center; flex-wrap: wrap; gap: .5rem; background: var(--soft); padding: .65rem; border-radius: .5rem }
.receipt > div { flex: 1 1 13rem; min-width: 0 }
small button, small a { margin-left: .35rem }
small { display: block; overflow-wrap: anywhere; color: var(--muted); margin-top: .22rem }
p { margin: 0; color: #854213 }
</style>
