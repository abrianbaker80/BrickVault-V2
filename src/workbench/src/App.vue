<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import blocks from 'lucide-static/icons/blocks.svg?raw'
import boxes from 'lucide-static/icons/boxes.svg?raw'
import locations from 'lucide-static/icons/layout-grid.svg?raw'
import stockIcon from 'lucide-static/icons/package-search.svg?raw'
import activity from 'lucide-static/icons/clipboard-list.svg?raw'
import intake from 'lucide-static/icons/package-open.svg?raw'
import store from 'lucide-static/icons/store.svg?raw'
import listChecks from 'lucide-static/icons/list-checks.svg?raw'
import tags from 'lucide-static/icons/tags.svg?raw'
import chart from 'lucide-static/icons/chart-no-axes-combined.svg?raw'
import download from 'lucide-static/icons/download.svg?raw'
import settings from 'lucide-static/icons/settings.svg?raw'
import brand from './assets/brand.webp'
import Register from './Register.vue'
import Activity from './Activity.vue'
import RecordForm from './RecordForm.vue'
import { useWorkbench } from './useWorkbench'
import { provideBinRegistry } from './useBinRegistry'
import { provideStorageRules } from './useStorageRules'
import type { CatalogInput, LocationInput } from './api'
import { ApiFailure, commandLabel } from './api'
import { readCountLink } from './countLinks'
import { migratePublicationJournal } from './publicationJournal'
import { time } from './presentation'

