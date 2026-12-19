<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import type { components } from './schema'

type Page = components['schemas']['OpeningPickPage']
type Source = Page['sources'][number]
type PickEvent = Page['events'][number]
type Command = Omit<components['schemas']['OpeningPickCommand'], 'commandId'>

const props = defineProps<{ page: Page; disabled: boolean }>()
const emit = defineEmits<{ confirm: [Command] }>()
const selected = shallowRef<{ source: Source; pick?: PickEvent; trigger: HTMLButtonElement }>()
const bins = ref<HTMLInputElement[]>([])
const message = ref('')
const limit = computed(() => Math.min(1_000_000, selected.value?.pick?.remainingInTote ?? selected.value?.source.pickable ?? 0))

function allocation(row: Source | PickEvent) {
  return row.claimId + '.' + row.positionId
}
const picksBySource = computed(() => {
  const groups = new Map<string, PickEvent[]>()
  for (const event of props.page.events) {
    if (event.action !== 'pick') continue
    const key = allocation(event)
    const group = groups.get(key) ?? []
    group.push(event)
    groups.set(key, group)
  }
  return groups
})

// A refresh must never carry the operator's observations into a new order or version.
watch([() => props.page, () => props.disabled], () => {
  selected.value = undefined
}, { deep: true, flush: 'sync' })

function open(event: MouseEvent, source: Source, pick?: PickEvent) {
  if (props.disabled || selected.value || !props.page.orderRevision) return
  if (pick ? !pick.remainingInTote : source.status !== 'ready' || !source.pickable) return
  selected.value = { source, pick, trigger: event.currentTarget as HTMLButtonElement }
  message.value = ''
  nextTick(() => bins.value[0]?.focus())
}
function cancel() {
  const button = selected.value?.trigger
  selected.value = undefined
  nextTick(() => button?.focus())
}
function confirm(event: Event, source: Source) {
  const { page, disabled } = props
  if (disabled || !page.orderRevision || selected.value?.source !== source || !page.sources.includes(source)) return
  const { pick } = selected.value
  if (pick ? !picksBySource.value.get(allocation(source))?.includes(pick) : source.status !== 'ready') return

  const form = event.currentTarget as HTMLFormElement
  const data = new FormData(form)
  function invalid(field: string, reason: string) {
    message.value = reason
    const control = form.elements.namedItem(field)
    if (control instanceof HTMLElement) control.focus()
  }
  const binCode = String(data.get('binCode') ?? '')
  const toteCode = String(data.get('toteCode') ?? '')
  const itemNumber = String(data.get('itemNumber') ?? '')
  const color = String(data.get('colorId') ?? '')
  const condition = data.get('condition')
  const quantity = Number(data.get('quantity'))
  if (binCode !== source.binCode) return invalid('binCode', 'Scan or enter the original bin for this item.')
  if (!toteCode || toteCode !== toteCode.trim() || /\p{Cc}/u.test(toteCode))
    return invalid('toteCode', 'Enter a tote code without outer spaces or control characters.')
  if (pick && toteCode !== pick.toteCode) return invalid('toteCode', 'The tote differs from the original pick.')
  if (itemNumber !== source.itemNumber) return invalid('itemNumber', 'The item number differs from the reserved item.')
  if (color !== String(source.colorId)) return invalid('colorId', 'The color ID differs from the reserved item.')
  if (condition !== source.condition) return invalid('condition', 'The condition differs from the reserved item.')
  if (!Number.isInteger(quantity) || quantity < 1 || quantity > limit.value)
    return invalid('quantity', 'Enter a whole quantity within the available balance.')

  selected.value = undefined
  emit('confirm', {
    runId: page.runId, orderId: page.orderId, expectedOrderRevision: page.orderRevision, expectedVersion: page.version,
    claimId: source.claimId, positionId: source.positionId, pickId: pick?.id ?? null, action: pick ? 'inspect-return' : 'pick',
    binCode, toteCode, itemNumber, colorId: Number(color), condition, quantity,
  })
}
</script>

