<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { explain, readInventoryOrders, type readFinishedComparison } from './api'
import { time } from './presentation'

const props = defineProps<{ workspaceId: string; inventoryId: string; comparison?: Awaited<ReturnType<typeof readFinishedComparison>> }>()
const emit = defineEmits<{ failure: [unknown] }>()
const open = ref(false), cursors = ref<string[]>([]), attempt = ref(0)
const before = computed(() => cursors.value.at(-1))
const page = shallowRef<Awaited<ReturnType<typeof readInventoryOrders>>>()
const loading = ref(false), error = ref(''), heading = ref<HTMLElement>()
const list = ref<HTMLElement>()
let focusedLink: string | undefined
function turnPage(cursor?: string) {
  heading.value?.focus()
  if (cursor) cursors.value.push(cursor)
  else cursors.value.pop()
}
function toggle() {
  open.value = !open.value
  cursors.value = []
}
watch([open, before, () => props.comparison, attempt, () => props.workspaceId, () => props.inventoryId] as const,
  async ([visible, cursor, comparison, , workspaceId, inventoryId], prior, cleanup) => {
    let current = true
    cleanup(() => { current = false })
    // Revalidation must hide unverified results. Keep the keyboard position
    // only if the same destination returns and the operator has not moved on.
    const active = document.activeElement
    if (!visible || cursor !== prior[1]) focusedLink = undefined
    else if (active instanceof HTMLAnchorElement && list.value?.contains(active)) {
      focusedLink = active.href
      heading.value?.focus({ preventScroll: true })
    } else if (active !== heading.value) focusedLink = undefined
    page.value = undefined
    loading.value = false
    error.value = ''
    if (!visible || comparison?.inventoryId !== inventoryId) return
    loading.value = true
    try {
      const result = await readInventoryOrders(workspaceId, inventoryId, cursor)
      if (!current) return
      page.value = result
      await nextTick()
      if (!current) return
      if (focusedLink && document.activeElement === heading.value) {
        const links = Array.from(list.value?.querySelectorAll('a') ?? [])
        links.find(link => link.href === focusedLink)?.focus({ preventScroll: true })
      }
      focusedLink = undefined
    } catch (reason) {
      if (current) { error.value = explain(reason); emit('failure', reason) }
    } finally { if (current) loading.value = false }
  })
</script>

<template>
  <section aria-label="Saved orders for this inventory ID" class="orders">
    <button type="button" :aria-expanded="open" :disabled="!open && !comparison" @click="toggle">
      {{ open ? 'Hide saved orders' : 'Review saved orders' }}
    </button>
    <template v-if="open">
      <h4 ref="heading" tabindex="-1">Saved orders for inventory {{ inventoryId }}</h4>
      <p>These orders mention the listing ID. Their history alone cannot establish a buyer’s claim on this physical unit.</p>
      <p v-if="loading" role="status">Reading saved orders…</p>
      <p v-if="error" role="alert">{{ error }} <button type="button" @click="attempt++">Retry saved orders</button></p>
      <template v-if="page && comparison">
        <p v-if="!page.rows.length">{{ before ? 'No earlier order numbers were found.' : 'No saved order revision contains this inventory ID.' }}</p>
        <ul v-else ref="list" aria-label="Orders containing this inventory ID">
          <li v-for="row in page.rows" :key="row.orderId">
            <a :href="'#order-discovery/' + row.orderId + '/revisions/' + row.lotRevision + '/lots/' + inventoryId">Order #{{ row.orderId }}</a>
            <span>Latest saved revision {{ row.latestRevision }} · {{ row.latestStatus }}</span>
            <span>Last included in revision {{ row.lotRevision }} · Quantity {{ row.lotQuantity }} · {{ time(row.lotObservedAt) }}</span>
            <strong v-if="row.lotRevision < row.latestRevision">Removed from the latest saved revision</strong>
            <span v-if="row.reviewRequired || !['accepted', 'unchanged'].includes(row.latestRead)">
              <strong v-if="row.reviewRequired">Review still open · </strong>Latest order read · {{ row.latestRead }}
            </span>
            <a :href="'#order-discovery/' + row.orderId + '/customer-demand'" :aria-label="'Buyer reservations for order ' + row.orderId">Buyer reservations</a>
          </li>
        </ul>
        <p>Order history as of {{ time(page.asOf) }}</p>
      </template>
      <nav v-if="before || page?.nextBefore" aria-label="Saved order pages">
        <button v-if="before" type="button" @click="turnPage()">Higher order numbers</button>
        <button v-if="page?.nextBefore" type="button" @click="turnPage(page.nextBefore)">Lower order numbers</button>
      </nav>
    </template>
  </section>
</template>

<style scoped>
.orders, li { display: grid; gap: .35rem; min-width: 0 }
h4, p, ul { margin: 0 }
ul { padding: 0; list-style: none }
li { border-top: 1px solid var(--line); padding-block: .55rem }
li a, button { justify-self: start }
nav { display: flex; flex-wrap: wrap; gap: .5rem }
</style>
