<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import type { components } from './schema'
import { time } from './presentation'

type Page = components['schemas']['OpeningPickPage']
type Source = Page['sources'][number]
type PickEvent = Page['events'][number]
type Command = Omit<components['schemas']['OpeningPickCommand'], 'commandId'>
type ParcelCommand = Omit<components['schemas']['OpeningPackCommand'], 'commandId'>
type Target =
  | { action: 'pick'; pick?: undefined; pack?: undefined }
  | { action: 'inspect-return' | 'pack'; pick: PickEvent; pack?: undefined }
  | { action: 'unpack'; pick: PickEvent; pack: PickEvent }
type PickBalance = { pick: PickEvent; packs: PickEvent[]; packed: number; returned: number }

const titles = { pick: 'Pick units', 'inspect-return': 'Inspect return', pack: 'Pack units', unpack: 'Inspect and unpack' }
const submit = { pick: 'Confirm pick', 'inspect-return': 'Confirm return', pack: 'Confirm pack', unpack: 'Confirm unpack' }
const history = { pick: 'Picked', 'inspect-return': 'Inspected and returned', pack: 'Packed', unpack: 'Inspected and unpacked' }

const props = defineProps<{ page: Page; disabled: boolean }>()
const emit = defineEmits<{ confirm: [Command]; parcel: [ParcelCommand] }>()
const selected = shallowRef<Target & { source: Source; trigger: HTMLButtonElement }>()
const firstInputs = ref<HTMLInputElement[]>([])
const message = ref('')
const destination = ref('')
const parcelAction = computed(() => selected.value?.action === 'pack' || selected.value?.action === 'unpack')
const limit = computed(() => Math.min(1_000_000, selected.value?.pack?.remainingInParcel ??
  selected.value?.pick?.remainingInTote ?? selected.value?.source.pickable ?? 0))

function allocation(row: Source | PickEvent) {
  return row.claimId + '.' + row.positionId
}
const pickBalances = computed(() => {
  const onHand = new Set(props.page.parcels.filter(p => !p.handoffId && p.quantity > 0).map(p => p.id))
  const active = new Map<string, PickEvent[]>()
  const groups = new Map<string, PickBalance[]>()
  // Shipped parcels retain their original manifest. Only on-hand packs may be unpacked.
  for (const pack of props.page.events) {
    if (pack.action !== 'pack' || !pack.parcelId || !onHand.has(pack.parcelId) || !pack.pickId) continue
    if (pack.remainingInParcel > 0) {
      const contents = active.get(pack.pickId) ?? []
      contents.push(pack)
      active.set(pack.pickId, contents)
    }
  }
  for (const event of props.page.events) {
    if (event.action !== 'pick') continue
    const key = allocation(event)
    const packs = active.get(event.id) ?? []
    const packed = packs.reduce((count, pack) => count + pack.remainingInParcel, 0)
    const group = groups.get(key) ?? []
    group.push({ pick: event, packs, packed, returned: event.quantity - event.remainingInTote - packed - event.shipped })
    groups.set(key, group)
  }
  return groups
})
const destinations = computed(() => props.page.parcels.filter(p => !p.handoffId && p.toteCode === selected.value?.pick?.toteCode))

// A refresh must never carry the operator's observations into a new order or version.
watch([() => props.page, () => props.disabled], () => {
  selected.value = undefined
}, { deep: true, flush: 'sync' })

