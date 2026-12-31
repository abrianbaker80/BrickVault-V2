<script setup lang="ts">
import { computed, nextTick, ref, shallowRef } from 'vue'
import type { Location, TransferControls } from './api'
import { protectedFor, partDescription, type OpeningReservation, type Project, type Requirement } from './buildProjects'
import ProjectCustody from './ProjectCustody.vue'

const props = defineProps<{
  project: Project; locations: Location[]; ready: boolean; controls: TransferControls; openingCustody: boolean
}>()
const emit = defineEmits<{ review: [string]; failure: [unknown]; refresh: [] }>()
type Hold = Requirement['holds'][number]
type Pick = { line: Requirement; hold: Hold }
type Bin = { id: string; code: string; picks: Pick[]; remaining: number }
type OpeningBin = { id: string; code: string; reservations: { line: Requirement; hold: OpeningReservation; quantity: number; checkedOut: boolean }[] }
const natural = new Intl.Collator('en', { numeric: true, sensitivity: 'base' })
const bins = computed(() => new Map(props.locations.map(bin => [bin.id, bin])))
const heading = ref<HTMLElement>()
const pickingOnly = ref(false)

const summary = computed(() => {
  const byBin = new Map<string, Bin>()
  const openingByBin = new Map<string, OpeningBin>()
  let required = 0, toPick = 0, checkedOut = 0, review = 0, linked = 0, reserve = 0, openingReserved = 0
  const outstanding: { line: Requirement; count: number }[] = []
  const opening: { line: Requirement; count: number }[] = []
  for (const line of props.project.lines) {
    required += line.quantity
    const count = line.quantity - protectedFor(line)
    if (count > 0) { outstanding.push({ line, count }); reserve += count }
    if (line.linkedOpeningQuantity) {
      opening.push({ line, count: line.linkedOpeningQuantity })
      linked += line.linkedOpeningQuantity
    }
    for (const hold of line.openingReservations ?? []) {
      const out = hold.checkedOut ?? 0, atSource = hold.remainingQuantity - out
      const add = (id: string, code: string, quantity: number, checkedOut: boolean) => {
        const group: OpeningBin = openingByBin.get(id) ?? { id, code, reservations: [] }
        openingByBin.set(id, group)
        group.reservations.push({ line, hold, quantity, checkedOut })
      }
      if (atSource) add(hold.locationId, hold.binCode, atSource, false)
      if (out && hold.projectLocationId && hold.projectBinCode) add(hold.projectLocationId, hold.projectBinCode, out, true)
      checkedOut += out
      if (props.openingCustody && hold.credited) toPick += atSource
      openingReserved += hold.remainingQuantity
      if (!hold.credited) review += hold.remainingQuantity
    }
    for (const hold of line.holds) {
      let group = byBin.get(hold.locationId)
      if (!group) {
        group = { id: hold.locationId, code: hold.code, picks: [], remaining: 0 }
        byBin.set(group.id, group)
      }
      group.picks.push({ line, hold })
      if (!hold.credited) review += hold.remainingQuantity
      else if (hold.checkedOut) checkedOut += hold.remainingQuantity
      else {
        toPick += hold.remainingQuantity
        group.remaining += hold.remainingQuantity
      }
    }
  }
  const groups = Array.from(byBin.values()).sort((a, b) => natural.compare(a.code, b.code) || a.id.localeCompare(b.id))
  for (const group of groups) group.picks.sort((a, b) => natural.compare(a.line.catalog.itemNumber, b.line.catalog.itemNumber) ||
    natural.compare(a.hold.purchaseReference, b.hold.purchaseReference) || a.hold.holdId.localeCompare(b.hold.holdId))
  const openingGroups = [...openingByBin.values()].sort((a, b) => natural.compare(a.code, b.code) || a.id.localeCompare(b.id))
  return { groups, outstanding, required, checkedOut, toPick, review, reserve, linked, opening, openingReserved, openingGroups }
})
const visible = computed(() => pickingOnly.value
  ? summary.value.groups.filter(group => group.remaining).map(group => ({ ...group,
    picks: group.picks.filter(row => row.hold.credited && !row.hold.checkedOut) }))
  : summary.value.groups)
const visibleOpening = computed(() => pickingOnly.value
  ? summary.value.openingGroups.map(bin => ({ ...bin, reservations: bin.reservations.filter(row => props.openingCustody && row.hold.credited && !row.checkedOut) }))
      .filter(bin => bin.reservations.length)
  : summary.value.openingGroups)
const selected = shallowRef<{ hold: Hold; source: Location; catalogId: string }>()
const current = computed(() => props.project.lines.find(line => line.catalog.id === selected.value?.catalogId))

function move({ hold, line }: Pick) {
  const source = bins.value.get(hold.locationId)
  if (!source || source.code !== hold.code || !hold.credited || !props.ready || !props.controls.enabled) return
  selected.value = { hold, source, catalogId: line.catalog.id }
}
function close() {
  selected.value = undefined
  emit('refresh')
  void nextTick(() => heading.value?.focus())
}
</script>

