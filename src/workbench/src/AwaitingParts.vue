<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { Catalog, Workspace } from './api'
import type { FigureBoard, FigureRepairCommand } from './figures'
import { combinedShortages, draftName, effective } from './figureRepair'
import { summarizePieces, unchecked } from './figureInspection'
import { money } from './receiving'
import { minorDifference } from './minorAmounts'
import { time } from './presentation'
import { sourceLabel } from './catalogVisuals'
import FigureThumbnail from './FigureThumbnail.vue'
import FigureRepair from './FigureRepair.vue'

const props = defineProps<{ board: FigureBoard; workspace: Workspace; workspaceId: string; draftKey: string; disabled: boolean }>()
const emit = defineEmits<{ finish: [FigureRepairCommand]; failure: [unknown]; refresh: [] }>()
const selected = ref<string[]>([])
const opened = ref('')
const search = ref('')
const limit = ref(12)
const current = computed(() => new Map(props.workspace.catalog.map(item => [item.id, item.revision])))
const pending = computed(() => props.board.bags.filter(bag => !bag.completed))
const groups = computed(() => combinedShortages(pending.value.filter(bag => selected.value.includes(bag.deliveryId))))
const matches = computed(() => {
  const term = search.value.trim().toUpperCase()
  return props.board.bags.filter(bag => !term || [bag.reference, bag.purchaseReference, bag.figure.itemNumber, bag.figure.name,
    bag.holdingLocation].join(' ').toUpperCase().includes(term))
    .sort((a, b) => Number(!!a.completed) - Number(!!b.completed))
})
const visible = computed(() => matches.value.slice(0, limit.value).map(bag => ({
  bag, totals: summarizePieces(bag.inspection.map(piece => piece.check))
})))
function details(item: Catalog) {
  return [item.variant, item.colorId !== null ? 'Color ID ' + item.colorId : '', item.condition, sourceLabel(item),
    'Revision ' + item.revision].filter(Boolean).join(' · ')
}
watch(search, () => { limit.value = 12 })
watch([() => props.workspaceId, () => props.draftKey], () => {
  selected.value = []
  opened.value = search.value = ''
})
watch([() => props.board.bags, () => props.draftKey], () => {
  selected.value = selected.value.filter(id => pending.value.some(bag => bag.deliveryId === id))
  for (const bag of props.board.bags) {
    if (!bag.completed) continue
    try { localStorage.removeItem(draftName(props.draftKey, bag)) } catch { /* Completed bags never load a repair draft. */ }
  }
}, { immediate: true })
</script>

