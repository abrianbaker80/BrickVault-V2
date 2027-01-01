<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import type { FinishedOwnershipCommand, FinishedOwnershipHistory, readFinishedComparison, StockPage, TransferControls } from './api'
import { contentKey, recordedContents, type Presence } from './setContents'
import { useBinRegistry } from './useBinRegistry'
import { money } from './receiving'

type Comparison = Awaited<ReturnType<typeof readFinishedComparison>>
type Position = NonNullable<StockPage['finished']>['rows'][number]
const props = defineProps<{ comparison?: Comparison; position: Position; controls: TransferControls; ownership: FinishedOwnershipHistory }>()
const emit = defineEmits<{ refresh: [] }>()
const active = computed(() => props.ownership.rows[0]?.command.action === 'bind' ? props.ownership.rows[0] : undefined)
const action = computed(() => active.value ? 'retire' : 'bind')
const changedDescription = computed(() => !!active.value && active.value.command.inventoryId === props.comparison?.inventoryId &&
  !!props.comparison?.lot && active.value.command.description !== props.comparison.lot.description)
const kinds: Record<string, string> = { minifigure: 'MINIFIG', 'original-box': 'ORIGINAL_BOX' }
const witness = computed(() => {
  const c = props.comparison, lot = c?.lot, sweep = c?.attempt, current = active.value
  if (!c || !lot || sweep?.status !== 'complete' || props.ownership.positionId !== c.positionId ||
      lot.quantity !== 1 || c.currency !== 'USD' || !lot.unitPrice || !/^\d+(\.\d+)?$/.test(lot.unitPrice)) return
  const [whole, fraction = ''] = lot.unitPrice.split('.')
  if (/[^0]/.test(fraction.slice(2)) || BigInt(whole + fraction.slice(0, 2).padEnd(2, '0')) !== BigInt(c.unitPriceMinor)) return
  const item = props.position.catalog
  if (item.variant || lot.itemNumber !== item.itemNumber || lot.itemType.toUpperCase() !== (kinds[item.itemType] ?? item.itemType.toUpperCase()) ||
      (lot.condition === 'N' ? 'new' : 'used') !== item.condition ||
      (lot.completeness === 'C' ? 'complete' : lot.completeness === 'B' ? 'incomplete' : lot.completeness === null ? 'not-applicable' : '') !== item.completeness ||
      !(item.colorState === 'known' && item.colorId === lot.colorId ||
        item.colorState === 'not-applicable' && item.itemType === 'set' && lot.colorId === 0)) return
  const live = c.owners.filter(row => !row.retiredAt)
  if (c.owners.some(row => row.offerId !== c.offerId)) return
  const allowed = new Set<Comparison['issues'][number]>(['set_contents_unverified', 'description_review_required'])
  if (current) {
    if (changedDescription.value || current.command.inventoryId !== c.inventoryId || current.command.offerId !== c.offerId ||
        current.command.expectedDraftVersion !== c.draftVersion || current.command.currency !== c.currency ||
        current.command.unitPriceMinor !== c.unitPriceMinor || current.command.catalogId !== c.catalogId ||
        current.command.catalogRevision !== c.catalogRevision || contentKey(current.command.setContents) !== contentKey(c.setContents) ||
        lot.scope !== 'S' || lot.stockRoomId !== 'A' || live.length !== 1 ||
        Date.parse(sweep.startedAt) <= Date.parse(current.recordedAt)) return
    allowed.add('stockroom_only')
    allowed.add('lot_already_bound')
  } else if (lot.scope !== 'Y' || live.length) return
  if (c.issues.some(issue => !allowed.has(issue))) return
  return JSON.stringify([props.ownership.ownershipVersion, c.offerId, c.positionId, c.locationId, c.catalogId,
    c.stockRevision, c.inspectionVersion, c.draftVersion, c.catalogRevision, c.setContents, c.currency, c.unitPriceMinor,
    c.inventoryId, sweep.id, lot, c.owners, c.issues, action.value])
})
const review = shallowRef<{ witness: string; action: 'bind' | 'retire'; description: string; inventoryId: string }>()
const code = ref(''), reason = ref(''), box = ref<Presence>(''), instructions = ref<Presence>('')
const terms = ref(false), physical = ref(false), saving = ref(false), rejected = ref(false), input = ref<HTMLInputElement>()
const bins = useBinRegistry(() => [code.value.trim()])
const set = computed(() => props.position.catalog.itemType === 'set')
const entered = computed(() => recordedContents(box.value, instructions.value))
const bin = computed(() => bins.rows.value.get(props.position.locationId)?.location)
const canConfirm = computed(() => !!review.value && !!witness.value && review.value.witness === witness.value &&
  props.controls.enabled && !props.controls.pending && !saving.value && !rejected.value &&
  (!set.value || !!entered.value && contentKey(entered.value) === contentKey(props.position.setContents)) &&
  terms.value && physical.value && bins.confirmed.value && bins.matches(bin.value, code.value.trim()) &&
  !bins.pending(code.value.trim()) && !!reason.value.trim() && !/\p{Cc}/u.test(reason.value))