function open(event: MouseEvent, source: Source, target: Target) {
  if (props.disabled || selected.value || !props.page.orderRevision) return
  if (target.action === 'pick' && source.countShortageOpen) return
  if ((target.action === 'pick' || target.action === 'pack') && source.status !== 'ready') return
  if (!(target.pack?.remainingInParcel ?? target.pick?.remainingInTote ?? source.pickable)) return
  selected.value = { ...target, source, trigger: event.currentTarget as HTMLButtonElement }
  destination.value = ''
  message.value = ''
  nextTick(() => firstInputs.value[0]?.focus())
}
function cancel() {
  const button = selected.value?.trigger
  selected.value = undefined
  nextTick(() => button?.focus())
}
function confirm(event: Event, source: Source) {
  const { page, disabled } = props
  if (disabled || !page.orderRevision || selected.value?.source !== source || !page.sources.includes(source)) return
  const { action, pick, pack } = selected.value
  if (action === 'pick' && source.countShortageOpen) return
  if ((action === 'pick' || action === 'pack') && source.status !== 'ready') return
  if (pick && !pickBalances.value.get(allocation(source))?.some(row =>
    row.pick === pick && (!pack || row.packs.includes(pack)))) return

  const form = event.currentTarget as HTMLFormElement
  const data = new FormData(form)
  function invalid(field: string, reason: string) {
    message.value = reason
    const control = form.elements.namedItem(field)
    if (control instanceof HTMLElement) control.focus()
  }
  const binCode = String(data.get('binCode') ?? '')
  const confirmedOrder = String(data.get('confirmedOrder') ?? '')
  const toteCode = String(data.get('toteCode') ?? '')
  const itemNumber = String(data.get('itemNumber') ?? '')
  const color = String(data.get('colorId') ?? '')
  const condition = data.get('condition')
  const quantity = Number(data.get('quantity'))
  if (parcelAction.value) {
    if (!confirmedOrder || confirmedOrder !== page.remoteOrder)
      return invalid('confirmedOrder', 'The entered order number differs from this order.')
  } else if (binCode !== source.binCode) return invalid('binCode', 'Scan or enter the original bin for this item.')
  if (!toteCode || toteCode !== toteCode.trim() || /\p{Cc}/u.test(toteCode))
    return invalid('toteCode', 'Enter a tote code without outer spaces or control characters.')
  if (pick && toteCode !== pick.toteCode) return invalid('toteCode', 'The tote differs from the original pick.')
  if (itemNumber !== source.itemNumber) return invalid('itemNumber', 'The item number differs from the reserved item.')
  if (color !== String(source.colorId)) return invalid('colorId', 'The color ID differs from the reserved item.')
  if (condition !== source.condition) return invalid('condition', 'The condition differs from the reserved item.')
  if (!Number.isInteger(quantity) || quantity < 1 || quantity > limit.value)
    return invalid('quantity', 'Enter a whole quantity within the available balance.')

  const fields = {
    runId: page.runId, orderId: page.orderId, expectedOrderRevision: page.orderRevision, expectedVersion: page.version,
    claimId: source.claimId, positionId: source.positionId, toteCode, itemNumber, colorId: Number(color), condition, quantity,
  }
  if (action === 'pack' || action === 'unpack') {
    const parcelLabel = String(data.get('parcelLabel') ?? '')
    if (!parcelLabel || parcelLabel !== parcelLabel.trim() || /\p{Cc}/u.test(parcelLabel))
      return invalid('parcelLabel', 'Enter a parcel label without outer spaces or control characters.')
    let parcelId: string | null = null
    if (action === 'pack' && destination.value === 'new') {
      if (page.parcels.some(parcel => parcel.label.toUpperCase() === parcelLabel.toUpperCase()))
        return invalid('parcelLabel', 'That label already exists. Select its parcel or use a new label.')
    } else {
      const parcel = destinations.value.find(p => p.id === (pack ? pack.parcelId : destination.value))
      if (!parcel || parcel.label !== parcelLabel)
        return invalid('parcelLabel', 'The scanned label differs from the selected parcel.')
      parcelId = parcel.id
    }
    selected.value = undefined
    emit('parcel', { ...fields, action, confirmedOrder, pickId: pick.id, packId: pack?.id ?? null, parcelId, parcelLabel })
    return
  }
  selected.value = undefined
  emit('confirm', { ...fields, action, binCode, pickId: pick?.id ?? null })
}
</script>

