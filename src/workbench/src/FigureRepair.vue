<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { Workspace } from './api'
import type { FigureRepairCommand } from './figures'
import { count, coverage, effective, newDraft, restoreDraft, sameIdentity, usableSources,
  type Bag, type Choice, type Replacement, type Source } from './figureRepair'
import { unchecked } from './figureInspection'
import { sameLabel } from './binLabels'
import { capacityPreview, exceedsCapacity } from './binCapacity'
import { useBinRegistry } from './useBinRegistry'
import { useDestinationLock } from './useDestinationLock'
import { sourceLabel } from './catalogVisuals'
import FigureThumbnail from './FigureThumbnail.vue'

const props = defineProps<{ bag: Bag; sources: Source[]; workspace: Workspace; workspaceId: string; draftKey: string; disabled: boolean }>()
const emit = defineEmits<{ finish: [FigureRepairCommand]; failure: [unknown] }>()
const draft = ref(newDraft(props.bag))
const storageMessage = ref('')
try {
  const saved = localStorage.getItem(props.draftKey)
  if (saved) draft.value = restoreDraft(props.bag, saved)
} catch {
  storageMessage.value = 'Could not restore choices. Review every part before completing this bag.'
}
watch(draft, value => {
  try {
    localStorage.setItem(props.draftKey, JSON.stringify(value))
    storageMessage.value = ''
  } catch { storageMessage.value = 'This browser could not retain your choices. Keep this bag open until you finish.' }
}, { deep: true, flush: 'sync' })

const catalog = computed(() => new Map(props.workspace.catalog.map(item => [item.id, item])))
const figure = computed(() => catalog.value.get(props.bag.figure.id))
const changed = computed(() => [props.bag.figure, ...props.bag.inspection.map(effective)].flatMap(item => {
  const current = catalog.value.get(item.id)
  const compatible = sameIdentity(item, current)
  return compatible && current?.revision === item.revision ? [] : [{ item, current, compatible }]
}))
const revised = ref(false)
const verified = ref(false)
const sourceCodes = ref<Record<string, string>>({})
const destinationCode = ref('')
const bins = useBinRegistry()
const destination = computed(() => bins.destinations.value.find(row => row.id === draft.value.locationId))
const lock = useDestinationLock(() => props.workspaceId, () => !props.disabled, reason => emit('failure', reason),
  () => draft.value.locationId, () => figure.value, () => props.workspace.asOf)

const lines = computed(() => props.bag.inspection.map((piece, index) => {
  const choice = draft.value.rows[index]
  const item = effective(piece), current = catalog.value.get(item.id)
  const usable = sameIdentity(item, current) ? usableSources(props.sources, props.bag.currency, current) : []
  const selected = choice.sources.map(entry => ({
    entry, source: usable.find(source => source.positionId === entry.positionId)
  }))
  const available = usable.filter(source => !choice.sources.some(entry => entry.positionId === source.positionId))
  return { piece, item, current, choice, selected, available, remaining: coverage(piece, choice), unchecked: unchecked(piece.check) }
}))
const net = computed(() => 1 - lines.value.reduce((sum, line) => sum + line.selected.reduce((total, donor) =>
  total + (donor.source && donor.source.locationCode === destination.value?.code ? count(donor.entry.quantity) || 0 : 0), 0), 0))
const room = computed(() => bins.rows.value.get(draft.value.locationId))

function addTracked(event: Event, line: (typeof lines.value)[number]) {
  const select = event.target as HTMLSelectElement
  const source = line.available.find(option => option.positionId === select.value)
  select.value = ''
  if (!source || props.disabled || !(line.remaining > 0)) return
  line.choice.sources.push({ positionId: source.positionId, quantity: String(Math.min(line.remaining, source.freeQuantity)) })
}
function removeTracked(choice: Choice, index: number) {
  delete sourceCodes.value[choice.sources[index].positionId]
  choice.sources.splice(index, 1)
}

// Workspace refreshes often. Only a changed physical or purchase fact invalidates a scan.
const scope = computed(() => JSON.stringify([props.bag.deliveryId, props.bag.purchaseRevision,
  figure.value?.revision, lines.value.map(line => line.current?.revision)]))
// Adding another donor must not invalidate a previously confirmed bin.
watch(() => props.sources, (current, previous) => {
  for (const position of Object.keys(sourceCodes.value)) {
    const changed = (rows: Source[]) => JSON.stringify(rows.find(s => s.positionId === position))
    if (changed(current) !== changed(previous)) delete sourceCodes.value[position]
  }
})
watch(scope, () => {
  sourceCodes.value = {}
  destinationCode.value = ''
  revised.value = false
})
watch(() => draft.value.locationId, () => { destinationCode.value = '' })
const binFacts = computed(() => JSON.stringify([destination.value?.code, room.value?.archived,
  room.value?.physicalQuantity, room.value?.capacity, lock.snapshot.value?.policy.version, lock.row.value?.version]))
