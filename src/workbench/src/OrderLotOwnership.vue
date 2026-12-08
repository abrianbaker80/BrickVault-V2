<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { api, ApiFailure, ContractFailure, explain, type OrderLotOwnershipPage, type OrderRevision, type OwnershipCommand } from './api'
import LotBindingDetails from './LotBindingDetails.vue'
import LotOwnershipBacking from './LotOwnershipBacking.vue'
import OrderRevisionLine from './OrderRevisionLine.vue'
import { ownershipReason } from './lotOwnership'
import { time } from './presentation'

const props = defineProps<{
  workspaceId: string; orderId: string; revision: number; lotId: string; refreshKey: number; enabled: boolean
  dispatch: (command: OwnershipCommand) => Promise<unknown>
}>()
const emit = defineEmits<{ failure: [unknown] }>()
const snapshot = shallowRef<{ order: OrderRevision; line: OrderLotOwnershipPage['lines'][number] }>()
const loading = ref(false)
const sending = ref(false)
const error = ref('')
const refresh = ref(0)
const heading = ref<HTMLElement>()
const backLink = computed(() => '#order-discovery/' + props.orderId + '/revisions/' + props.revision)
const original = computed(() => snapshot.value?.order.lines.find(line => line.inventoryId === props.lotId))
const acceptedTitle = 'Original accepted line'
const resultTitle = computed(() => {
  if (snapshot.value?.line.state === 'resolved') return 'Resolved lot ownership'
  if (snapshot.value?.line.state === 'review') return 'Lot ownership review'
  return 'Verify lot ownership'
})

watch([() => props.refreshKey, refresh], async (_, __, onCleanup) => {
  let active = true
  onCleanup(() => { active = false })
  loading.value = true
  error.value = ''
  try {
    const [revisions, evidence] = await Promise.all([
      api.orderRevisions(props.workspaceId, props.orderId, props.revision),
      api.orderLotOwnership(props.workspaceId, props.orderId, props.revision)
    ])
    if (!active) return
    const order = revisions.selected
    if (!order || order.lines.length !== evidence.lines.length) throw new ContractFailure()
    const quantities = new Map(order.lines.map(line => [line.inventoryId, line.quantity]))
    if (evidence.lines.some(line => quantities.get(line.inventoryId) !== line.quantity)) throw new ContractFailure()
    const line = evidence.lines.find(line => line.inventoryId === props.lotId)
    if (line) snapshot.value = { order, line }
    else error.value = 'This lot does not appear in the accepted revision.'
  } catch (reason) {
    if (!active) return
    emit('failure', reason)
    error.value = reason instanceof ApiFailure && reason.status === 404
      ? 'This accepted revision could not be found.' : 'Could not read order lot ownership. ' + explain(reason)
  } finally {
    if (active) loading.value = false
  }
}, { immediate: true })

async function resolve() {
  const selectionToken = snapshot.value?.line.selectionToken
  if (!selectionToken || !props.enabled || loading.value || sending.value || error.value) return
  sending.value = true
  try {
    const saved = await props.dispatch({ workspaceId: props.workspaceId, kind: 'sim-order-lot-resolve', body: {
      commandId: crypto.randomUUID(), orderId: props.orderId, revision: props.revision, inventoryId: props.lotId, selectionToken
    } })
    if (!saved) refresh.value++
  } finally {
    sending.value = false
    await nextTick()
    heading.value?.focus()
  }
}
</script>

<template>
  <div class="ownership">
    <a class="back" :href="backLink">Back to accepted revision {{ revision }}</a>
    <p v-if="loading" class="message" role="status">Reading accepted order and lot evidence…</p>
    <p v-if="error" class="warning" role="alert">{{ error }} <span v-if="snapshot">Showing the last verified evidence.</span></p>
    <section v-if="snapshot && original" class="panel" :aria-label="acceptedTitle">
      <header class="panel-head"><h2>{{ acceptedTitle }}</h2></header>
      <dl class="facts">
        <div><dt>Original order ID</dt><dd>{{ orderId }}</dd></div>
        <div><dt>Accepted revision</dt><dd>{{ revision }}</dd></div>
        <div><dt>Simulator revision</dt><dd>{{ snapshot.order.simulatorRevision }}</dd></div>
        <div><dt>Original order date</dt><dd><time v-if="snapshot.order.dateOrdered" :datetime="snapshot.order.dateOrdered">{{ time(snapshot.order.dateOrdered) }}</time><template v-else>Unknown</template></dd></div>
        <div><dt>Revision observed</dt><dd><time :datetime="snapshot.order.observedAt">{{ time(snapshot.order.observedAt) }}</time></dd></div>
        <div class="wide"><dt>Original request ID</dt><dd>{{ snapshot.order.requestId }}</dd></div>
      </dl>
      <OrderRevisionLine :line="original" standalone />
    </section>
    <section v-if="snapshot" class="panel" :aria-label="resultTitle">
      <header class="panel-head"><h2 ref="heading" tabindex="-1">{{ resultTitle }}</h2></header>
      <div class="body">
        <p v-if="snapshot.line.reason" class="warning">{{ ownershipReason(snapshot.line.reason) }}</p>
        <dl v-if="snapshot.line.resolution" class="facts receipt">
          <div><dt>{{ snapshot.line.resolution.state === 'review' ? 'Review ID' : 'Resolution ID' }}</dt><dd>{{ snapshot.line.resolution.id }}</dd></div>
          <div><dt>Recorded at</dt><dd><time :datetime="snapshot.line.resolution.recordedAt">{{ time(snapshot.line.resolution.recordedAt) }}</time></dd></div>
          <div class="wide"><dt>Command ID</dt><dd>{{ snapshot.line.resolution.commandId }}</dd></div>
          <div v-if="snapshot.line.resolution.reason && snapshot.line.resolution.reason !== snapshot.line.reason" class="wide"><dt>Recorded review reason</dt><dd>{{ ownershipReason(snapshot.line.resolution.reason) }}</dd></div>
        </dl>
        <template v-if="snapshot.line.binding">
          <h3>Binding evidence</h3>
          <LotBindingDetails :binding="snapshot.line.binding" />
        </template>
        <template v-if="snapshot.line.backing.length">
          <h3>{{ snapshot.line.state === 'resolved' ? 'Frozen receipt-position backing' : 'Receipt-position evidence for review' }}</h3>
          <LotOwnershipBacking :rows="snapshot.line.backing" />
        </template>
        <button v-if="snapshot.line.selectionToken && (snapshot.line.state === 'ready' || !snapshot.line.resolution || snapshot.line.reason !== snapshot.line.resolution.reason)"
          class="primary" :disabled="!enabled || loading || sending || !!error" @click="resolve">
          {{ snapshot.line.state === 'ready' ? 'Confirm order lot resolution' : 'Record ownership review' }}
        </button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.ownership { display: grid; gap: 16px; overflow-wrap: anywhere }
.back { justify-self: start; padding-block: 4px; color: #225737; font-size: 13px; font-weight: 620 }
.body, .facts { padding: 14px 17px; border-top: 1px solid var(--line) }
.body { display: grid; gap: 12px }
.body h3 { margin: 0; font-size: 15px }
.body button { justify-self: start }
.body .warning { margin: 0 }
.facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(150px, 100%), 1fr)); gap: 8px 14px; font-size: 13px }
.facts dt { color: var(--muted); font-size: 12px }
.wide { grid-column: 1 / -1 }
.receipt { border: 0; border-radius: 6px; background: var(--soft) }
</style>