<template>
  <div class="board" role="group" aria-label="Awaiting Parts">
    <div class="bar">
      <strong>{{ pending.length }} awaiting parts · {{ board.bags.length - pending.length }} completed</strong>
      <button type="button" :disabled="disabled" @click="emit('refresh')">Refresh bags</button>
    </div>
    <p v-if="!board.bags.length">There are no saved minifigure inspections yet.</p>
    <label v-else class="find">Find a bag
      <input v-model="search" placeholder="Bag, figure, purchase or holding location" autocomplete="off" :disabled="disabled">
    </label>
    <div v-if="selected.length" class="shortages" role="group" aria-label="Combined shortages">
      <div class="bar">
        <strong>Combined shortages · {{ selected.length }} selected</strong>
        <button type="button" @click="selected = []">Clear selection</button>
      </div>
      <small>Based on saved inspections. Check unverified pieces before sourcing replacements.</small>
      <p v-if="!groups.length">All inspected pieces are present.</p>
      <div v-for="group in groups" :key="group.key" class="summary">
        <FigureThumbnail v-if="current.get(group.part.id) === group.part.revision" :workspace-id="workspaceId"
          :item="group.part" @failure="emit('failure', $event)" />
        <div>
          <strong>{{ group.missing + group.wrong + group.damaged }} to replace · {{ group.unchecked }} unchecked</strong>
          <p>{{ group.part.itemNumber }} · {{ group.part.name }}</p>
          <small>{{ details(group.part) }}</small>
          <small v-if="current.get(group.part.id) !== group.part.revision">Earlier catalog version. Review the bag before choosing stock.</small>
          <small>{{ group.missing }} missing · {{ group.damaged }} damaged · {{ group.wrong }} wrong</small>
          <small>{{ group.bags.join(' · ') }}</small>
        </div>
      </div>
    </div>
    <p v-else-if="pending.length" class="hint">Select one or more bags for a combined list of missing, damaged and wrong pieces.</p>
    <p v-if="board.bags.length && !visible.length">No bags match your search.</p>
    <div v-for="{ bag, totals } in visible" :key="bag.deliveryId" class="bag">
      <div class="summary">
        <input v-if="!bag.completed" v-model="selected" type="checkbox" :value="bag.deliveryId" :aria-label="'Select ' + bag.reference">
        <FigureThumbnail v-if="current.get(bag.figure.id) === bag.figure.revision" :workspace-id="workspaceId"
          :item="bag.figure" @failure="emit('failure', $event)" />
        <div>
          <strong>{{ bag.reference }} · {{ bag.figure.itemNumber }}</strong>
          <p>{{ bag.figure.name }} · {{ bag.figure.condition }}</p>
          <small>{{ bag.purchaseReference }} · {{ bag.holdingLocation || 'No holding location' }}</small>
          <p v-if="bag.completed" class="done">Completed in {{ bag.completed.locationCode }} · {{ money(bag.completed.itemCostMinor, bag.currency) }}</p>
          <p v-else>{{ totals.problems }} to replace · {{ totals.unchecked }} unchecked</p>
        </div>
        <button type="button" :disabled="disabled" :aria-expanded="opened === bag.deliveryId"
          :aria-label="(opened === bag.deliveryId ? 'Close ' : bag.completed ? 'History ' : 'Repair ') + bag.reference"
          @click="opened = opened === bag.deliveryId ? '' : bag.deliveryId">
          {{ opened === bag.deliveryId ? 'Close' : bag.completed ? 'History' : 'Repair' }}
        </button>
      </div>
      <div v-if="opened === bag.deliveryId" class="review">
        <div>
          <strong>Original inspection · {{ time(bag.receivedAt) }}</strong>
          <small>{{ details(bag.figure) }} · Intake cost {{ money(bag.itemCostMinor, bag.currency) }}</small>
          <p v-if="bag.stockNotes?.grade">{{ bag.stockNotes.grade }}</p>
          <p v-if="bag.stockNotes?.buyerNote" class="note"><strong>Buyer note</strong> · {{ bag.stockNotes.buyerNote }}</p>
          <p v-if="bag.stockNotes?.privateNote" class="note"><strong>Private note</strong> · {{ bag.stockNotes.privateNote }}</p>
        </div>
        <template v-if="bag.completed">
          <div>
            <strong>Completed · {{ time(bag.completed.completedAt) }} · {{ bag.completed.locationCode }}</strong>
            <p>Output cost · {{ money(bag.completed.itemCostMinor, bag.currency) }}</p>
            <p v-if="bag.completed.deliveryId === bag.deliveryId">Verified at intake</p>
            <p v-else>Transferred from stock · {{ bag.itemCostMinor === null || bag.completed.itemCostMinor === null ? 'Unknown' :
              money(minorDifference(bag.completed.itemCostMinor, bag.itemCostMinor), bag.currency) }}</p>
          </div>
          <div v-for="(piece, index) in bag.inspection" :key="piece.part.id" class="history">
            <strong>{{ effective(piece).itemNumber }} · {{ effective(piece).name }}</strong>
            <small>{{ details(effective(piece)) }}</small>
            <small v-if="piece.alternate">Confirmed alternate for {{ piece.part.itemNumber }} · {{ piece.part.name }} · {{ details(piece.part) }}</small>
            <p>{{ piece.check.present }} present · {{ piece.check.damaged }} damaged · {{ piece.check.wrong }} wrong ·
              {{ piece.check.missing }} missing · {{ unchecked(piece.check) }} unchecked</p>
            <template v-if="bag.completed.replacements[index]">
              <p>{{ bag.completed.replacements[index].found }} found · {{ bag.completed.replacements[index].untracked }} untracked spares</p>
              <p v-for="source in bag.completed.replacements[index].sources" :key="source.positionId">
                {{ source.quantity }} from {{ source.confirmedLocationCode }} · Position {{ source.positionId }}
              </p>
            </template>
          </div>
        </template>
        <FigureRepair v-else :key="draftName(draftKey, bag)" :bag="bag" :sources="board.sources"
          :workspace="workspace" :workspace-id="workspaceId" :draft-key="draftName(draftKey, bag)" :disabled="disabled"
          @failure="emit('failure', $event)" @finish="emit('finish', $event)" />
      </div>
    </div>
    <button v-if="matches.length > limit" type="button" @click="limit += 12">Show more bags</button>
  </div>
</template>

<style scoped>
.board,.bag,.review,.shortages,.find{display:grid;gap:.6rem;min-width:0;overflow-wrap:anywhere}
.bar,.summary{display:flex;flex-wrap:wrap;align-items:center;gap:.6rem}
.bar{justify-content:space-between}
.summary>div{flex:1;min-width:min(100%,9rem)}
.summary input{width:1.15rem;height:1.15rem;margin:0}
.find{gap:.2rem;font-weight:600;font-size:.875rem}
.bag,.shortages{padding:.65rem;border:1px solid var(--line);border-radius:.4rem}
.shortages{background:var(--soft)}
.review,.history,.shortages .summary{border-top:1px solid var(--line);padding-top:.55rem}
small,.hint{display:block;color:var(--muted)}
.done{color:#286448;font-weight:600}
.note{white-space:pre-wrap}
</style>