<template>
  <section class="panel opening" aria-label="Opening stock">
    <header class="panel-head"><h2>Opening stock</h2><span>Sealed rehearsal</span></header>
    <p class="note">Pieces stay reserved until carrier handoff. Inspected returns remain unavailable for sale.</p>
    <div v-if="page.parcels.length" class="parcels" role="group" aria-label="Opening parcels">
      <p v-for="parcel in page.parcels" :key="parcel.id">
        <strong>Parcel {{ parcel.label }}</strong> · Tote {{ parcel.toteCode }} ·
        <template v-if="parcel.handoffId">{{ parcel.quantity }} shipped
          <time v-if="parcel.handedOffAt" :datetime="parcel.handedOffAt"> · {{ time(parcel.handedOffAt) }}</time>
        </template>
        <template v-else>{{ parcel.quantity }} packed<span v-if="!parcel.quantity"> · Empty</span></template>
      </p>
    </div>
    <article v-for="source in page.sources" :key="allocation(source)">
      <div class="row">
        <div>
          <h3>Bin {{ source.binCode }} · Item {{ source.itemNumber }} · Color {{ source.colorId }} · {{ source.condition === 'N' ? 'New' : 'Used' }}</h3>
          <p>{{ source.reserved }} reserved · <strong>{{ source.pickable }} available to pick</strong> · {{ source.inTote }} in tote · {{ source.packed }} packed<span v-if="source.shipped"> · {{ source.shipped }} shipped</span> · ${{ source.unitCostUsd }} per piece</p>
        </div>
        <button v-if="source.status === 'ready' && !source.countShortageOpen && page.orderRevision && source.pickable" type="button"
          :disabled="disabled || !!selected" @click="open($event, source, { action: 'pick' })">Pick units</button>
      </div>
      <p v-if="source.countShortageOpen" class="warning">
        <strong>Count shortage</strong> · New picks from this position are paused. Check the count in Inventory.
      </p>
      <p v-if="source.reserved && page.shipmentAction === 'opening-dispatch-review'" class="warning">
        Leave the remaining pieces reserved. Review the shipment in Documents and shipping before continuing.
      </p>
      <p v-else-if="source.reserved && (source.status === 'review' || !page.orderRevision)" class="warning">
        Picking and packing paused. Review the order and its reservation.
        <span v-if="source.packed">Inspect and unpack into the original tote before returning pieces to the bin.</span>
      </p>
      <div class="pick" v-for="{ pick, packs, packed, returned } in pickBalances.get(allocation(source))" :key="pick.id">
        <div class="row">
          <p><strong>Tote {{ pick.toteCode }}</strong> · Pick {{ pick.version }} · {{ pick.remainingInTote }} of {{ pick.quantity }} still in tote
            <span v-if="packed"> · {{ packed }} packed</span><span v-if="pick.shipped"> · {{ pick.shipped }} shipped</span><span v-if="returned"> · {{ returned }} returned</span>
          </p>
          <div v-if="pick.remainingInTote > 0 && page.orderRevision" class="actions">
            <button v-if="source.status === 'ready'" type="button" :disabled="disabled || !!selected"
              @click="open($event, source, { action: 'pack', pick })">Pack units</button>
            <button type="button" :disabled="disabled || !!selected"
              @click="open($event, source, { action: 'inspect-return', pick })">Inspect return</button>
          </div>
        </div>
        <div v-for="pack in packs" :key="pack.id" class="row pack">
          <p><strong>Parcel {{ pack.parcelLabel }}</strong> · Pack {{ pack.version }} · {{ pack.remainingInParcel }} of {{ pack.quantity }} still packed</p>
          <button v-if="page.orderRevision" type="button" :disabled="disabled || !!selected"
            @click="open($event, source, { action: 'unpack', pick, pack })">Inspect and unpack</button>
        </div>
      </div>
      <form v-if="selected?.source === source" autocomplete="off" :aria-label="titles[selected.action]"
        @submit.prevent="confirm($event, source)" @keydown.esc.prevent="cancel" @input="message = ''">
        <p v-if="selected.action === 'unpack'">Inspect up to <strong>{{ limit }}</strong> from parcel <strong>{{ selected.pack.parcelLabel }}</strong> for order {{ page.remoteOrder }}. Return them to tote <strong>{{ selected.pick.toteCode }}</strong> for pick {{ selected.pick.version }}.</p>
        <p v-else-if="selected.action === 'pack'">Pack up to <strong>{{ limit }}</strong> from tote <strong>{{ selected.pick.toteCode }}</strong> for order {{ page.remoteOrder }} · Pick {{ selected.pick.version }}. Verify the pieces and scan or enter the parcel label.</p>
        <p v-else-if="selected.pick">Inspect up to <strong>{{ limit }}</strong> from tote <strong>{{ selected.pick.toteCode }}</strong> for pick {{ selected.pick.version }} before returning them to bin <strong>{{ source.binCode }}</strong>.</p>
        <p v-else>Pick up to <strong>{{ limit }}</strong> from bin <strong>{{ source.binCode }}</strong>. Scan or enter the bin and tote codes.</p>
        <fieldset :disabled="disabled">
          <legend class="sr">Verify the pieces and location</legend>
          <label v-if="parcelAction">Confirm order number<input ref="firstInputs" name="confirmedOrder" inputmode="numeric" required maxlength="19"></label>
          <label v-else>Confirm original bin<input ref="firstInputs" name="binCode" required maxlength="48" spellcheck="false"></label>
          <label>Tote code<input name="toteCode" required maxlength="64" spellcheck="false"></label>
          <label>Confirm item number<input name="itemNumber" required maxlength="64" spellcheck="false"></label>
          <label>Confirm color ID<input name="colorId" inputmode="numeric" required maxlength="10"></label>
          <label>Confirm condition<select name="condition" required>
            <option value="">Choose condition</option><option value="N">New</option><option value="U">Used</option>
          </select></label>
          <label>Confirmed quantity<input name="quantity" type="number" min="1" :max="limit" step="1" required></label>
          <label v-if="selected.action === 'pack'">Destination parcel<select v-model="destination" required>
            <option value="">Choose parcel</option><option value="new">Create a new parcel</option>
            <option v-for="parcel in destinations" :key="parcel.id" :value="parcel.id">
              {{ parcel.label }} · {{ parcel.quantity ? parcel.quantity + ' packed' : 'Empty' }}
            </option>
          </select></label>
          <label v-if="parcelAction">Confirm parcel label<input :key="destination" name="parcelLabel" required maxlength="64" spellcheck="false"></label>
        </fieldset>
        <p v-if="message" class="warning" role="alert">{{ message }}</p>
        <div class="actions">
          <button type="submit" class="primary" :disabled="disabled">{{ submit[selected.action] }}</button>
          <button type="button" @click="cancel">Cancel</button>
        </div>
      </form>
    </article>
    <details v-if="page.events.length">
      <summary>Movement history ({{ page.events.length }})</summary>
      <ol>
        <li v-for="event in page.events" :key="event.id">
          {{ history[event.action] }} {{ event.quantity }}
          · {{ event.parcelLabel ? 'Origin bin' : 'Bin' }} {{ event.binCode }} · Tote {{ event.toteCode }}<span v-if="event.parcelLabel"> · Parcel {{ event.parcelLabel }}</span> · ${{ event.costUsd }} total cost
          · <time :datetime="event.recordedAt">{{ new Date(event.recordedAt).toLocaleString() }}</time>
        </li>
      </ol>
    </details>
  </section>