watch(binFacts, () => { verified.value = false })
watch([draft, sourceCodes, destinationCode, revised], () => { verified.value = false }, { deep: true, flush: 'sync' })

const review = computed(() => {
  const replacements: Replacement[] = []
  const used = new Set<string>()
  if (changed.value.some(change => !change.compatible)) return 'Restore the original catalog identity to finish this bag.'
  if (changed.value.length && !revised.value) return 'Review and confirm the revised catalog entries.'
  for (const line of lines.value) {
    const found = count(line.choice.found), untracked = count(line.choice.untracked)
    if (!line.current || !Number.isInteger(line.remaining)) return 'Enter whole piece counts.'
    if (found > line.unchecked) return 'Only unchecked pieces can be found during recheck.'
    if (line.remaining !== 0) return 'Account for exactly the required quantity of each part.'
    const sources: Replacement['sources'] = []
    for (const { entry, source } of line.selected) {
      const quantity = count(entry.quantity)
      if (!source || used.has(entry.positionId)) return 'Remove the unavailable stock choice and check this piece again.'
      if (quantity < 1 || quantity > source.freeQuantity) return 'Choose a positive quantity within the available stock.'
      if (!sameLabel(sourceCodes.value[source.positionId]?.trim() ?? '', source.locationCode)) return 'Confirm each source bin code.'
      used.add(entry.positionId)
      sources.push({ quantity, positionId: source.positionId, purchaseId: source.purchaseId,
        expectedRevision: source.purchaseRevision, confirmedLocationCode: source.locationCode })
    }
    if (props.bag.stockNotes?.grade === 'New: Never Assembled' && (untracked || sources.length))
      return 'The recorded Never Assembled grade does not allow replacement pieces.'
    replacements.push({ catalogId: line.current.id, catalogRevision: line.current.revision, found, untracked, sources })
  }
  if (!destination.value || !bins.isActive(draft.value.locationId)) return 'Choose an active destination bin.'
  if (!lock.allowed.value) return 'Check the destination bin lock.'
  if (exceedsCapacity(room.value, net.value)) return 'Choose a bin with room for the figure.'
  if (!sameLabel(destinationCode.value.trim(), destination.value.code)) return 'Confirm the destination bin code.'
  return replacements
})

function finish() {
  const result = review.value, bin = destination.value, current = figure.value
  if (!verified.value || props.disabled || !bin || !current || typeof result === 'string') return
  verified.value = false
  emit('finish', {
    commandId: crypto.randomUUID(), purchaseId: props.bag.purchaseId, expectedRevision: props.bag.purchaseRevision,
    deliveryId: props.bag.deliveryId, catalogId: current.id, catalogRevision: current.revision,
    locationId: bin.id, confirmedLocationCode: bin.code, verified: true, replacements: result
  })
}
</script>