<template>
  <section class="panel opening" aria-label="Opening stock">
    <header class="panel-head"><h2>Opening stock</h2><span>Sealed rehearsal</span></header>
    <p class="note">Reservations include pieces in totes. Inspected returns stay reserved and unavailable for sale.</p>
    <article v-for="source in page.sources" :key="allocation(source)">
      <div class="row">
        <div>
          <h3>Bin {{ source.binCode }} · Item {{ source.itemNumber }} · Color {{ source.colorId }} · {{ source.condition === 'N' ? 'New' : 'Used' }}</h3>
          <p>{{ source.reserved }} reserved · <strong>{{ source.pickable }} available to pick</strong> · {{ source.inTote }} in tote · ${{ source.unitCostUsd }} per piece</p>
        </div>
        <button v-if="source.status === 'ready' && page.orderRevision && source.pickable" type="button"
          :disabled="disabled || !!selected" @click="open($event, source)">Pick units</button>
      </div>
      <p v-if="source.status === 'review' || !page.orderRevision" class="warning">Picking paused. Review the order and its reservation.</p>
      <div class="row pick" v-for="pick in picksBySource.get(allocation(source))" :key="pick.id">
        <p><strong>Tote {{ pick.toteCode }}</strong> · Pick {{ pick.version }} · {{ pick.remainingInTote }} of {{ pick.quantity }} still in tote
          <span v-if="pick.remainingInTote < pick.quantity"> · {{ pick.quantity - pick.remainingInTote }} returned</span>
        </p>
        <button v-if="pick.remainingInTote > 0 && page.orderRevision" type="button" :disabled="disabled || !!selected"
          @click="open($event, source, pick)">Inspect return</button>
      </div>
      <form v-if="selected?.source === source" autocomplete="off" :aria-label="selected.pick ? 'Inspect return' : 'Pick units'"
        @submit.prevent="confirm($event, source)" @keydown.esc.prevent="cancel" @input="message = ''">
        <p v-if="selected.pick">Inspect up to <strong>{{ limit }}</strong> from tote <strong>{{ selected.pick.toteCode }}</strong> for pick {{ selected.pick.version }} before returning them to bin <strong>{{ source.binCode }}</strong>.</p>
        <p v-else>Pick up to <strong>{{ limit }}</strong> from bin <strong>{{ source.binCode }}</strong>. Scan or enter the bin and tote codes.</p>
        <fieldset :disabled="disabled">
          <legend class="sr">Verify the pieces and location</legend>
          <label>Confirm original bin<input ref="bins" name="binCode" required maxlength="48" spellcheck="false"></label>
          <label>Tote code<input name="toteCode" required maxlength="64" spellcheck="false"></label>
          <label>Confirm item number<input name="itemNumber" required maxlength="64" spellcheck="false"></label>
          <label>Confirm color ID<input name="colorId" inputmode="numeric" required maxlength="10"></label>
          <label>Confirm condition<select name="condition" required>
            <option value="">Choose condition</option><option value="N">New</option><option value="U">Used</option>
          </select></label>
          <label>Confirmed quantity<input name="quantity" type="number" min="1" :max="limit" step="1" required></label>
        </fieldset>
        <p v-if="message" class="warning" role="alert">{{ message }}</p>
        <div class="actions">
          <button type="submit" class="primary" :disabled="disabled">{{ selected.pick ? 'Confirm return' : 'Confirm pick' }}</button>
          <button type="button" @click="cancel">Cancel</button>
        </div>
      </form>
    </article>
    <details v-if="page.events.length">
      <summary>Movement history ({{ page.events.length }})</summary>
      <ol>
        <li v-for="event in page.events" :key="event.id">
          {{ event.action === 'pick' ? 'Picked' : 'Inspected and returned' }} {{ event.quantity }}
          · Bin {{ event.binCode }} · Tote {{ event.toteCode }} · ${{ event.costUsd }} total cost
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
article, form { display: grid; gap: 12px; min-width: 0 }
article { border-top: 1px solid var(--line); padding: 14px 16px }
.row { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px }
h3 { margin: 0 0 5px; font-size: 1em }
.pick { border-left: 3px solid var(--line); padding-left: 10px }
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