const Receiving = defineAsyncComponent(() => import('./Receiving.vue'))
const BuildProjects = defineAsyncComponent(() => import('./BuildProjects.vue'))
const AddPart = defineAsyncComponent(() => import('./AddPart.vue'))
const Inventory = defineAsyncComponent(() => import('./Inventory.vue'))
const InventoryObservations = defineAsyncComponent(() => import('./InventoryObservations.vue'))
const InventoryReconciliation = defineAsyncComponent(() => import('./InventoryReconciliation.vue'))
const OrderDiscovery = defineAsyncComponent(() => import('./OrderDiscovery.vue'))
const Publication = defineAsyncComponent(() => import('./Publication.vue'))
const OrderRevisions = defineAsyncComponent(() => import('./OrderRevisions.vue'))
const LotOwnership = defineAsyncComponent(() => import('./LotOwnership.vue'))
const OrderLotOwnership = defineAsyncComponent(() => import('./OrderLotOwnership.vue'))
const CustomerDemand = defineAsyncComponent(() => import('./CustomerDemand.vue'))
const FulfillmentOrders = defineAsyncComponent(() => import('./FulfillmentOrders.vue'))
const FulfillmentCustody = defineAsyncComponent(() => import('./FulfillmentCustody.vue'))
const FulfillmentShipping = defineAsyncComponent(() => import('./FulfillmentShipping.vue'))
const Pricing = defineAsyncComponent(() => import('./Pricing.vue'))
const Financials = defineAsyncComponent(() => import('./Financials.vue'))
const ManagementExports = defineAsyncComponent(() => import('./ManagementExports.vue'))
const BinLockSettings = defineAsyncComponent(() => import('./BinLockSettings.vue'))
const StoragePolicySettings = defineAsyncComponent(() => import('./StoragePolicySettings.vue'))
const pages = {
  fulfillment: { title: 'Orders', icon: listChecks, description: 'Review orders, pick reserved stock and prepare parcels for handoff.' },
  catalog: { title: 'Catalog', icon: boxes, description: 'Inspect item identity, source rights and catalog mappings.' },
  inventory: { title: 'Inventory', icon: stockIcon, description: 'Find stock across bins and see which pieces are held, reserved or unclaimed.' },
  projects: { title: 'Build projects', icon: blocks, description: 'Plan exact parts, compare available pieces by bin and find what is missing.' },
  locations: { title: 'Locations', icon: locations, description: 'Register storage locations and inspect the stock confirmed in each bin.' },
  'add-part': { title: 'Add Part', icon: intake, description: 'Identify, count and put away stock in one save.' },
  receiving: { title: 'Receiving', icon: intake, description: 'Receive deliveries, confirm bin counts and prepare unpublished offers.' },
  observations: { title: 'BrickLink inventory', icon: store, description: 'Review lot observations from the simulated BrickLink store.' },
  'order-discovery': { title: 'Order discovery', icon: listChecks, description: 'Review received order IDs discovered in the simulated BrickLink store.' },
  pricing: { title: 'Pricing', icon: tags, description: 'Review market observations, price rules and the selected lots in each price change.' },
  financials: { title: 'Profitability', icon: chart, description: 'Reconcile merchandise, expenses and receipt-layer costs by currency and effective date.' },
  exports: { title: 'Data exports', icon: download, description: 'Download reconcilable stock and order records as CSV.' },
  activity: { title: 'Activity', icon: activity, description: 'Trace recorded changes and check background work.' },
  settings: { title: 'Settings', icon: settings, description: 'Manage shared preferences for this workspace.' }
}
type Page = keyof typeof pages
const repairRoute = /^#add-part\/awaiting-parts\/([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/
const projectRoute = /^#projects\/([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/
const route = () => {
  const hash = window.location.hash.slice(1)
  if (hash === 'fulfillment' || hash.startsWith('fulfillment/')) return 'fulfillment'
  if (hash === 'inventory' || hash.startsWith('inventory/')) return 'inventory'
  if (hash === 'receiving' || hash.startsWith('receiving/')) return 'receiving'
  if (hash === 'add-part' || repairRoute.test(window.location.hash)) return 'add-part'
  if (hash === 'projects' || projectRoute.test(window.location.hash)) return 'projects'
  if (hash === 'locations' || hash.startsWith('locations/')) return 'locations'
  if (hash === 'observations' || hash.startsWith('observations/')) return 'observations'
  if (hash === 'order-discovery' || hash.startsWith('order-discovery/')) return 'order-discovery'
  if (hash === 'pricing' || hash.startsWith('pricing/')) return 'pricing'
  if (hash === 'financials' || hash === 'exports' || hash === 'settings') return hash
  return hash === 'activity' ? hash : 'catalog'
}
const page = ref<Page>(route())
const hash = ref(window.location.hash)
const fulfillmentRoute = computed(() => /^#fulfillment(?:\/([1-9][0-9]{0,18})(?:\/(custody|shipping))?)?$/.exec(hash.value))
const orderDetail = computed(() => hash.value.startsWith('#order-discovery/'))
const publicationRoute = computed(() => /^#observations\/publication(?:\/([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}))?$/.exec(hash.value))
const publicationRequestRoute = computed(() => /^#observations\/publication\/requests\/([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/.exec(hash.value))
const publicationIssuerRoute = computed(() => /^#observations\/publication\/issuer-closures\/([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/.exec(hash.value))
const reconciliationRoute = computed(() => /^#observations\/reconciliation(?:\/([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}))?$/.exec(hash.value))
const demandRoute = computed(() => /^#order-discovery\/([1-9][0-9]{0,18})\/customer-demand$/.exec(hash.value))
const orderRoute = computed(() => /^#order-discovery\/([1-9][0-9]{0,18})(?:\/revisions\/([1-9][0-9]{0,9}))?$/.exec(hash.value))
const lotRoute = computed(() => /^#observations\/([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})\/lots\/([1-9][0-9]{0,18})$/.exec(hash.value))
const orderLotRoute = computed(() => /^#order-discovery\/([1-9][0-9]{0,18})\/revisions\/([1-9][0-9]{0,9})\/lots\/([1-9][0-9]{0,18})$/.exec(hash.value))
const pageTitle = computed(() => {
  if (fulfillmentRoute.value?.[1]) {
    const task = fulfillmentRoute.value[2]
    return (task === 'custody' ? 'Pick and pack' : task === 'shipping' ? 'Shipping' : 'Order') + ' · ' + fulfillmentRoute.value[1]
  }
  if (publicationIssuerRoute.value) return 'Publication issuer closure'
  if (publicationRequestRoute.value) return 'Listing request evidence'
  if (publicationRoute.value) return publicationRoute.value[1] ? 'Manage simulator listing' : 'Listing requests'
  if (reconciliationRoute.value) return 'Simulator inventory reconciliation'
  if (demandRoute.value) return 'Customer demand for order ' + demandRoute.value[1]
  if (lotRoute.value) return 'Inventory lot ' + lotRoute.value[2]
  if (orderLotRoute.value) return 'Order ' + orderLotRoute.value[1] + ' lot ' + orderLotRoute.value[3]
  return orderDetail.value ? (orderRoute.value ? 'Order ' + orderRoute.value[1] : 'Order revisions') : pages[page.value].title
})
const pageDescription = computed(() => {
  if (publicationIssuerRoute.value) return 'Review the original command and the evidence used to close it.'
  if (publicationRequestRoute.value || publicationRoute.value) return 'Review listing evidence and authorized changes to the simulated store.'
  if (reconciliationRoute.value) return 'Read all inventory scopes or check one simulator lot by ID.'
  if (demandRoute.value) return 'Review reserved stock and outstanding buyer quantities for the current order.'
  if (lotRoute.value) return 'Compare a simulated lot with local offers and review its binding history.'
  if (orderLotRoute.value) return 'Trace an accepted order line to its local offer and recorded backing.'
  return orderDetail.value ? 'Review order evidence from the simulated BrickLink store.' : pages[page.value].description
})
const countLink = computed(() => readCountLink(hash.value))
const { session, workspace, activityWorkspace, receiving, signedOut, readState, error, notice, pending, held, journalError, authBusy, submitting,
  canSend, canCreate, refresh, signIn, signOut, create, record, send, expired } = useWorkbench(page)
const commandControls = computed(() => ({
  enabled: canCreate.value, pending: !!pending.value.length, feedback: error.value || journalError.value,
  workspaceId: session.value?.workspaceId ?? '', dispatch: record
}))
const stockReceipt = computed(() => {
  const link = countLink.value
  return !!(link?.receiptId || link?.quarantineReceiptId || link?.lossReceiptId || link?.recovery?.receipt)
})
const bins=provideBinRegistry(()=>session.value?.workspaceId,()=>workspace.value,
  ()=>(page.value==='locations' && !stockReceipt.value) || page.value==='projects' || page.value==='receiving' || page.value==='add-part' || hash.value.startsWith('#inventory/part-out/') || hash.value.startsWith('#inventory/finished/'),
  ()=>readState.value!=='disconnected',expired)
const referencePage = computed(() => page.value === 'catalog' || page.value === 'locations')
const storageRules = provideStorageRules(() => session.value?.workspaceId, () => session.value?.actor,
  () => session.value?.csrfToken, () => referencePage.value || page.value === 'settings',
  () => readState.value === 'ready', () => canCreate.value, () => workspace.value?.asOf, reason => {
    if (!expired(reason) && reason instanceof ApiFailure && reason.detail?.code === 'storage_rule_stale') void refresh()
  })
const password = ref('')
const dialogKind = ref<'catalog' | 'location' | null>(null)
const catalogSeed = ref<import('./addPart').CatalogSeed>()
const addPartCatalogId = ref('')
const formWorkspace = ref('')
const heading = ref<HTMLElement>()
const orderRefresh = ref(0)
const ownershipRefresh = ref(0)
watch(notice, value => { if (value) ownershipRefresh.value++ })
function refreshPage() {
  if (page.value === 'order-discovery') orderRefresh.value++
  ownershipRefresh.value++
  void refresh()
}
watch(() => session.value?.workspaceId, async workspaceId => {
  dialogKind.value = null
  catalogSeed.value = undefined
  addPartCatalogId.value = ''
  if (workspaceId) {
    try { migratePublicationJournal(workspaceId) }
    catch { /* The publication journal reports an unreadable legacy record and pauses its commands. */ }
  }
  await nextTick()
  heading.value?.focus()
})
const addButton = ref<HTMLButtonElement>()
const status = computed(() => ({ loading: 'Loading', ready: 'Connected', disconnected: 'Disconnected', partial: 'Partial read' })[readState.value])
async function navigate() {
  const wasDetail = !!(lotRoute.value || publicationRoute.value || publicationRequestRoute.value || publicationIssuerRoute.value || reconciliationRoute.value)
  const wasFinished = hash.value.startsWith('#inventory/finished/')
  hash.value = window.location.hash
  const viewHandlesFocus = page.value === route() && (page.value === 'locations' ||
    (page.value === 'inventory' && (wasFinished || hash.value.startsWith('#inventory/finished/'))) ||
    (page.value === 'observations' && !wasDetail && !lotRoute.value && !publicationRoute.value && !publicationRequestRoute.value && !publicationIssuerRoute.value && !reconciliationRoute.value))
  page.value = route()
  dialogKind.value = null
  catalogSeed.value = undefined
  await nextTick()
  if (!viewHandlesFocus) heading.value?.focus()
}
watch([pageTitle, session], () => {
  document.title = (session.value ? pageTitle.value : 'Sign in') + ' · BrickVault'
  if (!session.value) { dialogKind.value = null; password.value = '' }
}, { immediate: true })
onMounted(() => window.addEventListener('hashchange', navigate))
onBeforeUnmount(() => window.removeEventListener('hashchange', navigate))
function login() {
  const value = password.value
  password.value = ''
  void signIn(value)
}
async function closeForm() {
  dialogKind.value = null
  catalogSeed.value = undefined
  await nextTick()
  if (addButton.value && !addButton.value.disabled) addButton.value.focus()
  else heading.value?.focus()
}
async function submit(input: { kind: 'catalog'; fields: CatalogInput } | { kind: 'location'; fields: LocationInput }) {
  const fromBench = page.value === 'add-part' && !!catalogSeed.value && input.kind === 'catalog'
  const saved = await create(input, formWorkspace.value)
  if (fromBench && saved && page.value === 'add-part' && session.value?.workspaceId === formWorkspace.value) addPartCatalogId.value = saved.entityId
  if (notice.value || pending.value.length || !session.value) await closeForm()
}
function openForm() {
  if (!session.value) return
  formWorkspace.value = session.value.workspaceId
  error.value = ''
  notice.value = null
  catalogSeed.value = undefined
  dialogKind.value = page.value === 'catalog' ? 'catalog' : 'location'
}
function openBenchCatalog(seed: import('./addPart').CatalogSeed) {
  if (!session.value || !canCreate.value) return
  formWorkspace.value = session.value.workspaceId
  error.value = ''
  notice.value = null
  catalogSeed.value = seed
  dialogKind.value = 'catalog'
}
</script>
<template>
  <a href="#workspace" class="skip" @click.prevent="heading?.focus()">Skip to workspace</a>
  <div class="frame">
    <aside class="rail">
      <div class="brand"><img :src="brand" alt="" width="42" height="39" /><b>BrickVault</b></div>
      <nav v-if="session" aria-label="Workspace">
        <a v-for="(view, key) in pages" :key="key" :href="'#' + key" :aria-current="key === page ? 'page' : undefined">
          <span class="icon" aria-hidden="true" v-html="view.icon"></span>{{ view.title }}
        </a>
      </nav>
      <div class="rail-tail">Workbench</div>
    </aside>
    <div class="stage">
      <header class="utility">
        <div class="breadcrumb">Workspace <span aria-hidden="true">/</span><strong>{{ session ? pages[page].title : 'Sign in' }}</strong></div>
        <div v-if="session" class="session"><span>{{ session.actor }}</span><button :disabled="authBusy || submitting" @click="signOut">Sign out</button></div>
      </header>
      <main id="workspace" :class="{ 'intake-page': session && page === 'add-part' }">
        <template v-if="!session">
          <div class="page-heading"><h1 ref="heading" tabindex="-1">Operator sign-in</h1></div>
          <section v-if="signedOut" class="panel login" aria-label="Sign in">
            <header class="panel-head"><h2>Private workspace</h2></header>
            <form class="form-body" @submit.prevent="login">
              <label>Account<input value="operator" name="username" readonly autocomplete="username" /></label>
              <label>Password<input v-model="password" type="password" name="password" required autocomplete="current-password" /></label>
              <p v-if="error" role="alert" class="warning">{{ error }}</p>
              <button class="primary" :disabled="authBusy">{{ authBusy ? 'Signing in…' : 'Sign in' }}</button>
            </form>
          </section>
          <section v-else class="message" role="status">
            <strong>{{ readState === 'loading' ? 'Checking session…' : 'Disconnected' }}</strong>
            <p v-if="error">{{ error }}</p>
            <button v-if="readState !== 'loading'" @click="refresh()">Retry connection</button>
          </section>
        </template>
        <template v-else>
          <div class="page-heading">
            <div><h1 ref="heading" tabindex="-1">{{ pageTitle }}</h1><p>{{ pageDescription }}</p></div>
            <button v-if="referencePage" ref="addButton" class="primary add" :disabled="!canCreate" @click="openForm"><span aria-hidden="true">+</span> {{ page === 'catalog' ? 'New catalog item' : 'New location' }}</button>
          </div>
          <div class="read-bar">
            <span class="read-state" role="status"><i :class="{ live: readState === 'ready' }" aria-hidden="true"></i>{{ status }}</span>
            <span v-if="page === 'receiving' && receiving">Last read {{ time(receiving.asOf) }}</span>
            <span v-else-if="workspace && (referencePage || (page === 'activity' && activityWorkspace))">Last read {{ time(workspace.asOf) }}</span>
            <button :disabled="readState === 'loading' || submitting || authBusy" @click="refreshPage">Refresh</button>
          </div>
          <p v-if="error && !dialogKind" class="warning" role="alert">{{ error }}</p>
          <p v-if="journalError" class="warning" role="alert">{{ journalError }}</p>
          <div v-if="notice" class="success" role="status"><strong>{{ notice.message }}</strong>
            <div>Correlation ID {{ notice.correlationId }}</div>
            <a v-if="notice.putawayPosition" :href="'#inventory/' + notice.putawayPosition">Inspect putaway position</a>
            <a v-if="notice.inspectedPosition" :href="'#inventory/finished/' + notice.inspectedPosition">Review finished item count</a>
            <a v-if="notice.finishedPosition" :href="'#inventory/finished/' + notice.finishedPosition">Inspect transferred item</a>
            <a v-if="notice.disposedPosition" :href="'#inventory/finished/' + notice.disposedPosition">Review finished item history</a>
            <a v-if="notice.transferDestination" :href="'#inventory/' + notice.transferDestination">Inspect transfer destination</a>
            <a v-if="notice.buildProject?.use" :href="'#projects/' + notice.buildProject.id">{{ notice.buildProject.finished ? 'Review recorded finished item' : 'Review recorded personal use' }}</a>
            <a v-if="notice.quarantineReceipt" :href="notice.quarantineReceipt">View quarantine receipt</a>
            <a v-if="notice.withdrawalLink" :href="notice.withdrawalLink">View withdrawal receipt</a>
            <a v-if="notice.recountLink" :href="notice.recountLink">View recount receipt</a>
            <a v-if="notice.openingCountLink" :href="notice.openingCountLink">View opening count receipt</a>
            <a v-if="notice.capacityReceipt" :href="notice.capacityReceipt">View piece limit receipt</a>
            <a v-if="notice.registryReceipt" :href="notice.registryReceipt">View bin registry receipt</a>
            <a v-if="notice.partOutReceipt" :href="notice.partOutReceipt">View part-out receipt</a>
            <a v-if="notice.setReceipt" :href="notice.setReceipt">View set inspection receipt</a>
            <a v-if="notice.recoveryReceipt" :href="notice.recoveryReceipt">View recovery receipt</a>
            <a v-if="notice.closureReceipt" :href="notice.closureReceipt">View shortage closure receipt</a>
            <a v-if="notice.lossLink" :href="notice.lossLink">View posted stock loss</a>
            <a v-if="notice.countLink" :href="notice.countLink">View count receipt</a></div>
          <p v-if="bins.error.value" class="warning" role="status">{{ bins.error.value }} <button @click="refresh()">Refresh bin registry</button></p>
          <p v-if="readState === 'partial'" class="warning" role="status">The service returned a partial register. Refresh to verify the complete workspace before making a change.</p>
          <section v-if="storageRules.pending.value && !storageRules.saving.value && page !== 'settings'" class="message recovery" aria-label="Storage settings confirmation">
            <p>The storage settings change is unconfirmed.
              <button :disabled="!storageRules.canRetry.value" @click="storageRules.retry">Retry storage settings</button></p>
          </section>
          <section v-if="pending.length && !submitting" class="message recovery" aria-label="Pending confirmations">
            <h2>Pending confirmation</h2>
            <p>Confirm the original command with the server. A retry keeps its original ID.</p>
            <ul><li v-for="command in pending" :key="command.body.commandId">
              <div><strong>{{ commandLabel(command) }}</strong><small>{{ command.body.commandId }}</small></div>
              <button :disabled="!canSend" @click="send(command)">Retry command</button>
            </li></ul>
          </section>
          <section v-if="held.length" class="message recovery" aria-label="Held commands">
            <h2>Held commands</h2><p>These commands require their original workspace. Review the original audit before recording the change again.</p>
            <ul><li v-for="item in held" :key="item.commandId + item.workspaceId">
              <div><strong>{{ item.workspaceId ? 'Other workspace ' + item.workspaceId : 'Original workspace unknown' }}</strong>
                <small>Command {{ item.commandId }}</small></div>
            </li></ul>
          </section>
          <Pricing v-if="page === 'pricing'" :key="session.workspaceId" :workspace-id="session.workspaceId"
            :batch-id="hash.startsWith('#pricing/batches/') ? hash.slice('#pricing/batches/'.length) : undefined"
            :binding-id="hash.startsWith('#pricing/lots/') ? hash.slice('#pricing/lots/'.length) : undefined"
            :csrf="session.csrfToken" :enabled="canCreate" :refresh-key="ownershipRefresh" @failure="expired" />
          <Financials v-else-if="page === 'financials'" :key="session.workspaceId" :workspace-id="session.workspaceId"
            :csrf="session.csrfToken" :enabled="canCreate" :refresh-key="ownershipRefresh" @failure="expired" />
          <ManagementExports v-else-if="page === 'exports'" :key="session.workspaceId" :workspace-id="session.workspaceId" />
          <template v-else-if="page === 'fulfillment'">
            <FulfillmentCustody v-if="fulfillmentRoute?.[2] === 'custody'" :key="session.workspaceId + hash"
              :workspace-id="session.workspaceId" :order-id="fulfillmentRoute[1]" :connected="readState === 'ready'"
              :enabled="canCreate" :refresh-key="ownershipRefresh" :csrf="session.csrfToken" @failure="expired" />
            <FulfillmentShipping v-else-if="fulfillmentRoute?.[2] === 'shipping'" :key="session.workspaceId + ':' + session.actor + hash"
              :workspace-id="session.workspaceId" :actor="session.actor" :order-id="fulfillmentRoute[1]" :connected="readState === 'ready'"
              :enabled="canCreate" :refresh-key="ownershipRefresh" :csrf="session.csrfToken" @failure="expired" />
            <FulfillmentOrders v-else-if="fulfillmentRoute" :key="session.workspaceId" :workspace-id="session.workspaceId"
              :order-id="fulfillmentRoute[1]" :enabled="canCreate" :refresh-key="ownershipRefresh" :csrf="session.csrfToken" @failure="expired" />
            <p v-else class="warning" role="alert">Invalid order link. <a href="#fulfillment">Open the order queue</a></p>
          </template>
          <CustomerDemand v-else-if="demandRoute" :key="session.workspaceId + hash" :workspace-id="session.workspaceId"
            :order-id="demandRoute[1]" :refresh-key="ownershipRefresh" :enabled="canCreate" :dispatch="record" @failure="expired" />
          <OrderLotOwnership v-else-if="orderLotRoute" :key="session.workspaceId + hash" :workspace-id="session.workspaceId"
            :order-id="orderLotRoute[1]" :revision="Number(orderLotRoute[2])" :lot-id="orderLotRoute[3]"
            :refresh-key="ownershipRefresh" :enabled="canCreate" :dispatch="record" @failure="expired" />
          <InventoryReconciliation v-else-if="reconciliationRoute" :key="session.workspaceId" :workspace-id="session.workspaceId"
            :request-id="reconciliationRoute[1]" :csrf="session.csrfToken" :connected="readState !== 'disconnected'"
            :refresh-key="ownershipRefresh" @failure="expired" />
          <Publication v-else-if="publicationRoute || publicationRequestRoute || publicationIssuerRoute" :key="session.workspaceId + hash" :workspace-id="session.workspaceId"
            :offer-id="publicationRoute?.[1]" :intent-id="publicationRequestRoute?.[1]" :issuer-id="publicationIssuerRoute?.[1]" :csrf="session.csrfToken" :enabled="canCreate" :refresh-key="ownershipRefresh" @failure="expired" />
          <LotOwnership v-else-if="lotRoute" :key="session.workspaceId + hash" :workspace-id="session.workspaceId"
            :sweep-id="lotRoute[1]" :lot-id="lotRoute[2]" :catalog="workspace?.catalog ?? []"
            :refresh-key="ownershipRefresh" :enabled="canCreate" :dispatch="record" @failure="expired" />
          <OrderRevisions v-else-if="orderRoute" :key="session.workspaceId + '/' + orderRoute[1]" :workspace-id="session.workspaceId"
            :order-id="orderRoute[1]" :revision="orderRoute[2] ? Number(orderRoute[2]) : undefined" :refresh-key="orderRefresh" @failure="expired" />
          <template v-else-if="orderDetail">
            <p class="warning" role="alert">This order revision link is invalid.</p>
            <a href="#order-discovery">Back to order discovery</a>
          </template>
          <OrderDiscovery v-else-if="page === 'order-discovery'" :key="session.workspaceId" :workspace-id="session.workspaceId"
            :refresh-key="orderRefresh" @failure="expired" />
          <p v-else-if="!workspace && readState === 'loading'" role="status">Loading workspace…</p>
          <div v-else-if="workspace">
            <div v-if="referencePage" class="metrics" role="group" :aria-label="readState === 'ready' ? 'Reference totals' : 'Last received reference counts'">
              <div><span>Catalog items</span><strong>{{ workspace.catalog.length }}</strong></div>
              <div><span>Locations</span><strong>{{ workspace.locations.length }}</strong></div>
              <div><span>Integration blocked</span><strong>{{ workspace.catalog.filter(row => !row.integrationEligible).length }}</strong></div>
            </div>
            <template v-if="page === 'activity'">
              <Activity v-if="activityWorkspace" :key="session.workspaceId" :workspace="activityWorkspace" :connected="readState === 'ready'" @failure="expired" />
              <p v-else role="status">{{ readState === 'loading' ? 'Loading audit history…' : 'Audit history is unavailable.' }}</p>
            </template>
            <template v-else-if="page === 'settings'">
              <BinLockSettings :key="session.workspaceId" :workspace-id="session.workspaceId"
                :csrf="session.csrfToken" :as-of="workspace.asOf" :connected="readState === 'ready'" :enabled="canCreate" @failure="expired" />
              <StoragePolicySettings :key="session.workspaceId" />
            </template>
            <BuildProjects v-else-if="page === 'projects'" :key="session.workspaceId + hash" :workspace="workspace"
              :initial-id="projectRoute.exec(hash)?.[1]"
              :controls="commandControls" :ready="readState === 'ready'" :saved="notice?.buildProject" @failure="expired" @refresh="refresh()" />
            <Inventory v-else-if="page === 'inventory'" :key="session.workspaceId + ':' + session.actor" :actor="session.actor" :workspace="workspace" :connected="readState !== 'disconnected'"
              :csrf="session.csrfToken" :controls="{ enabled: canCreate, pending: pending.length > 0, feedback: error || journalError, workspaceId: session.workspaceId, dispatch: record }" @failure="expired" @refresh="refresh()" />
            <InventoryObservations v-else-if="page === 'observations'" :key="session.workspaceId" :workspace="workspace" :workspace-id="session.workspaceId"
              :connected="readState !== 'disconnected'" :sweep-id="hash.slice('#observations/'.length)" @failure="expired" />
            <template v-else-if="page === 'receiving'">
              <Receiving v-if="receiving" :key="session.workspaceId" :stock="receiving" :workspace="workspace" :workspace-id="session.workspaceId"
                :csrf="session.csrfToken" :ready="readState === 'ready'" :enabled="canCreate" :uncertain="pending.length > 0 && !submitting"
                :dispatch="record" @failure="expired" @refresh="refresh()" />
              <p v-else role="status">{{ readState === 'loading' ? 'Loading receiving records…' : 'Receiving records are unavailable.' }}</p>
            </template>
            <template v-else-if="page === 'add-part'">
              <AddPart v-if="receiving" :key="session.workspaceId + ':' + session.actor" :stock="receiving" :workspace="workspace" :catalog-controls="commandControls"
                :workspace-id="session.workspaceId" :actor="session.actor" :csrf="session.csrfToken"
                :ready="readState === 'ready'" :enabled="canCreate" :saved="notice?.addPart" :saved-bag="notice?.savedBag" :dispatch="record"
                :repair-purchase="repairRoute.exec(hash)?.[1]"
                :catalog-open="!!dialogKind" :registered-catalog-id="addPartCatalogId" @failure="expired" @register-item="openBenchCatalog" />
              <p v-else role="status">{{ readState === 'loading' ? 'Loading purchases and catalog…' : 'Purchases are unavailable.' }}</p>
            </template>
            <Register v-else :catalog-controls="commandControls" :key="session.workspaceId + page" :page="page" :workspace="workspace" :connected="readState !== 'disconnected'" :workspace-ready="readState === 'ready'" :workspace-loading="readState === 'loading'"
              :csrf="session.csrfToken"
              :transfers="{ enabled: canCreate, pending: pending.length > 0, feedback: error || journalError, workspaceId: session.workspaceId, dispatch: record }"
              :count-link="countLink" :confirmed-source-id="notice?.sourceLocationId" @failure="expired" />
          </div>
          <RecordForm v-if="dialogKind" :kind="dialogKind" :enabled="canCreate" :saving="submitting"
            :catalog-seed="catalogSeed"
            :error="error || journalError || (readState === 'disconnected' ? 'Reconnect before sending.' : '')" @close="closeForm" @save="submit" />
        </template>
      </main>
    </div>
  </div>
</template>

<style scoped>
@media(min-width:761px){.rail{overflow-y:auto}.rail nav{flex-shrink:0}}
</style>
