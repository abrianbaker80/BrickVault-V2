<script setup lang="ts">
import { computed, nextTick, ref, shallowRef } from 'vue'
import type { CustomerDemandLine, DemandCommand } from './api'
import { countReceiptLink, holdPositionLink } from './countLinks'
import { ownershipReason } from './lotOwnership'
import { time } from './presentation'

const props = defineProps<{
  line: CustomerDemandLine; opening?: number; workspaceId: string; orderId: string; revision: number; enabled: boolean
}>()
const emit = defineEmits<{ reassign: [DemandCommand] }>()
type Position = CustomerDemandLine['positions'][number]
type Hold = Position['projectHolds'][number]
const selected = shallowRef<{ token: string; revision: number; position: Position; hold: Hold; minimum: number }>()
const quantity = ref<number | ''>('')
const reason = ref('')
const formHeading = ref<HTMLElement>()
const region = ref<HTMLElement>()
const lineTitle = computed(() => 'Buyer demand for lot ' + props.line.inventoryId)
const reviewReason = computed(() => {
  const reason = props.line.reason
  if (props.line.finished && reason === 'insufficient_backing') return 'The requested quantity exceeds the available finished unit.'
  if (props.line.finished && reason === 'unverified_backing') return 'The finished unit’s backing needs verification.'
  if (reason === 'order_status_unverified') return 'The provider status needs review before the reservation can change.'
  if (reason === 'order_lot_unverified') return 'The sale lot could not be linked to a verified local offer.'
  if (reason === 'demand_intake_pending') return 'The accepted line is awaiting demand reconciliation.'
  return reason ? ownershipReason(reason) : ''
})
const stale = computed(() => !!selected.value && (selected.value.token !== props.line.selectionToken ||
  selected.value.revision !== props.revision))
const valid = computed(() => props.enabled && !props.line.finished && !stale.value && selected.value && Number.isInteger(quantity.value) &&
  Number(quantity.value) >= selected.value.minimum && Number(quantity.value) <= selected.value.hold.remainingQuantity && reason.value.trim().length > 0)
const ownershipLink = computed(() => '#order-discovery/' + props.orderId + '/revisions/' + props.line.sourceLineRevision +
  '/lots/' + props.line.inventoryId)
const releaseHoldName = computed(() => {
  const release = props.line.lastHoldRelease
  if (release?.project) return release.project.originalName
  return release && props.line.positions.find(position => position.positionId === release.positionId)
    ?.projectHolds.find(hold => hold.id === release.holdId)?.purpose
})

async function choose(position: Position, hold: Hold) {
  const token = props.line.selectionToken
  if (!props.enabled || props.line.finished || !token || hold.minimumReleaseQuantity === null) return
  selected.value = { token, revision: props.revision, position, hold, minimum: hold.minimumReleaseQuantity }
  quantity.value = ''
  reason.value = ''
  await nextTick()
  formHeading.value?.focus()
}
async function cancel() {
  const id = selected.value?.hold.id
  selected.value = undefined
  await nextTick()
  const button = region.value?.querySelector<HTMLButtonElement>('[data-reassign="' + id + '"]')
  if (button && !button.disabled) button.focus()
  else region.value?.querySelector<HTMLElement>('h2')?.focus()
}
function submit() {
  const choice = selected.value
  if (!valid.value || !choice) return
  emit('reassign', { workspaceId: props.workspaceId, kind: 'customer-demand-hold-release', body: {
    commandId: crypto.randomUUID(), orderId: props.orderId, revision: choice.revision, inventoryId: props.line.inventoryId,
    ...(choice.hold.project ? { reviewedProject: { id: choice.hold.project.id, revision: choice.hold.project.currentRevision } } : {}),
    selectionToken: choice.token, holdId: choice.hold.id, quantity: Number(quantity.value), reason: reason.value.trim()
  } })
  selected.value = undefined
}
</script>

