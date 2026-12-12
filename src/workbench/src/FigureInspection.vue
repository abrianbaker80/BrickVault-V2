<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { Catalog } from './api'
import { sourceLabel } from './catalogVisuals'
import FigureThumbnail from './FigureThumbnail.vue'
import { checkPiece, emptyCounts, isInspectionPart, observations, summarizePieces, unchecked, type PieceCheck } from './figureInspection'

const props = defineProps<{
  workspaceId: string; figure: Catalog; catalog: Catalog[]; disabled: boolean; modelValue: PieceCheck[]
}>()
const emit = defineEmits<{ 'update:modelValue': [PieceCheck[]]; failure: [unknown] }>()
const totals = computed(() => summarizePieces(props.modelValue))
const parts = computed(() => new Map(props.catalog.filter(item => isInspectionPart(item, props.figure)).map(item => [item.id, item])))
const lines = computed(() => props.modelValue.map(row => {
  const original = parts.value.get(row.catalogId)
  const piece = row.alternateId ? parts.value.get(row.alternateId) : original
  const stale = !piece || !original || original.revision !== row.catalogRevision ||
    (row.alternateId !== null && piece.revision !== row.alternateRevision)
  return { row, original, piece, stale, remaining: unchecked(row) }
}))

function describe(item: Catalog) {
  return [item.variant, 'Color ID ' + item.colorId, item.condition, item.completeness, sourceLabel(item)].filter(Boolean).join(' · ')
}

const editing = ref(false)
const alternateFor = ref('')
const alternate = computed(() => lines.value.find(line => line.row.catalogId === alternateFor.value))
const search = ref<HTMLInputElement>()
const query = ref('')
const limit = ref(8)
const matches = computed(() => {
  const text = query.value.trim().toUpperCase()
  if (!text) return []
  const terms = text.split(/\s+/)
  const selected = new Set(props.modelValue.flatMap(row => [row.catalogId, row.alternateId]))
  return [...parts.value.values()].filter(item => {
    if (selected.has(item.id)) return false
    const description = [item.itemNumber, item.name, describe(item)].join(' ').toUpperCase()
    return terms.every(term => description.includes(term))
  }).sort((a, b) => Number(b.itemNumber.toUpperCase() === text) - Number(a.itemNumber.toUpperCase() === text) ||
    a.itemNumber.localeCompare(b.itemNumber) || a.name.localeCompare(b.name))
})

watch(query, () => { limit.value = 8 })
watch(alternate, current => {
  if (alternateFor.value && (!current || current.stale)) startSearch()
})
watch([() => props.workspaceId, () => props.figure.id, () => props.figure.revision], () => {
  editing.value = false
  startSearch()
})

function startSearch(row?: PieceCheck) {
  alternateFor.value = row?.catalogId ?? ''
  query.value = ''
  if (row) void nextTick(() => search.value?.focus())
}
function replace(row: PieceCheck, value?: PieceCheck) {
  if (props.disabled) return
  emit('update:modelValue', props.modelValue.flatMap(current => current !== row ? [current] : value ? [value] : []))
}
function choose(item: Catalog) {
  if (props.disabled || !matches.value.includes(item)) return
  if (alternateFor.value) {
    if (!alternate.value || alternate.value.stale) return
    const row = alternate.value.row
    replace(row, { ...row, ...emptyCounts, alternateId: item.id, alternateRevision: item.revision })
  } else {
    if (props.modelValue.length >= 64) return
    emit('update:modelValue', [...props.modelValue, {
      catalogId: item.id, catalogRevision: item.revision, required: 1, ...emptyCounts,
      alternateId: null, alternateRevision: null
    }])
  }
  startSearch()
  void nextTick(() => search.value?.focus())
}
function adjust(row: PieceCheck, amount: number) {
  const required = row.required + amount
  if (required >= 1 && required <= 100 && unchecked(row) + amount >= 0) replace(row, { ...row, required })
}
</script>