<template>
  <section aria-label="Project pick list" class="picking">
    <h3 ref="heading" tabindex="-1">{{ summary.checkedOut }} of {{ summary.required }} checked out</h3>
    <div class="progress">
      <span>{{ summary.toPick }} to pick</span>
      <span>{{ summary.reserve }} to reserve</span>
      <span>{{ summary.review }} to review</span>
      <span v-if="summary.openingReserved">{{ summary.openingReserved }} reserved from opening stock</span>
      <span v-if="summary.linked">{{ summary.linked }} linked opening pieces</span>
    </div>
    <p v-if="summary.checkedOut === summary.required">All required pieces are checked out. They remain reserved until you record their disposition.</p>
    <label><input type="checkbox" v-model="pickingOnly" /> Show only pieces to pick</label>
    <p v-if="pickingOnly && !visible.length && !visibleOpening.length">No reserved pieces are ready to pick. Clear the filter to review all requirements.</p>
    <section v-for="bin in visible" :key="bin.id" :aria-label="bin.code" class="bin">
      <h4>{{ bin.code }}</h4>
      <ul>
        <li v-for="row in bin.picks" :key="row.hold.holdId">
          <div>
            <strong>{{ row.hold.remainingQuantity }} × {{ row.line.catalog.itemNumber }} · {{ row.line.catalog.name }}</strong>
            <small>{{ partDescription(row.line.catalog) }}</small>
            <small>{{ row.hold.purchaseReference }} · {{ row.hold.deliveryReference }}</small>
            <small v-if="row.line.holds.length > 1">Hold {{ row.hold.holdId }}</small>
            <b v-if="!row.hold.credited" class="warning">Review required</b>
            <b v-else-if="row.hold.checkedOut">Checked out</b>
          </div>
          <button v-if="row.hold.credited" type="button" @click="move(row)"
            :disabled="!ready || !controls.enabled || bins.get(bin.id)?.code !== row.hold.code">
            {{ row.hold.checkedOut ? 'Return pieces' : 'Check out' }}
          </button>
          <button v-else type="button" @click="emit('review', row.line.catalog.id)">Review hold</button>
        </li>
      </ul>
    </section>
    <section v-if="summary.linked && !pickingOnly" class="bin" aria-label="Linked opening holds">
      <h4>Linked opening holds</h4>
      <p>These pieces stay protected in opening stock. They are unavailable for checkout or coverage.</p>
      <ul>
        <li v-for="{ line, count } in summary.opening" :key="line.catalog.id">
          <div><strong>{{ count }} × {{ line.catalog.itemNumber }} · {{ line.catalog.name }}</strong></div>
          <button type="button" @click="emit('review', line.catalog.id)">Review requirement</button>
        </li>
      </ul>
    </section>
    <section v-if="visibleOpening.length" class="bin" aria-label="Opening stock reserved for this project">
      <h4>Opening stock reservations</h4>
      <section v-for="bin in visibleOpening" :key="bin.id" :aria-label="'Opening reservations in ' + bin.code">
        <h5>{{ bin.code }}</h5>
        <ul role="list">
          <li v-for="{ line, hold, quantity, checkedOut } in bin.reservations" :key="hold.holdId">
            <div>
              <strong>{{ quantity }} × {{ line.catalog.itemNumber }} · {{ line.catalog.name }}</strong>
              <small v-if="checkedOut">Checked out</small>
              <small>Listing {{ hold.inventoryId }} · {{ hold.credited ? 'Counted toward coverage' : 'Review required' }}</small>
            </div>
            <button type="button" @click="emit('review', line.catalog.id)">Review requirement</button>
          </li>
        </ul>
      </section>
    </section>
    <section v-if="summary.reserve && !pickingOnly" class="bin">
      <h4>Still to reserve</h4>
      <p>Free pieces can cover a plan before they are reserved. Review each requirement to choose the receipt.</p>
      <ul>
        <li v-for="{ line, count } in summary.outstanding" :key="line.catalog.id">
          <div>
            <strong>{{ count }} × {{ line.catalog.itemNumber }} · {{ line.catalog.name }}</strong>
            <small>{{ partDescription(line.catalog) }}</small>
            <small>{{ line.availableQuantity }} available</small>
          </div>
          <button type="button" @click="emit('review', line.catalog.id)">Review requirement</button>
        </li>
      </ul>
    </section>
    <ProjectCustody v-if="selected && current" :hold="selected.hold" :source="selected.source" :line="current"
      :project="project" :controls="controls" :ready="ready" @close="close" @failure="emit('failure', $event)" />
  </section>
</template>

<style scoped>
.picking { padding: 1rem; overflow-wrap: anywhere; min-width: 0 }
h3, h4, ul, p { margin: 0 }
ul { list-style: none; padding: 0 }
.progress, label, li { display: flex; align-items: center; gap: .6rem; flex-wrap: wrap }
.progress { margin: .6rem 0 1rem }
.progress span { border: 1px solid var(--line); border-radius: .5rem; padding: .3rem .6rem }
label input { width: auto }
.bin { margin-top: 1rem }
h4 { padding: .6rem; background: var(--soft); border-radius: .4rem }
li { padding: .7rem .5rem; border-bottom: 1px solid var(--line) }
li div { flex: 1 1 15rem; min-width: 0 }
small { display: block; color: var(--muted) }
p { margin-block: .5rem }
</style>