<template>
  <section ref="region" class="panel demand-line" :aria-label="lineTitle">
    <header class="panel-head"><h2 tabindex="-1">{{ lineTitle }}</h2></header>
    <dl class="quantities">
      <div><dt>Required by buyer</dt><dd>{{ line.quantity }}</dd></div>
      <div v-if="opening"><dt>Reserved in opening stock</dt><dd>{{ opening }}</dd></div>
      <div v-else-if="line.protectedQuantity !== line.quantity"><dt>Protected obligation</dt><dd>{{ line.protectedQuantity }}</dd></div>
      <div v-if="!opening"><dt>Reserved for this line</dt><dd>{{ line.backedQuantity }}</dd></div>
      <div v-if="line.shippedQuantity"><dt>Handed to carrier</dt><dd>{{ line.shippedQuantity }}</dd></div>
      <div v-if="!opening"><dt>Buyer shortfall</dt><dd>{{ line.shortfallQuantity }}</dd></div>
    </dl>
    <div class="line-status">
      <a v-if="line.shippedQuantity" :href="'#fulfillment/' + orderId + '/custody'">Review shipment and returns</a>
      <p v-if="line.status === 'cancelled'">This buyer line has been canceled.</p>
      <p v-if="!opening && (line.status === 'review' || reviewReason)" class="warning">{{ reviewReason || 'This buyer line needs review.' }}</p>
      <p v-if="line.protectedQuantity > line.quantity">The revised order requests {{ line.quantity }}.
        The protected quantity is {{ line.protectedQuantity }} pending review.</p>
      <a v-if="line.finished && line.sourceLineRevision !== null" :href="'#order-discovery/' + orderId + '/revisions/' + line.sourceLineRevision">View accepted order revision {{ line.sourceLineRevision }}</a>
      <a v-else-if="line.sourceLineRevision !== null" :href="ownershipLink">View accepted lot {{ line.inventoryId }} and ownership evidence</a>
      <p v-if="line.offerId">Local offer {{ line.offerId }}</p>
      <dl v-if="line.intakeEventId || line.eventId" class="facts">
        <div v-if="line.intakeEventId"><dt>Original intake event ID</dt><dd>{{ line.intakeEventId }}</dd></div>
        <div v-if="line.eventId"><dt>Current demand event ID</dt><dd>{{ line.eventId }}</dd></div>
      </dl>
    </div>
    <section v-if="line.finished" class="source" aria-label="Finished item reservation">
      <h3>Finished item</h3>
      <p v-if="line.finished.parcelLabel">One finished unit is packed in parcel {{ line.finished.parcelLabel }}. Source tote {{ line.finished.toteCode }}. <a :href="'#fulfillment/' + orderId + '/custody'">Open order custody</a></p>
      <p v-else-if="line.finished.toteCode">One finished unit is reserved in tote {{ line.finished.toteCode }}. <a :href="'#fulfillment/' + orderId + '/custody'">Open order custody</a></p>
      <p v-else-if="line.finished.reserved">One finished unit is reserved for this buyer.</p>
      <p v-else-if="line.status === 'active'">Waiting for this finished unit.</p>
      <p v-else>No finished unit is reserved for this buyer.</p>
      <a :href="'#inventory/finished/' + line.finished.positionId">Inspect finished item</a>
      · <a :href="'#locations/' + line.finished.locationId">{{ line.finished.toteCode ? 'Source bin' : 'Bin' }} {{ line.finished.binCode }}</a>
    </section>
    <section v-for="position in line.positions" :key="position.positionId" class="source"
      :aria-label="'Receipt position ' + position.positionId">
      <h3>Bin {{ position.locationCode }}</h3>
      <dl class="facts">
        <div><dt>Physical on hand</dt><dd>{{ position.physicalQuantity }}</dd></div>
        <div><dt>Offer backing</dt><dd>{{ position.offerBackedQuantity }}</dd></div>
        <div><dt>Reserved here for this line</dt><dd>{{ position.buyerReservedQuantity }}</dd></div>
        <div v-if="position.totalBuyerReservedQuantity !== position.buyerReservedQuantity"><dt>Reserved here for all buyers</dt><dd>{{ position.totalBuyerReservedQuantity }}</dd></div>
        <div><dt>Receipt position ID</dt><dd><a :href="'#inventory/' + position.positionId">{{ position.positionId }}</a></dd></div>
        <div><dt>Purchase ID</dt><dd>{{ position.purchaseId }}</dd></div>
        <div><dt>Delivery ID</dt><dd><a :href="'#inventory/lot/' + position.deliveryId">{{ position.deliveryId }}</a></dd></div>
      </dl>
      <div v-if="position.shortageId" class="warning count-evidence">
        <strong>Open physical count shortage</strong>
        <p v-if="position.observedQuantity !== null">{{ position.observedQuantity }} observed · {{ position.physicalQuantity }} currently on hand in the ledger</p>
        <a v-if="position.observationId" :href="countReceiptLink(position.locationId, position.observationId)">View latest witnessed count in {{ position.locationCode }}</a>
      </div>
      <h4>Project holds</h4>
      <ul v-if="position.projectHolds.length" class="holds">
        <li v-for="hold in position.projectHolds" :key="hold.id">
          <div>
            <strong>{{ hold.purpose }}</strong>
            <template v-if="hold.project">
              <a :href="'#projects/' + hold.project.id">Open project · {{ hold.project.currentName }}</a>
              <small>Held at revision {{ hold.project.revision }} · Current revision {{ hold.project.currentRevision }}</small>
            </template>
            <small v-else>Standalone hold</small>
            <p>{{ hold.remainingQuantity }} held</p><small>Hold ID {{ hold.id }}</small>
          </div>
          <button v-if="line.selectionToken && line.shortfallQuantity > 0 && hold.minimumReleaseQuantity !== null"
            :disabled="!enabled || !!selected" :data-reassign="hold.id"
            :aria-label="'Release pieces from ' + hold.purpose + ' for buyer demand · Hold ID ' + hold.id"
            @click="choose(position, hold)">Release for buyer demand</button>
        </li>
      </ul>
      <p v-else>No project holds at this position.</p>
      <a :href="holdPositionLink(position.locationId, position.positionId)">View build holds in {{ position.locationCode }}</a>
    </section>
    <section v-if="line.lastHoldRelease" class="source" aria-label="Latest hold release for this buyer">
      <h3>Latest hold release for this buyer</h3>
      <dl class="facts">
        <div><dt>Released from project</dt><dd>{{ line.lastHoldRelease.quantity }}</dd></div>
        <div><dt>Allocated to buyer</dt><dd>{{ line.lastHoldRelease.allocatedQuantity }}</dd></div>
        <div v-if="releaseHoldName"><dt>Project</dt><dd>{{ releaseHoldName }}</dd></div>
        <div v-if="line.lastHoldRelease.reviewedProject"><dt>Reviewed for release</dt><dd>
          {{ line.lastHoldRelease.reviewedProject.name }} · Revision {{ line.lastHoldRelease.reviewedProject.revision }}
        </dd></div>
        <div v-if="line.lastHoldRelease.project"><dt>Saved project</dt><dd>
          <a :href="'#projects/' + line.lastHoldRelease.project.id">{{ line.lastHoldRelease.project.currentName }}</a>
          · Current revision {{ line.lastHoldRelease.project.currentRevision }} · Held at revision {{ line.lastHoldRelease.project.revision }}
        </dd></div>
        <div><dt>Hold ID</dt><dd>{{ line.lastHoldRelease.holdId }}</dd></div>
        <div><dt>Released from position</dt><dd><a :href="'#inventory/' + line.lastHoldRelease.positionId">{{ line.lastHoldRelease.positionId }}</a></dd></div>
        <div><dt>Hold release receipt ID</dt><dd>{{ line.lastHoldRelease.releaseId }}</dd></div>
        <div><dt>Buyer allocation event ID</dt><dd>{{ line.lastHoldRelease.eventId }}</dd></div>
        <div><dt>Release command ID</dt><dd>{{ line.lastHoldRelease.commandId }}</dd></div>
        <div><dt>Recorded</dt><dd><time :datetime="line.lastHoldRelease.recordedAt">{{ time(line.lastHoldRelease.recordedAt) }}</time></dd></div>
      </dl>
    </section>
    <form v-if="selected && !line.finished" class="reassign" @submit.prevent="submit">
      <h3 ref="formHeading" tabindex="-1">Release pieces from {{ selected.hold.purpose }}</h3>
      <p v-if="selected.hold.project">Current project · <strong>{{ selected.hold.project.currentName }}</strong>
        · Revision {{ selected.hold.project.currentRevision }}<br />Project ID {{ selected.hold.project.id }}</p>
      <p>Order {{ orderId }}, lot {{ line.inventoryId }} needs {{ line.shortfallQuantity }} more.
        With the current stock evidence, releasing {{ selected.minimum }} or more from this hold in {{ selected.position.locationCode }} can contribute to the order.
        The hold has {{ selected.hold.remainingQuantity }} units.</p>
      <small>Hold ID {{ selected.hold.id }} · Receipt position {{ selected.position.positionId }}</small>
      <p v-if="stale" class="warning" role="alert">The order, stock or project changed. Cancel and review the current hold.</p>
      <fieldset :disabled="!enabled || stale">
        <label>Quantity to release<input v-model="quantity" type="number" required :min="selected.minimum" step="1" :max="selected.hold.remainingQuantity" /></label>
        <label>Reason for release<input v-model="reason" type="text" required maxlength="200" /></label>
      </fieldset>
      <div class="actions"><button type="button" @click="cancel">Cancel</button>
        <button class="primary" :disabled="!valid">Confirm release for buyer demand</button></div>
    </form>
  </section>