watch([box, instructions, reason, code], () => { physical.value = false }, { flush: 'sync' })
async function start() {
  if (!witness.value || !props.comparison?.lot) return
  review.value = { witness: witness.value, action: action.value, description: props.comparison.lot.description,
    inventoryId: props.comparison.inventoryId }
  code.value = reason.value = box.value = instructions.value = ''
  terms.value = physical.value = rejected.value = false
  await nextTick()
  input.value?.focus()
}
async function submit() {
  const c = props.comparison, r = review.value
  if (!r || !c?.attempt || !canConfirm.value) return
  const body: FinishedOwnershipCommand = { commandId: crypto.randomUUID(), positionId: c.positionId,
    expectedRevision: c.stockRevision, expectedInspectionVersion: c.inspectionVersion, expectedDraftVersion: c.draftVersion,
    expectedOwnershipVersion: props.ownership.ownershipVersion, action: r.action, inventoryId: c.inventoryId, offerId: c.offerId,
    sweepId: c.attempt.id, locationId: c.locationId, confirmedLocationCode: code.value.trim(),
    catalogId: c.catalogId, catalogRevision: c.catalogRevision, ...(set.value ? { setContents: entered.value } : {}),
    currency: c.currency, unitPriceMinor: c.unitPriceMinor, description: r.description, reason: reason.value.trim(), confirmed: true }
  saving.value = true
  try {
    const receipt = await props.controls.dispatch({ kind: 'finished-ownership', workspaceId: props.controls.workspaceId, body })
    if (receipt || props.controls.pending) review.value = undefined
    else rejected.value = true
  } finally { saving.value = false }
}
</script>

<template>
  <section v-if="review || witness || changedDescription" aria-label="Listing ownership decision">
    <p v-if="changedDescription" role="status">The current listing description differs from the recorded link. Review the changed terms before retiring it.</p>
    <button v-if="!review && witness" type="button" :disabled="!controls.enabled || controls.pending" @click="start">
      {{ action === 'bind' ? 'Review listing link' : 'Review link retirement' }}
    </button>
    <form v-if="review" @submit.prevent="submit">
      <h4>{{ review.action === 'bind' ? 'Link this physical unit' : 'Retire the listing link' }}</h4>
      <p>Simulator inventory {{ review.inventoryId }} · {{ position.catalog.itemNumber }} ·
        {{ money(position.draft!.unitPriceMinor, position.draft!.currency) }} · {{ position.binCode }}</p>
      <p class="description">Buyer-visible description · {{ review.description || 'None recorded' }}</p>
      <fieldset :disabled="saving || controls.pending || rejected">
        <label>Confirm ownership bin label<input ref="input" v-model="code" maxlength="48" required autocomplete="off" /></label>
        <template v-if="set">
          <label>Original box with this unit<select v-model="box" required><option value="" disabled>Choose</option><option value="yes">Included</option><option value="no">Absent</option></select></label>
          <label>Printed instructions with this unit<select v-model="instructions" required><option value="" disabled>Choose</option><option value="yes">Included</option><option value="no">Absent</option></select></label>
          <p v-if="entered && contentKey(entered) !== contentKey(position.setContents)" role="status">The inspected contents differ from this draft.</p>
        </template>
        <label>Ownership reason<input v-model="reason" maxlength="240" required /></label>
        <label><input v-model="terms" type="checkbox" required /> I verified the exact listing description and terms</label>
        <label><input v-model="physical" type="checkbox" required /> I inspected this physical unit and its bin</label>
      </fieldset>
      <p v-if="rejected || (comparison && witness !== review.witness)" role="alert">The evidence changed. Cancel and review the current listing again.</p>
      <div><button type="button" :disabled="saving" @click="review = undefined">Cancel ownership review</button>
        <button type="submit" :disabled="!canConfirm">{{ review.action === 'bind' ? 'Confirm listing link' : 'Confirm link retirement' }}</button></div>
    </form>
  </section>
</template>
<style scoped>
form, fieldset { display: grid; gap: .5rem; min-width: 0 }
label > :is(input:not([type=checkbox]),select) { display: block; max-width: 100% }
h4, p { margin: 0 }
.description { white-space: pre-wrap; unicode-bidi: isolate }
</style>