<template>
  <fieldset class="repair" :disabled="disabled" :aria-label="'Repair ' + bag.reference">
    <small>Choices stay in this browser. Stock remains available until you complete the repair. Only tracked pieces transfer cost.</small>
    <p v-if="storageMessage" role="alert" class="problem">{{ storageMessage }}</p>
    <div v-if="changed.length" class="revisions">
      <strong>Catalog changes since inspection</strong>
      <p v-for="{ item, current, compatible } in changed" :key="item.id">
        {{ item.itemNumber }} · {{ item.name }} · Revision {{ item.revision }} →
        {{ current ? current.name + ' · Revision ' + current.revision : 'Unavailable' }}
        <strong v-if="!compatible" class="problem">Identity changed or unavailable</strong>
      </p>
      <label v-if="changed.every(change => change.compatible)" class="check">
        <input v-model="revised" type="checkbox"> I checked the revised catalog entries against this figure and its pieces.
      </label>
    </div>
    <div v-for="line in lines" :key="line.item.id" class="line" role="group"
      :aria-label="'Replace ' + line.item.itemNumber + ' · ' + line.item.name">
      <div class="identity">
        <FigureThumbnail v-if="line.current && sameIdentity(line.item, line.current)" :workspace-id="workspaceId"
          :item="line.current" @failure="emit('failure', $event)" />
        <div>
          <strong>{{ line.piece.check.required }} × {{ line.item.itemNumber }} · {{ line.item.name }}</strong>
          <small>{{ [line.item.variant, 'Color ID ' + line.item.colorId, line.item.condition, sourceLabel(line.item), 'Revision ' + line.item.revision].filter(Boolean).join(' · ') }}</small>
          <small v-if="line.piece.alternate">Alternate for {{ line.piece.part.itemNumber }} · {{ line.piece.part.name }}</small>
          <small>{{ line.piece.check.present }} present · {{ line.piece.check.missing }} missing · {{ line.piece.check.damaged }} damaged ·
            {{ line.piece.check.wrong }} wrong · {{ line.unchecked }} unchecked</small>
        </div>
      </div>
      <template v-if="line.piece.check.present < line.piece.check.required">
        <div class="counts">
          <label v-if="line.unchecked">Found during recheck
            <input v-model="line.choice.found" inputmode="numeric" autocomplete="off" maxlength="3" :placeholder="'Up to ' + line.unchecked">
          </label>
          <label>Untracked spares
            <input v-model="line.choice.untracked" inputmode="numeric" autocomplete="off" maxlength="3" placeholder="0">
          </label>
        </div>
        <div v-for="({ entry, source }, index) in line.selected" :key="entry.positionId" class="donor">
          <template v-if="source">
            <strong>{{ source.locationCode }} · {{ source.purchaseReference }} · {{ source.freeQuantity }} free</strong>
            <small>Receipt {{ source.reference }}</small>
            <div class="counts">
              <label>Tracked quantity<input v-model="entry.quantity" inputmode="numeric" autocomplete="off" maxlength="3"></label>
              <label>Confirm source bin {{ source.locationCode }}
                <input v-model="sourceCodes[source.positionId]" maxlength="48" autocomplete="off" spellcheck="false" placeholder="Scan or type code">
              </label>
            </div>
            <small v-if="sourceCodes[source.positionId] && !sameLabel(sourceCodes[source.positionId].trim(), source.locationCode)" class="problem">Source code does not match.</small>
          </template>
          <p v-else class="problem">This stock position is no longer available. Choose a different source.</p>
          <button type="button" @click="removeTracked(line.choice, index)">Remove stock choice</button>
        </div>
        <label v-if="line.available.length">Add tracked stock
          <select :disabled="!(line.remaining > 0)" @change="addTracked($event, line)">
            <option value="">Choose a source bin</option>
            <option v-for="source in line.available" :key="source.positionId" :value="source.positionId">
              {{ source.locationCode }} · {{ source.freeQuantity }} free · {{ source.purchaseReference }} · {{ source.reference }} · {{ source.positionId.slice(0, 8) }}
            </option>
          </select>
        </label>
        <small v-else-if="!line.selected.length">No free matching stock in {{ bag.currency }}.</small>
        <p role="status" :class="{ problem: line.remaining !== 0 }">
          {{ !Number.isInteger(line.remaining) ? 'Enter whole piece counts.' : line.remaining > 0 ? line.remaining + ' still needed' :
            line.remaining < 0 ? -line.remaining + ' too many' : 'All pieces accounted for' }}
        </p>
      </template>
    </div>
    <div class="counts">
      <label>Destination bin
        <select v-model="draft.locationId">
          <option value="">Choose an active bin</option>
          <option v-for="bin in bins.destinations.value" :key="bin.id" :value="bin.id">{{ bin.code }} · {{ bin.name }}{{ lock.suffix(bin.id) }}</option>
        </select>
      </label>
      <label>Confirm destination bin
        <input v-model="destinationCode" maxlength="48" :disabled="!destination" autocomplete="off" spellcheck="false" placeholder="Scan or type code">
      </label>
    </div>
    <small v-if="draft.locationId && !destination" class="problem">That bin is no longer available. Choose an active bin.</small>
    <small v-if="destination">{{ capacityPreview(room, net) }}</small>
    <small v-if="lock.description.value">{{ lock.description.value }}</small>
    <p v-if="lock.error.value" role="alert" class="problem">{{ lock.error.value }}
      <button type="button" @click="lock.refresh()">Retry bin locks</button>
    </p>
    <label class="check"><input v-model="verified" type="checkbox" :disabled="typeof review === 'string'">
      I verified the complete figure, replacements, grade, notes and destination bin.
    </label>
    <p v-if="typeof review === 'string'" class="problem" role="status">{{ review }}</p>
    <button type="button" class="primary" :disabled="!verified || typeof review === 'string'" @click="finish">Complete repair</button>
  </fieldset>
</template>

<style scoped>
.repair,.line,.donor,.revisions,label{display:grid;gap:.55rem;min-width:0;overflow-wrap:anywhere}
.repair{border:0;margin:0;padding:0}
.line,.donor,.revisions{padding:.55rem;border:1px solid var(--line);border-radius:.35rem}
.revisions,.donor{background:var(--soft)}
.identity,.check{display:flex;gap:.5rem;align-items:center}
.identity{flex-wrap:wrap}.identity>div{flex:1;min-width:min(100%,8rem)}
small{display:block;color:var(--muted)}
.problem{color:#843119}
.counts{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,10rem),1fr));gap:.6rem;align-items:end}
label{gap:.2rem;font-weight:600;font-size:.875rem}
.check{gap:.5rem}.check input{width:1.1rem;height:1.1rem;min-height:0;flex:none;margin:0}
button{justify-self:start;max-width:100%;white-space:normal}
</style>