</template>

<style scoped>
.demand-line { overflow-wrap: anywhere }
.demand-line :is(h3, h4, p, ul, dl) { margin: 0 }
.demand-line a { color: #225737 }
.quantities, .facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(140px, 100%), 1fr)); gap: 10px 16px; font-size: 13px }
.quantities { padding: 12px 16px; background: var(--soft); border-block: 1px solid var(--line) }
dt, small { color: var(--muted); font-size: 12px }
dd { font-variant-numeric: tabular-nums }
.quantities dd { font-size: 20px; font-weight: 650 }
.line-status, .source, .reassign { padding: 14px 16px; display: grid; gap: 10px; font-size: 14px }
.source, .reassign { border-top: 1px solid var(--line) }
.source h3, .reassign h3 { font-size: 16px }
.source h4 { font-size: 14px }
.source a, .line-status a { justify-self: start; min-height: 24px }
.holds { list-style: none; padding: 0 }
.holds li { display: flex; justify-content: space-between; align-items: start; gap: 8px 18px; flex-wrap: wrap; padding-block: 8px; border-top: 1px solid var(--line) }
.holds li div, .count-evidence, .reassign label { display: grid; gap: 4px }
.reassign fieldset { display: grid; gap: 10px; max-width: 480px; min-width: 0; margin: 0; border: 0; padding: 0 }
</style>