<template>
  <div class="inspection" role="group" aria-label="Verify pieces">
    <div class="summary">
      <FigureThumbnail :workspace-id="workspaceId" :item="figure" @failure="emit('failure', $event)" />
      <div class="description">
        <strong>{{ figure.itemNumber }} · {{ figure.name }}</strong>
        <p v-if="totals.required" role="status">
          {{ totals.present }} of {{ totals.required }} present · {{ totals.unchecked }} unchecked
          <strong v-if="totals.problems" class="problem"> · {{ totals.problems }} to replace</strong>
        </p>
        <small v-else>Build the list for one figure using its confirmed catalog parts.</small>
      </div>
      <button v-if="modelValue.length" type="button" :disabled="disabled" :aria-expanded="editing"
        @click="editing = !editing; startSearch()">{{ editing ? 'Done editing' : 'Edit list' }}</button>
    </div>
    <div v-if="modelValue.length < 64 || alternate" class="picker">
      <template v-if="alternate">
        <strong>Alternate for {{ alternate.original?.itemNumber }} · {{ alternate.original?.name }}</strong>
        <small>Confirming an alternate replaces all {{ alternate.row.required }} on this row and clears its checks.</small>
        <button type="button" :disabled="disabled" @click="startSearch()">Cancel alternate</button>
      </template>
      <label>{{ alternate ? 'Search for an alternate' : 'Add a required piece' }}
        <input ref="search" v-model="query" autocomplete="off" :disabled="disabled" placeholder="Part number, name or color ID"
          @keydown.enter.exact.prevent="!alternate && matches.length === 1 && choose(matches[0])">
      </label>
      <small v-if="query.trim() && !matches.length" role="status">No other matching {{ figure.condition === 'new' ? 'new ' : '' }}parts with a confirmed color. Check the catalog or edit the quantity of a listed piece.</small>
      <div v-if="matches.length" class="matches">
        <button v-for="part in matches.slice(0, limit)" :key="part.id" type="button" :disabled="disabled" @click="choose(part)">
          <strong>{{ alternate ? 'Confirm alternate' : 'Add' }} {{ part.itemNumber }}</strong> · {{ part.name }}
          <small>{{ describe(part) }}</small>
        </button>
        <button v-if="matches.length > limit" type="button" :disabled="disabled" @click="limit += 8">Show more parts</button>
      </div>
    </div>
    <small v-else>Maximum of 64 different required parts per figure.</small>
    <div v-for="{ row, original, piece, stale, remaining } in lines" :key="row.catalogId" class="piece"
      role="group" :aria-label="'Inspect ' + (piece?.itemNumber ?? row.catalogId) + ' · ' + (piece?.name ?? 'Review catalog')">
      <div class="identity">
        <FigureThumbnail v-if="piece && !stale" :workspace-id="workspaceId" :item="piece" @failure="emit('failure', $event)" />
        <div class="description">
          <strong>{{ row.required }} × {{ piece ? piece.itemNumber + ' · ' + piece.name : 'Unavailable part' }}</strong>
          <small v-if="piece">{{ describe(piece) }} · Revision {{ piece.revision }}</small>
          <small v-if="row.alternateId">Alternate for {{ original?.itemNumber ?? row.catalogId }} · {{ original?.name }}</small>
          <small v-if="stale && row.alternateId && original">{{ describe(original) }} · Revision {{ original.revision }}</small>
          <small v-if="row.required > 1">{{ remaining }} unchecked</small>
        </div>
      </div>
      <div v-if="stale" class="problem" role="alert">
        <p>Catalog changed since revision {{ row.catalogRevision }}<template v-if="row.alternateId"> (alternate revision {{ row.alternateRevision }})</template>. Review the current part and check the pieces again.</p>
        <button v-if="original && piece" type="button" :disabled="disabled" @click="replace(row, { ...row, ...emptyCounts,
          catalogRevision: original.revision, alternateRevision: row.alternateId ? piece.revision : null })">Use current revision and clear checks</button>
        <p v-else>Use Edit list to remove the unavailable part or alternate.</p>
      </div>
      <div v-else class="checks">
        <button v-for="(label, kind) in observations" :key="kind" type="button"
          :disabled="disabled || (row.required > 1 && remaining === 0)" :aria-pressed="row.required === 1 ? row[kind] === 1 : undefined"
          :class="{ marked: row[kind], issue: kind !== 'present' }" @click="replace(row, checkPiece(row, kind))">
          {{ label }}<span v-if="row.required > 1"> · {{ row[kind] }}</span>
        </button>
      </div>
      <div v-if="row.required > 1 && !stale" class="tools">
        <button v-if="remaining > 1" type="button" :disabled="disabled"
          @click="replace(row, { ...row, present: row.present + remaining })">Mark {{ remaining }} remaining present</button>
        <template v-for="(label, kind) in observations" :key="kind">
          <button v-if="row[kind]" type="button" :disabled="disabled"
            @click="replace(row, { ...row, [kind]: row[kind] - 1 })">Undo one {{ label.toLowerCase() }}</button>
        </template>
      </div>
      <div v-if="editing" class="tools edit">
        <button type="button" :disabled="disabled || row.required === 1 || !remaining" aria-label="Decrease required quantity" @click="adjust(row, -1)">−</button>
        <strong>{{ row.required }} required</strong>
        <button type="button" :disabled="disabled || row.required >= 100" aria-label="Increase required quantity" @click="adjust(row, 1)">+</button>
        <button v-if="original && !stale" type="button" :disabled="disabled" @click="startSearch(row)">Choose alternate</button>
        <button v-if="row.alternateId" type="button" :disabled="disabled" @click="startSearch(); replace(row, {
          ...row, ...emptyCounts, alternateId: null, alternateRevision: null })">Remove alternate and clear checks</button>
        <button type="button" :disabled="disabled" @click="startSearch(); replace(row)">Remove piece</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.inspection,.picker,.picker label,.matches,.piece{display:grid;gap:.5rem;min-width:0;overflow-wrap:anywhere}
.summary,.identity,.checks,.tools{display:flex;flex-wrap:wrap;align-items:center;gap:.4rem}
.description{flex:1;min-width:min(100%,8rem)}
.summary{border-radius:.4rem;background:var(--soft);padding:.5rem}
small{color:var(--muted);display:block}
.picker label{gap:.2rem;font-size:.875rem;font-weight:600}
.picker>button{justify-self:start}
.matches{max-height:13rem;overflow:auto;padding:.35rem}
.matches button{text-align:left}
.piece{border:1px solid var(--line);border-radius:.4rem;padding:.55rem}
button{min-width:0;max-width:100%;padding:.45rem .6rem;white-space:normal;overflow-wrap:anywhere}
.checks button{flex:1 1 5rem}
.checks button.marked{background:#eaf5ed;border-color:#286448;color:#173d2b;opacity:1}
.checks button.marked.issue{background:#fff1cf;border-color:#9b7619;color:#624809}
.problem{color:#843119}
.tools{font-size:.85rem}.edit{border-top:1px solid var(--line);padding-top:.45rem}
.edit button[aria-label]{min-width:2.15rem}
</style>