</template>

<style scoped>
.opening { overflow-wrap: anywhere; container-type: inline-size }
.panel-head span, .note { color: var(--muted); font-size: 13px }
.note { padding: 0 16px 14px }
.parcels { display: flex; flex-wrap: wrap; gap: 8px; padding: 0 16px 14px }
.parcels p { padding: 6px 10px; border-radius: 6px; background: var(--soft); font-size: 14px }
article, form { display: grid; gap: 12px; min-width: 0 }
article { border-top: 1px solid var(--line); padding: 14px 16px }
.row { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px }
h3 { margin: 0 0 5px; font-size: 1em }
.pick { display: grid; min-width: 0; gap: 8px; border-left: 3px solid var(--line); padding-left: 10px }
.pack { border-top: 1px solid var(--line); padding-top: 8px }
.warning { margin: 0 }
details { border-top: 1px solid var(--line); padding: 14px 16px }
summary { cursor: pointer; font-weight: 550 }
li { margin-top: 8px }
form { padding: 12px; background: var(--soft); border-radius: 6px }
fieldset { display: grid; grid-template-columns: repeat(3,minmax(0,1fr)); gap: 10px; min-width: 0; margin: 0; padding: 0; border: 0 }
label { display: grid; gap: 4px; min-width: 0; font-weight: 550 }
.actions { flex-wrap: wrap }
@container (max-width: 660px) { fieldset { grid-template-columns: repeat(2,minmax(0,1fr)) } }
@container (max-width: 460px) { fieldset { grid-template-columns: minmax(0,1fr) } }
</style>
