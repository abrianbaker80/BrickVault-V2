<script setup lang="ts">
import { nextTick, ref, shallowRef, watch } from 'vue'
import { explain } from './api'
import { actionLabels, readQueue, type FulfillmentQueue, type QueueFilter } from './fulfillmentOrders'
import FulfillmentOrder from './FulfillmentOrder.vue'

const props = defineProps<{ workspaceId: string; orderId?: string; refreshKey: number; enabled: boolean; csrf: string }>()
const emit = defineEmits<{ failure: [unknown] }>()
const filters: ReadonlyArray<{ value: QueueFilter; label: string }> = [
  { value: 'all', label: 'All orders' }, { value: 'ready', label: 'Ready to work' },
  { value: 'review', label: 'Needs review' }, { value: 'shortage', label: 'Shortages' },
  { value: 'pickup', label: 'Local pickup' }, { value: 'closed', label: 'Closed' }
]
const filter = ref<QueueFilter>('all')
const cursors = ref<string[]>([])
const result = shallowRef<FulfillmentQueue>()
const loading = ref(false)
const error = ref('')
const refresh = ref(0)
const listHeading = ref<HTMLElement>()
function select(value: QueueFilter) { cursors.value = []; filter.value = value }
async function page(direction: number) {
  if (loading.value) return
  if (direction < 0) cursors.value = cursors.value.slice(0,-1)
  else if (result.value?.nextBefore) cursors.value = [...cursors.value, result.value.nextBefore]
  await nextTick()
  listHeading.value?.focus()
}
watch([() => props.workspaceId, () => props.orderId, () => props.refreshKey, filter, cursors, refresh], async (_, __, cleanup) => {
  if (props.orderId) return
  let active = true
  cleanup(() => { active = false })
  error.value = ''
  loading.value = true
  try {
    const data = await readQueue(props.workspaceId, filter.value, cursors.value.at(-1))
    if (active) result.value = data
  } catch (reason) {
    if (active) { error.value = explain(reason); emit('failure', reason) }
  } finally { if (active) loading.value = false }
}, { immediate: true })
</script>

<template>
  <FulfillmentOrder v-if="orderId" :key="workspaceId + '/' + orderId" :workspace-id="workspaceId" :order-id="orderId"
    :refresh-key="refreshKey" :csrf="csrf" :enabled="enabled" @failure="emit('failure',$event)" />
  <div v-else class="order-queue">
    <nav class="queue-counts" aria-label="Fulfillment queues">
      <button v-for="item in filters" :key="item.value" :aria-pressed="filter === item.value" @click="select(item.value)">
        {{ item.label }} <strong>{{ result?.counts[item.value] ?? '—' }}</strong>
      </button>
    </nav>
    <section class="panel" aria-label="Orders in queue">
      <header class="panel-head"><h2 tabindex="-1" ref="listHeading">{{ filters.find(f => f.value === filter)?.label }}</h2></header>
      <p v-if="loading" class="message" role="status">Reading orders…</p>
      <p v-if="error" class="warning" role="alert">{{ error }} <button @click="++refresh">Retry</button></p>
      <div v-if="!loading && !error && result?.filter === filter">
        <p v-if="!result.orders.length" class="empty">No orders in this queue.</p>
        <ul v-else class="order-list">
          <li v-for="row in result.orders" :key="row.orderId">
            <div><a :href="'#fulfillment/' + row.orderId">Order {{ row.orderId }}</a>
              <small>{{ row.providerStatus ?? 'Awaiting intake' }}<template v-if="row.revision"> · Revision {{ row.revision }}</template></small></div>
            <div>{{ actionLabels[row.nextAction] ?? row.nextAction }}
              <small v-if="row.shortage">{{ row.shortage }} unbacked</small></div>
          </li>
        </ul>
      </div>
      <div v-if="cursors.length || result?.nextBefore" class="paging">
        <button v-if="cursors.length" :disabled="loading" @click="page(-1)">Previous orders</button>
        <button v-if="result?.nextBefore && !error" :disabled="loading" @click="page(1)">More orders</button>
      </div>
    </section>
  </div>
</template>
<style scoped>
.order-queue{display:grid;gap:16px}.queue-counts{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px}
.queue-counts button{display:flex;justify-content:space-between;align-items:center;padding:10px;gap:6px;text-align:left}
.queue-counts button[aria-pressed=true]{border-color:#225737;color:#17422a;background:#e7f1ea}
.order-list{list-style:none;margin:0;padding:0}.order-list li{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:12px;border-top:1px solid #e1e5df;padding:12px 16px;overflow-wrap:anywhere}
.order-list a{font-weight:650}.order-list small{display:block;margin-top:3px}.paging{display:flex;gap:8px;padding:12px 16px}
</style>
