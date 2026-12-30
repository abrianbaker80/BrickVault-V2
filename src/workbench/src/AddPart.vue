<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { explain, type Catalog, type CatalogControls, type Dispatch, type ReceivingWorkspace, type Workspace } from './api'
import { exactReceiptCost, matchingOfferPrices, suggestAddPartPrice, unitCostSyntax, type AddPartBody, type AddPartDestination, type AddPartGuide, type AddPartNotice, type CatalogSeed } from './addPart'
import AddPartBins from './AddPartBins.vue'
import FigureValues from './FigureValues.vue'
import FigureInspection from './FigureInspection.vue'
import AwaitingParts from './AwaitingParts.vue'
import { useFigures, type FigureBagCommand, type FigureRepairCommand } from './figures'
import PartVariantPicker from './PartVariantPicker.vue'
import CatalogReferences from './CatalogReferences.vue'
import { similarColors, sourceLabel, usePalette } from './catalogVisuals'
import ReceivingIntakeAssist from './ReceivingIntakeAssist.vue'
import IntakeStationManagement from './IntakeStationManagement.vue'
import IntakeLabelOptions from './IntakeLabelOptions.vue'
import IntakeReceiptTools from './IntakeReceiptTools.vue'
import SetContentsFields from './SetContentsFields.vue'
import StockNotesEntry from './StockNotesEntry.vue'
import { buyerDescription, type StockNotes } from './stockNotes'
import { jobStates, resumeSavedLabel, type IntakeConfirmation, type IntakeLabelIntent } from './intakeStation'
import { useIntakeStationDirectory } from './useIntakeStationDirectory'
import { contentKey, recordedContents, type Presence } from './setContents'
import { fractionDigits, itemLabel, money, parseMoney } from './receiving'

const props = defineProps<{
  repairPurchase?: string; savedBag?: string; workspaceId: string; actor: string; csrf: string; ready: boolean; enabled: boolean; saved?: AddPartNotice;
  workspace: Workspace; catalogControls: CatalogControls; stock: ReceivingWorkspace; dispatch: Dispatch; catalogOpen?: boolean; registeredCatalogId?: string
}>()
const emit = defineEmits<{ failure: [unknown]; registerItem: [seed: CatalogSeed] }>()
type Condition = 'new' | 'used'
type ItemType = 'part' | 'minifigure' | 'set'
type Preferences = {
  purchase: string; station: string; condition: Condition; keep: boolean; preview: boolean; costs: Record<string, string>; recent: string[];
  favoriteColors: number[]; recentColors: number[]
}
const preferenceKey = 'bv2:add-part:' + props.workspaceId + ':' + encodeURIComponent(props.actor)
function readPreferences(): Preferences {
  const defaults: Preferences = { purchase: '', station: '', condition: 'used', keep: false, preview: false, costs: {}, recent: [], favoriteColors: [], recentColors: [] }
  try {
    const saved: Partial<Preferences> = JSON.parse(localStorage.getItem(preferenceKey) ?? '{}')
    return { ...defaults, purchase: typeof saved.purchase === 'string' ? saved.purchase : '',
      station: typeof saved.station === 'string' ? saved.station : '', condition: saved.condition === 'new' ? 'new' : 'used',
      keep: saved.keep === true, preview: saved.preview === true,
      costs: Object.fromEntries(Object.entries(saved.costs ?? {}).filter(([key, value]) =>
        /^[A-Z]{3}:(new|used)$/.test(key) && typeof value === 'string' && /^(?:\d+(?:\.\d+)?|\.\d+)?$/.test(value))),
      recent: Array.isArray(saved.recent) ? saved.recent.filter(id => typeof id === 'string').slice(0, 8) : [],
      favoriteColors: storedColors(saved.favoriteColors), recentColors: storedColors(saved.recentColors).slice(0, 8) }
  } catch { return defaults }
}

function storedColors(value: unknown): number[] {
  return Array.isArray(value) ? [...new Set(value.filter(id => Number.isInteger(id) && id >= 0 && id <= 2147483647))] : []
}

const preferences = ref(readPreferences())
const preferenceIssue = ref('')
watch(preferences, value => {
  try { localStorage.setItem(preferenceKey, JSON.stringify(value)); preferenceIssue.value = '' }
  catch { preferenceIssue.value = 'This browser could not retain bench preferences for the next visit.' }
}, { deep: true })

const context = computed(() => ({ workspaceId: props.workspaceId, csrf: props.csrf }))
const { palette, lookup: colorReference, refresh: refreshColor, error: colorError } =
  usePalette(context, () => props.ready, error => emit('failure', error))
const { stations, confirmed: stationRead, error: stationError, refresh: refreshStations } =
  useIntakeStationDirectory(() => props.workspaceId, () => props.ready, error => emit('failure', error))
const references = computed(() => new Map(props.stock.purchases.flatMap(p => p.deliveries.map(d => [d.id, d.reference] as const))))
const purchase = computed(() => props.stock.purchases.find(p => p.id === preferences.value.purchase))
const figureReceipts = computed(() => {
  const items = new Map(props.workspace.catalog.map(item => [item.id, item]))
  return purchase.value?.deliveries.flatMap(delivery => {
    if (!delivery.catalogId) return []
    const item = items.get(delivery.catalogId)
    if (item && item.revision === delivery.catalogRevision) {
      return item.itemType === 'minifigure'
        ? [{ id: delivery.id, minifigure: true, label: `${item.itemNumber} · ${item.name} · ${delivery.quantity} received · ${delivery.reference}` }]
        : []
    }
    const revision = delivery.catalogRevision ? ` · Recorded catalog revision ${delivery.catalogRevision}` : ''
    return [{ id: delivery.id, minifigure: false, label: `${delivery.reference} · ${delivery.quantity} received${revision}` }]
  }) ?? []
})
const labelReceipt = ref('')
const labelDetails = ref<HTMLDetailsElement>(), labelSelector = ref<HTMLSelectElement>()
const reviewedReceipt = computed(() => figureReceipts.value.find(receipt => receipt.id === labelReceipt.value))
function reviewSavedLabel(deliveryId: string) {
  labelReceipt.value = deliveryId
  if (labelDetails.value) labelDetails.value.open = true
  void nextTick(() => labelSelector.value?.focus())
}
const remaining = (p: ReceivingWorkspace['purchases'][number]) => p.orderedQuantity - p.deliveries.reduce((total, row) => total + row.quantity, 0)
const remainingQuantity = computed(() => purchase.value ? remaining(purchase.value) : 0)
const currency = computed(() => purchase.value?.currency ?? '')
const costGroup = computed(() => currency.value ? currency.value + ':' + preferences.value.condition : '')
const purchaseReady = computed(() => !!purchase.value && remainingQuantity.value > 0)
const kind = ref<ItemType>('part')
const filter = ref(''), catalogId = ref(''), exactNumber = ref(false)
const confirmedIdentity = ref('')
const identitySuggested = ref(false)
const searchField = ref<HTMLInputElement>(), quantityField = ref<HTMLInputElement>()
const intake = ref<InstanceType<typeof ReceivingIntakeAssist>>()
const physicalCheck = ref<HTMLInputElement>()
const cameraMatch = computed(() => intake.value?.review)
const cameraColor = computed(() => cameraMatch.value?.colorName)
const destination = ref<InstanceType<typeof AddPartBins>>()
const eligible = computed(() => props.workspace.catalog.filter(item => item.integrationEligible))
const conditionCatalog = computed(() => eligible.value.filter(item => item.condition === preferences.value.condition))
const candidate = computed(() => conditionCatalog.value.find(item => item.id === catalogId.value && item.itemType === kind.value))
const shades = computed(() => similarColors(candidate.value, conditionCatalog.value, colorReference))
function partColor(item: Catalog | undefined) {
  return item?.itemType === 'part' && item.colorState === 'known' ? item.colorId ?? undefined : undefined
}
function colorLabel(item: Catalog) {
  if (item.colorId !== null) return [colorReference(item)?.name, 'Color ID ' + item.colorId].filter(Boolean).join(' · ')
  return item.colorState === 'unknown' ? 'Color unknown' : ''
}
const favoriteColors = computed(() => new Set(preferences.value.favoriteColors))
const recentColors = computed(() => new Map(preferences.value.recentColors.map((id, index) => [id, index])))
function toggleFavoriteColor(item: Catalog, event: MouseEvent) {
  const color = partColor(item)
  if (color === undefined) return
  const button = event.currentTarget
  const restoreFocus = button instanceof HTMLButtonElement && document.activeElement === button
  const current = preferences.value.favoriteColors
  preferences.value.favoriteColors = favoriteColors.value.has(color) ? current.filter(id => id !== color) : [...current, color]
  if (restoreFocus) void nextTick(() => {
    if (document.activeElement !== document.body) return
    if (button.isConnected) button.focus({ preventScroll: true })
    else (moreMatches.value ?? searchField.value)?.focus()
  })
}
function favoriteColor(item: Catalog) {
  const color = partColor(item)
  return color !== undefined && favoriteColors.value.has(color)
}
function recentColorRank(item: Catalog) {
  const color = partColor(item)
  return (color !== undefined ? recentColors.value.get(color) : undefined) ?? recentColors.value.size
}
const identityDetails = computed(() => {
  const item = candidate.value
  return item ? [item.variant, colorLabel(item), item.condition, item.completeness, sourceLabel(item)]
    .filter(Boolean).join(' · ') : ''
})
const catalogBasis = computed(() => candidate.value ? candidate.value.id + ':' + candidate.value.revision : '')
const identityConfirmed = computed(() => !!catalogBasis.value && confirmedIdentity.value === catalogBasis.value)
const matches = computed(() => {
  const query = filter.value.trim().toUpperCase()
  const candidates = conditionCatalog.value.filter(item => item.itemType === kind.value)
  if (!query) return candidates.filter(item => preferences.value.recent.includes(item.id))
    .sort((a, b) => preferences.value.recent.indexOf(a.id) - preferences.value.recent.indexOf(b.id))
  const exactColor = /(?:^|\s)COLOR(?:\s+ID)?\s+(\d+)$/.exec(query)
  const identityQuery = exactColor ? query.slice(0, exactColor.index).trimEnd() : query
  const words = identityQuery.split(/\s+/).filter(Boolean)
  const searchText = (item: Catalog) => [item.itemNumber, item.name, item.variant, colorLabel(item), sourceLabel(item)].join(' ').toUpperCase()
  const reviewedNumber = cameraMatch.value?.itemNumber.toUpperCase()
  return candidates.filter(item => {
    if (exactNumber.value) return item.itemNumber.toUpperCase() === query
    if (reviewedNumber && item.itemNumber.toUpperCase() !== reviewedNumber) return false
    return (!exactColor || item.colorId === Number(exactColor[1])) && words.every(word => searchText(item).includes(word))
  }).sort((a, b) =>
    Number(b.itemNumber.toUpperCase() === identityQuery) - Number(a.itemNumber.toUpperCase() === identityQuery) ||
    a.itemNumber.toUpperCase().localeCompare(b.itemNumber.toUpperCase()) ||
    Number(favoriteColor(b)) - Number(favoriteColor(a)) ||
    recentColorRank(a) - recentColorRank(b) ||
    a.name.localeCompare(b.name))
})
const catalogResults = ref<HTMLUListElement>()
const moreMatches = ref<HTMLButtonElement>()
const matchPageSize = 12
const matchLimit = ref(matchPageSize)
const visibleMatches = computed(() => matches.value.slice(0, matchLimit.value))
const showMatches = computed(() => matches.value.length > 0 &&
  (!candidate.value || matches.value.some(item => item.id !== candidate.value?.id)))
watch([filter, kind, () => preferences.value.condition], () => { matchLimit.value = matchPageSize })

async function showMoreMatches() {
  const firstNew = matchLimit.value
  matchLimit.value += matchPageSize
  await nextTick()
  catalogResults.value?.querySelectorAll<HTMLButtonElement>('.variant-option')[firstNew]?.focus()
}

const quantity = ref<number | string>()
const scaleQuantityBasis = ref('')
function acceptCount(count: number) {
  quantity.value = count
  scaleQuantityBasis.value = catalogBasis.value
}
const pieces = computed(() => Number.isSafeInteger(Number(quantity.value)) && Number(quantity.value) > 0 ? Number(quantity.value) : undefined)
const cost = ref(''), draft = ref(false), price = ref(''), priceCurrency = ref('')
const guide = shallowRef<AddPartGuide>(), guideBusy = ref(false), guideError = ref('')
const box = ref<Presence>(''), instructions = ref<Presence>('')
const setContents = computed(() => recordedContents(box.value, instructions.value))
const stockNotes = shallowRef<StockNotes>(), notesIssue = ref('')
const selectedBin = ref(''), confirmedBin = shallowRef<AddPartDestination>()
const intakeConfirmation = shallowRef<IntakeConfirmation | null>(null)
const intakeLabel = shallowRef<IntakeLabelIntent | null>(null), labelValid = ref(true)
const reset = ref(0)
const nonce = computed(() => JSON.stringify([purchase.value?.id, purchase.value?.revision, reset.value]))
const message = ref(''), labelMessage = ref(''), saving = ref(false)
const last = shallowRef<AddPartNotice>()
const capturePrompt = ref(false)
type NextCapture = { commandId: string; stationId: string; condition: Condition; entry?: number }
const nextCapture = shallowRef<NextCapture>()
const nextStationName = computed(() => stations.value.find(station => station.id === nextCapture.value?.stationId)?.name)
const continueEditing = ref<HTMLButtonElement>(), captureOrigin = shallowRef<HTMLElement>()
const retainedNumber = ref(''), retainedBin = ref('')
const substantive = computed(() => !!((filter.value.trim() && filter.value.trim() !== retainedNumber.value) || catalogId.value || quantity.value ||
  draft.value || box.value || instructions.value || intakeLabel.value || stockNotes.value ||
  (selectedBin.value && selectedBin.value !== retainedBin.value)))
let live = true

function chooseItem(id: string, suggested = false) {
  const row = conditionCatalog.value.find(item => item.id === id)
  if (!row) return
  kind.value = row.itemType as ItemType
  catalogId.value = id
  filter.value = row.itemNumber
  exactNumber.value = true
  identitySuggested.value = suggested
  confirmedIdentity.value = suggested ? '' : row.id + ':' + row.revision
  void nextTick(() => (suggested ? physicalCheck.value : quantityField.value)?.focus())
}
function usePartVariant(item: Catalog) {
  if (item.condition === 'unknown') return
  manualEntryStarted()
  cancelShortcut()
  intake.value?.leaveReview()
  resetEntry(false)
  confirmedBin.value = undefined
  preferences.value.condition = item.condition
  chooseItem(item.id)
}
function narrow(item: string, itemType: string) {
  kind.value = itemType === 'minifig' ? 'minifigure' : itemType as ItemType
  catalogId.value = ''
  filter.value = item
  exactNumber.value = true
  identitySuggested.value = false
  void nextTick(() => searchField.value?.focus())
}
function editSearch(value: string) {
  filter.value = value
  exactNumber.value = false
  if (identitySuggested.value || (candidate.value && value.trim().toUpperCase() !== candidate.value.itemNumber.toUpperCase())) catalogId.value = ''
  identitySuggested.value = false
  const number = cameraMatch.value?.itemNumber.toUpperCase()
  const query = value.trim().toUpperCase()
  if (number && query !== number && !query.startsWith(number + ' ')) intake.value?.leaveReview()
}
async function verifyIdentity(event: Event) {
  if (!(event.target as HTMLInputElement).checked || !candidate.value) return
  await intake.value?.chooseRecognizedVariant(candidate.value.id)
}
async function chooseMatch(id: string) {
  manualEntryStarted()
  if (!await intake.value?.chooseRecognizedVariant(id)) {
    intake.value?.leaveReview()
    chooseItem(id)
  }
}
function enterMatch() {
  if (matches.value.length === 1) void chooseMatch(matches.value[0].id)
}
function editCost(text: string) {
  cost.value = text
  if (costGroup.value && (!text.trim() || unitCostSyntax.test(text.trim())))
    preferences.value.costs[costGroup.value] = text.trim()
}
function clearRememberedCosts() {
  preferences.value.costs = {}
  cost.value = ''
}
let registeringMatch: number | undefined
function registerItem(input: CatalogSeed = {}, index?: number) {
  manualEntryStarted()
  registeringMatch = index
  const entered = filter.value.trim()
  const itemNumber = cameraMatch.value?.itemNumber ?? (entered.length <= 64 && /^[A-Za-z0-9._+\-]+$/.test(entered) ? entered : undefined)
  emit('registerItem', { itemNumber, itemType: kind.value, condition: preferences.value.condition,
    name: cameraMatch.value?.name ?? candidate.value?.name, ...input })
}
watch(() => props.registeredCatalogId, id => {
  if (!id) return
  const saved = eligible.value.find(item => item.id === id)
  if (saved && (saved.condition === 'new' || saved.condition === 'used')) {
    preferences.value.condition = saved.condition
    const match = intake.value?.reviewRegistration(saved, registeringMatch)
    chooseItem(saved.id, !!match)
  } else message.value = 'Catalog item saved. Complete its identity and mapping before using it for stock.'
})

watch(costGroup, key => { cost.value = preferences.value.costs[key] ?? '' }, { immediate: true })
watch(currency, value => { priceCurrency.value = value; draft.value = false; price.value = '' }, { immediate: true })
watch([kind, () => preferences.value.condition], () => {
  if (!candidate.value) {
    catalogId.value = ''
    identitySuggested.value = false
  }
})
watch(cameraMatch, match => {
  if (!match && identitySuggested.value) {
    catalogId.value = ''
    identitySuggested.value = false
  }
})
watch(catalogBasis, key => {
  if (scaleQuantityBasis.value && scaleQuantityBasis.value !== key) {
    quantity.value = undefined
    scaleQuantityBasis.value = ''
  }
  if (confirmedIdentity.value !== key) confirmedIdentity.value = ''
  stockNotes.value = undefined; notesIssue.value = ''
  intakeConfirmation.value = null
  intakeLabel.value = null
  labelValid.value = true
  box.value = ''; instructions.value = ''
  price.value = ''; draft.value = false
})
const batchField = ref<HTMLSelectElement>(), switchDialog = ref<HTMLDialogElement>()
const requestedBatch = ref<string>()
const switchBlocked = computed(() => !props.enabled || saving.value || intake.value?.stationPending === true)
const unfinishedCost = computed(() => cost.value.trim() !== (preferences.value.costs[costGroup.value] ?? ''))
const targetBatch = computed(() => props.stock.purchases.find(row => row.id === requestedBatch.value))
function keepEditing() {
  requestedBatch.value = undefined
  switchDialog.value?.close()
  batchField.value?.focus()
}
function requestBatch(event: Event) {
  const field = event.currentTarget as HTMLSelectElement
  const id = field.value
  // Keep both the visible selection and the persisted preference on the
  // original purchase until the operator makes a decision.
  field.value = preferences.value.purchase
  if (switchBlocked.value || id === preferences.value.purchase) return
  cancelShortcut()
  if (!substantive.value && !notesIssue.value && !unfinishedCost.value && !intake.value?.hasReading) {
    preferences.value.purchase = id
    return
  }
  requestedBatch.value = id
  switchDialog.value?.showModal()
}
function switchBatch() {
  const id = requestedBatch.value
  if (switchBlocked.value || id === undefined || (id && !targetBatch.value)) return
  keepEditing()
  // A saved figure checklist belongs to its original purchase. Reset the
  // visible bench without deleting that purchase's inspection draft.
  preferences.value.purchase = id
}
watch(() => preferences.value.purchase, () => {
  labelReceipt.value = ''
  cost.value = preferences.value.costs[costGroup.value] ?? ''
  resetEntry(false)
})
watch(() => props.csrf, () => resetEntry(false))

watch([catalogBasis, priceCurrency, () => props.ready], (_, __, cleanup) => {
  guide.value = undefined
  guideError.value = ''
  guideBusy.value = false
  const item = candidate.value
  const selectedCurrency = priceCurrency.value.trim().toUpperCase()
  if (!props.ready || !item || !/^[A-Z]{3}$/.test(selectedCurrency)) return
  let current = true
  guideBusy.value = true
  const timer = window.setTimeout(async () => {
    try {
      const result = await suggestAddPartPrice(props.workspaceId, item.id, item.revision, selectedCurrency)
      if (current) guide.value = result
    } catch (reason) {
      if (current) { guideError.value = explain(reason); emit('failure', reason) }
    } finally { if (current) guideBusy.value = false }
  }, 200)
  cleanup(() => { current = false; window.clearTimeout(timer) })
}, { immediate: true })

const denomination = computed(() => priceCurrency.value.trim().toUpperCase())
const description = computed(() => buyerDescription(stockNotes.value))
const recordedPrices = computed(() => candidate.value && !notesIssue.value && props.stock.complete
  ? matchingOfferPrices(props.stock.purchases, candidate.value, denomination.value, setContents.value, description.value) : [])
const copiedPrice = ref(false), showAllPrices = ref(false)
watch(denomination, () => { price.value = ''; copiedPrice.value = false }, { flush: 'sync' })
watch([catalogBasis, denomination, description, () => contentKey(setContents.value), reset], () => {
  showAllPrices.value = false
  if (copiedPrice.value) price.value = ''
  copiedPrice.value = false
})
function enterPrice(minor: number, scale: number, copied: boolean) {
  const digits = String(minor).padStart(scale + 1, '0')
  price.value = scale ? digits.slice(0, -scale) + '.' + digits.slice(-scale) : digits
  draft.value = true
  copiedPrice.value = copied
}
function applyPrice() {
  const recommendation = guide.value?.recommendation
  const recommended = recommendation?.price
  if (!recommended || recommended.currency !== priceCurrency.value.trim().toUpperCase()) return
  if (!recommendation?.validUntil || Date.parse(recommendation.validUntil) <= Date.now()) {
    guide.value = undefined
    guideError.value = 'The cached price guide expired. Enter a selling price or select the item again.'
    return
  }
  enterPrice(recommended.minor, recommended.scale, false)
}
const guideText: Record<string, string> = {
  rule_required: 'Set a pricing rule to use cached market evidence.',
  guide_identity_unverified: 'The guide does not verify this variant.',
  guide_unavailable: 'No cached guide for this item and condition.',
  guide_expired: 'The cached price guide has expired.',
  guide_does_not_match_set_contents: 'Review set contents in Pricing before applying market evidence.',
  recommendation_out_of_range: 'The guide price is outside the allowed range.'
}

const amounts = computed(() => {
  if (!pieces.value || !currency.value) return { cost: null, draft: undefined, error: '', costInvalid: false }
  let total: number | null
  try { total = exactReceiptCost(cost.value, pieces.value, currency.value) }
  catch (reason) { return { cost: null, draft: undefined, error: (reason as Error).message, costInvalid: true } }
  try {
    if (draft.value && !/^[A-Z]{3}$/.test(denomination.value)) throw new Error('Enter a three-letter selling currency.')
    const unitPriceMinor = draft.value ? parseMoney(price.value, denomination.value) : 0
    if (draft.value && unitPriceMinor <= 0) throw new Error('Enter a positive selling price for the draft offer.')
    return { cost: total, draft: draft.value ? { unitPriceMinor, currency: denomination.value } : undefined, error: '', costInvalid: false }
  } catch (reason) { return { cost: total, draft: undefined, error: (reason as Error).message, costInvalid: false } }
})
const { board, opened: showBags, loading: loadingBags, error: bagError, pending: awaitingCount, refresh: refreshBags,
  inspecting, expanded, confirmed: listConfirmed, checks, holding, draftWarning, previous, totals, stale: staleList,
  commandId: inspectionId, revised: revisedFigure, recheck, start, reuse, clear: clearInspection } = useFigures({
  key: preferenceKey, workspaceId: props.workspaceId, ready: () => props.ready, failure: reason => emit('failure', reason),
  invalidate: () => {
    resetEntry(false)
    message.value = 'The inspection changed in another tab. Select the figure again to review the latest checks.'
  },
  item: candidate, purchase, catalog: () => props.workspace.catalog, reset: () => reset.value, purchases: () => props.stock.purchases
})
// A Receiving link scopes the bags, never the replacement stock or the operator's intake preferences.
watch(() => props.repairPurchase, id => { showBags.value = !!id }, { immediate: true })
const repairBoard = computed(() => {
  if (!props.repairPurchase || !board.value) return board.value
  return { ...board.value, bags: board.value.bags.filter(bag => bag.purchaseId === props.repairPurchase) }
})
const repairBatch = computed(() => props.stock.purchases.find(row => row.id === props.repairPurchase))
function backToIntake() {
  if (props.repairPurchase) window.location.hash = 'add-part'
  else showBags.value = false
}
const eligibleFigure = computed(() => candidate.value?.itemType === 'minifigure' && candidate.value.completeness !== 'incomplete')
const bagging = computed(() => inspecting.value && checks.value.length > 0 &&
  (totals.value.problems > 0 || totals.value.unchecked > 0))
function confirmChangedFigure() {
  if (!candidate.value || !eligibleFigure.value || !revisedFigure.value || !props.enabled) return
  intake.value?.useManualIdentity()
  intakeConfirmation.value = null
  identitySuggested.value = false
  confirmedIdentity.value = catalogBasis.value
  recheck()
}
function beginInspection() {
  if (!eligibleFigure.value || !identityConfirmed.value || inspecting.value) return
  start()
  if (!quantity.value) quantity.value = 1
}
watch([identityConfirmed, () => intakeConfirmation.value?.camera], async ([confirmed, camera]) => {
  if (confirmed && camera) { await nextTick(); beginInspection() }
})
watch(inspecting, value => { if (value && !quantity.value) quantity.value = 1 })
watch(bagging, value => {
  if (value) { draft.value = false; intakeLabel.value = null; labelValid.value = true }
})
watch(() => props.savedBag, commandId => {
  if (commandId && commandId === inspectionId.value) resetEntry(false)
})
watch(showBags, open => {
  if (open) { nextCapture.value = undefined; capturePrompt.value = false }
}, { flush: 'sync' })
async function finishFigure(body: FigureRepairCommand) {
  if (!props.enabled || saving.value || !showBags.value) return
  saving.value = true
  try { await props.dispatch({ kind: 'figure-repair', workspaceId: props.workspaceId, body }) }
  finally { saving.value = false }
}
async function saveBag() {
  const batch = purchase.value, figure = candidate.value
  if (!batch || !figure || missing.value || !bagging.value) return
  const body: FigureBagCommand = {
    commandId: inspectionId.value, purchaseId: batch.id, expectedRevision: batch.revision,
    catalogId: figure.id, catalogRevision: figure.revision, inspection: checks.value, confirmed: true,
    holdingLocation: holding.value.trim() || null, itemCostMinor: amounts.value.cost,
    ...(amounts.value.cost !== null ? { amountScaleVersion: 2 } : {}),
    ...(stockNotes.value ? { stockNotes: stockNotes.value } : {}),
    ...(intakeConfirmation.value ? { intakeConfirmation: intakeConfirmation.value } : {})
  }
  saving.value = true
  capturePrompt.value = false
  try { await props.dispatch({ kind: 'figure-bag', workspaceId: props.workspaceId, body }) }
  finally { saving.value = false }
}
const missing = computed(() => {
  if (!props.enabled || saving.value) return 'Finish the pending workspace action before saving.'
  if (!purchaseReady.value) return 'Choose a purchase with units left to receive.'
  if (!candidate.value || !identityConfirmed.value) return 'Choose and verify the exact item, color and condition.'
  if (notesIssue.value) return notesIssue.value
  if (!pieces.value || pieces.value > remainingQuantity.value) return 'Enter a whole quantity within the purchase balance.'
  if (kind.value === 'set' && !setContents.value) return 'Confirm the box and instructions for this set.'
  if (amounts.value.error) return amounts.value.error
  if (inspecting.value) {
    if (!checks.value.length) return 'Add the required pieces or close the empty inspection.'
    if (pieces.value !== 1 || intakeConfirmation.value?.scale) return 'Inspect one figure at a time. Enter a quantity of one manually.'
    if (revisedFigure.value) return 'Recheck the figure after the catalog change.'
    if (staleList.value) return 'Review the changed catalog pieces before saving.'
    if (!listConfirmed.value) return 'Confirm the required list for this figure.'
    if (bagging.value) {
      if (stockNotes.value?.grade === 'New: Never Assembled') return 'Clear the Never Assembled grade before setting aside a figure for repair.'
      return ''
    }
  }
  if (!confirmedBin.value) return 'Choose an active destination bin with room.'
  if (!labelValid.value) return 'Complete the selected label request or choose No label.'
  return ''
})

function resetEntry(keep: boolean) {
  nextCapture.value = undefined
  if (switchDialog.value?.open) keepEditing()
  retainedNumber.value = keep ? candidate.value?.itemNumber ?? filter.value : ''
  retainedBin.value = keep ? selectedBin.value : ''
  capturePrompt.value = false
  ++reset.value
  stockNotes.value = undefined; notesIssue.value = ''
  quantity.value = undefined
  scaleQuantityBasis.value = ''
  confirmedIdentity.value = ''
  identitySuggested.value = false
  exactNumber.value = !!retainedNumber.value
  intakeConfirmation.value = null
  intakeLabel.value = null
  labelValid.value = true
  box.value = ''; instructions.value = ''
  price.value = ''; draft.value = false
  priceCurrency.value = currency.value
  catalogId.value = ''
  filter.value = retainedNumber.value
  selectedBin.value = retainedBin.value
  message.value = ''
  void nextTick(() => searchField.value?.focus())
}

watch(() => props.saved, saved => {
  if (!saved || last.value?.receipt.commandId === saved.receipt.commandId) return
  last.value = saved
  if (inspecting.value && inspectionId.value !== saved.receipt.commandId) return
  preferences.value.recent = [saved.catalogId, ...preferences.value.recent.filter(id => id !== saved.catalogId)].slice(0, 8)
  const savedColor = partColor(eligible.value.find(item => item.id === saved.catalogId && item.revision === saved.catalogRevision))
  if (savedColor !== undefined) {
    preferences.value.recentColors = [savedColor, ...preferences.value.recentColors.filter(id => id !== savedColor)].slice(0, 8)
  }
  const requested = nextCapture.value
  const captureSaved = requested?.commandId === saved.receipt.commandId
  resetEntry(!captureSaved && preferences.value.keep && kind.value === 'part')
  if (captureSaved && requested) nextCapture.value = { ...requested, entry: reset.value }
}, { immediate: true })

function cancelNextCapture() {
  if (!nextCapture.value) return
  nextCapture.value = undefined
  message.value = 'Next capture canceled. You can continue with manual entry or capture again.'
}
function manualEntryStarted() {
  intake.value?.manualEdit()
  if (nextCapture.value?.entry !== undefined) cancelNextCapture()
}
function editStockNotes(notes: StockNotes | undefined, issue: string) {
  manualEntryStarted()
  stockNotes.value = notes
  notesIssue.value = issue
}
watch([() => props.enabled, stationRead, nextCapture, () => preferences.value.station,
  () => preferences.value.condition, substantive], async ([enabled, confirmed, requested, stationId, condition, started]) => {
  if (!requested) return
  if (stationId !== requested.stationId || condition !== requested.condition ||
      (requested.entry !== undefined && (started || requested.entry !== reset.value))) {
    cancelNextCapture()
    return
  }
  if (requested.entry === undefined || !enabled || !confirmed) return
  await nextTick()
  if (!live || nextCapture.value !== requested) return
  nextCapture.value = undefined
  const station = stations.value.find(row => row.id === requested.stationId)
  if (station?.state !== 'online' || !station.capabilities.includes('camera_recognition')) {
    message.value = 'Stock saved. The selected camera is unavailable. Reconnect it or enter the next item manually.'
    return
  }
  void intake.value?.capture()
})
function requestCapture() {
  if (!intake.value?.canCapture || capturePrompt.value) return
  manualEntryStarted()
  if (!substantive.value) return void intake.value.capture()
  captureOrigin.value = document.activeElement instanceof HTMLElement ? document.activeElement : undefined
  capturePrompt.value = true
  void nextTick(() => continueEditing.value?.focus())
}
function closeCapturePrompt() {
  capturePrompt.value = false
  captureOrigin.value?.focus()
}
function discardEntry() {
  if (inspecting.value) clearInspection()
  resetEntry(false)
}
async function discardAndCapture() {
  discardEntry()
  await nextTick()
  if (live) void intake.value?.capture()
}
async function save(andCapture = false) {
  if (bagging.value) return saveBag()
  const selected = candidate.value, batch = purchase.value, bin = confirmedBin.value
  if (missing.value || !selected || !batch || !bin || !pieces.value) return
  const label = intakeLabel.value
  const confirmation = intakeConfirmation.value
  const here = context.value
  if ((confirmation && (confirmation.catalogId !== selected.id || confirmation.catalogRevision !== selected.revision)) ||
      (label && (label.catalogId !== selected.id || label.catalogRevision !== selected.revision))) return
  const body: AddPartBody = { commandId: inspecting.value ? inspectionId.value : crypto.randomUUID(),
    ...(inspecting.value ? { inspection: checks.value } : {}), purchaseId: batch.id, expectedRevision: batch.revision,
    catalogId: selected.id, catalogRevision: selected.revision, locationId: bin.location.id, confirmedLocationCode: bin.confirmedCode, quantity: pieces.value,
    ...(bin.lockBin ? { lockBin: bin.lockBin } : {}),
    ...(stockNotes.value ? { stockNotes: stockNotes.value } : {}),
    itemCostMinor: amounts.value.cost, ...(amounts.value.cost !== null ? { amountScaleVersion: 2 } : {}),
    ...(kind.value === 'set' && setContents.value ? { setContents: setContents.value } : {}),
    ...(amounts.value.draft ? { draftPrice: amounts.value.draft } : {}),
    ...(confirmation ? { intakeConfirmation: confirmation } : {}), ...(label ? { intakeLabel: label } : {}) }
  capturePrompt.value = false
  nextCapture.value = andCapture
    ? { commandId: body.commandId, stationId: preferences.value.station, condition: preferences.value.condition }
    : undefined
  saving.value = true
  message.value = ''
  labelMessage.value = ''
  let saved: Awaited<ReturnType<Dispatch>>
  try {
    saved = await props.dispatch({ kind: 'add-part', workspaceId: here.workspaceId, body })
  } finally { saving.value = false }
  if (saved && 'addPart' in saved && label && live && here.csrf === props.csrf && here.workspaceId === props.workspaceId) {
    const delivery = saved.addPart.deliveryId
    try {
      const job = await resumeSavedLabel(here, delivery, label.confirmedMedia ?? undefined)
      if (live && last.value?.receipt.deliveryId === delivery) labelMessage.value = jobStates[job.state]
    } catch (reason) {
      if (live && last.value?.receipt.deliveryId === delivery) {
        labelMessage.value = 'Stock saved. Read the saved label request to continue. ' + explain(reason)
        emit('failure', reason)
      }
    }
  }
}

// Ctrl+Enter can arrive during the debounced fit read. Keep the exact operator
// intent for that one check, never a deferred save of a different edit.
const waitingForFit = ref(false)
let releaseShortcut: (() => void) | undefined
function cancelShortcut() {
  releaseShortcut?.()
  releaseShortcut = undefined
  waitingForFit.value = false
}
const shortcutDraft = computed(() => JSON.stringify([
  props.workspaceId, props.workspace.asOf, props.enabled, nonce.value, candidate.value, identityConfirmed.value,
  kind.value, quantity.value, amounts.value, cost.value, price.value, draft.value, stockNotes.value,
  setContents.value, intakeConfirmation.value, intakeLabel.value, checks.value, inspectionId.value,
  selectedBin.value, destination.value?.destination
]))
async function saveByKeyboard() {
  if (waitingForFit.value || saving.value) return
  if (bagging.value || confirmedBin.value) return save()
  const picker = destination.value
  if (!picker?.checking || !picker.destination || !props.enabled || !labelValid.value) return
  const session = props.csrf
  waitingForFit.value = true
  const timer = window.setTimeout(cancelShortcut, 4000)
  const stop = watch(shortcutDraft, cancelShortcut, { flush: 'sync' })
  const settled = watch(() => picker.checking, async checking => {
    if (checking) return
    await nextTick()
    if (releaseShortcut !== cleanup) return
    cancelShortcut()
    if (live && session === props.csrf && !props.catalogOpen && !capturePrompt.value && !showBags.value &&
        !document.querySelector('dialog[open]') && !missing.value && confirmedBin.value) await save()
  })
  function cleanup() {
    window.clearTimeout(timer)
    stop()
    settled()
    window.removeEventListener('blur', cancelShortcut)
    window.removeEventListener('pointerdown', cancelShortcut, true)
  }
  releaseShortcut = cleanup
  window.addEventListener('blur', cancelShortcut)
  window.addEventListener('pointerdown', cancelShortcut, true)
}
function keyboard(event: KeyboardEvent) {
  if (waitingForFit.value && !event.repeat && event.key !== 'Enter' && event.key !== 'Control') cancelShortcut()
  if (document.querySelector('dialog[open]') || showBags.value) return
  if (capturePrompt.value && event.key === 'Escape') { event.preventDefault(); closeCapturePrompt(); return }
  if (props.catalogOpen || capturePrompt.value || !event.ctrlKey || event.altKey || event.metaKey || event.repeat) return
  if (event.shiftKey && event.key.toLowerCase() === 'c') { event.preventDefault(); requestCapture() }
  else if (!event.shiftKey && event.key.toLowerCase() === 'k') { event.preventDefault(); searchField.value?.focus() }
  else if (!event.shiftKey && event.key === 'Enter') { event.preventDefault(); void saveByKeyboard() }
}
onMounted(() => window.addEventListener('keydown', keyboard, true))
onBeforeUnmount(() => {
  live = false
  cancelShortcut()
  window.removeEventListener('keydown', keyboard, true)
})
</script>

<template>
  <div class="add-part">
    <section v-if="!repairPurchase" class="panel bench-context" aria-label="Intake session">
      <label>Purchase or batch<select ref="batchField" :value="preferences.purchase" :disabled="switchBlocked" @change="requestBatch">
        <option value="">Choose a purchase</option>
        <option v-for="batch in stock.purchases" :key="batch.id" :value="batch.id">{{ batch.reference }} · {{ remaining(batch) }} remaining</option>
      </select></label>
      <label>Condition<select v-model="preferences.condition" @change="manualEntryStarted"><option value="used">Used</option><option value="new">New</option></select></label>
      <label class="check" title="Retains the part number and bin so you can choose the next color.">
        <input v-model="preferences.keep" type="checkbox"> Keep current part after save
      </label>
      <a href="#receiving" target="_blank" rel="noopener" aria-label="Open receiving purchases">Open receiving</a>
    </section>
    <p v-if="intake?.stationPending && !repairPurchase" class="hint">Finish the station reading before switching purchases.</p>
    <dialog ref="switchDialog" class="switch-batch" aria-labelledby="switch-title" aria-describedby="switch-detail" @cancel.prevent="keepEditing">
      <h2 id="switch-title">Switch purchases?</h2>
      <p id="switch-detail">Switching from <strong>{{ purchase?.reference || 'No purchase selected' }}</strong>
        to <strong>{{ targetBatch?.reference || 'No purchase selected' }}</strong> will discard this unsaved entry.</p>
      <p v-if="inspecting">Any saved inspection checklist stays with the original purchase.</p>
      <div>
        <button type="button" autofocus class="primary" @click="keepEditing">Keep editing</button>
        <button type="button" :disabled="switchBlocked || (!!requestedBatch && !targetBatch)" @click="switchBatch">Discard entry and switch</button>
      </div>
    </dialog>
    <p v-if="preferenceIssue" role="status" class="warning">{{ preferenceIssue }}</p>
    <p v-if="bagError && (showBags || inspecting)" role="alert" class="warning">{{ bagError }}
      <button type="button" :disabled="!ready || loadingBags" @click="refreshBags()">Retry bags</button></p>
    <section v-if="showBags" class="panel pane entry" aria-label="Minifigure repairs">
      <div class="bench-heading"><h2>Awaiting Parts</h2>
        <button type="button" @click="backToIntake">Back to intake</button>
      </div>
      <a v-if="repairPurchase" :href="'#receiving/' + repairPurchase">Back to purchase · {{ repairBatch?.reference ?? 'Receiving' }}</a>
      <p v-if="loadingBags" role="status">Checking bags and available pieces…</p>
      <AwaitingParts v-if="repairBoard" :key="repairPurchase" :board="repairBoard" :workspace="workspace" :workspace-id="workspaceId" :draft-key="preferenceKey"
        :disabled="!enabled || loadingBags || saving" @finish="finishFigure" @failure="emit('failure',$event)" @refresh="refreshBags()" />
    </section>
    <div v-show="!showBags" class="bench-columns">
      <div class="bench-camera">
        <section class="panel pane" aria-label="Capture bench">
          <div class="bench-heading">
            <h2>Capture and count</h2>
            <button type="button" @click="showBags = true">Awaiting Parts{{ awaitingCount !== undefined ? ' · ' + awaitingCount : '' }}</button>
          </div>
          <div v-if="capturePrompt" class="capture-prompt" role="group" aria-label="Capture with unsaved changes">
            <p>Save or discard this part before starting another capture.</p>
            <div>
              <button type="button" :disabled="!!missing" @click="save(true)">{{ bagging ? 'Save to Awaiting Parts' : 'Save and capture' }}</button>
              <button type="button" @click="discardAndCapture">Discard and capture</button>
              <button ref="continueEditing" type="button" @click="closeCapturePrompt">Continue editing</button>
            </div>
          </div>
          <div v-if="nextCapture?.entry !== undefined" class="capture-prompt">
            <p role="status">Stock saved. Waiting to start the next capture on {{ nextStationName ?? 'the selected station' }}. You can enter the next item manually.</p>
            <button type="button" @click="cancelNextCapture">Cancel next capture</button>
          </div>
          <ReceivingIntakeAssist ref="intake" v-model:station-id="preferences.station" v-model:preview-enabled="preferences.preview" bench :bench-hidden="showBags"
            :context="context" :scope-key="nonce" :enabled="ready && stationRead && enabled" :bench-enabled="enabled" :stations="stations" :catalog="conditionCatalog"
            :catalog-id="candidate?.id ?? ''" :quantity="pieces" :remaining="remainingQuantity" @suggest="id => chooseItem(id, true)"
            @identify="id => chooseItem(id)" @narrow="narrow" @request-capture="requestCapture"
            @count="acceptCount" @evidence="intakeConfirmation = $event" @failure="emit('failure',$event)"
            @refresh-stations="refreshStations" @register-item="registerItem" />
        </section>
        <IntakeStationManagement :context="context" :ready="ready && stationRead" :stations="stations"
          :directory-error="stationError" :references="references" @refresh="refreshStations" @failure="emit('failure',$event)" />
        <details v-if="Object.values(preferences.costs).some(Boolean)" class="panel pane bench-preferences">
          <summary>Bench preferences</summary>
          <button type="button" @click="clearRememberedCosts">Clear remembered costs</button>
        </details>
        <section v-if="last" class="panel pane saved" aria-label="Last Add Part save">
          <h2>Last save</h2>
          <p role="status"><strong>{{ last.quantity }}</strong> · {{ itemLabel(workspace.catalog, last.catalogId) }} · <strong>{{ last.binCode }}</strong></p>
          <p v-if="last.receipt.offerId">Unpublished draft offer saved.</p>
          <a :href="'#inventory/lot/' + last.receipt.deliveryId">Open receipt layer</a>
          <p v-if="labelMessage" role="status">{{ labelMessage }}</p>
          <button v-if="figureReceipts.some(receipt => receipt.id === last?.receipt.deliveryId)" type="button"
            @click="reviewSavedLabel(last.receipt.deliveryId)">Review saved minifigure label</button>
        </section>
        <details v-if="figureReceipts.length" ref="labelDetails" class="panel pane saved-labels">
          <summary>Saved minifigure labels</summary>
          <label>Minifigure receipt<select ref="labelSelector" v-model="labelReceipt">
            <option value="">Choose a receipt from this purchase</option>
            <option v-for="receipt in figureReceipts" :key="receipt.id" :value="receipt.id">{{ receipt.label }}</option>
          </select></label>
          <IntakeReceiptTools v-if="reviewedReceipt" :key="reviewedReceipt.id" :context="context" :delivery-id="reviewedReceipt.id"
            :minifigure="reviewedReceipt.minifigure" expanded
            :stations="stations" :ready="ready && stationRead" @refresh-stations="refreshStations" @failure="emit('failure',$event)" />
        </details>
      </div>
      <div class="bench-entry" @input.capture="manualEntryStarted" @change.capture="manualEntryStarted">
        <section class="panel pane entry" aria-label="Item identity">
          <h2>Item identity</h2>
          <div class="fields">
            <label>Item type<select v-model="kind" @change="intake?.leaveReview()"><option value="part">Part</option><option value="minifigure">Minifigure</option><option value="set">Set</option></select></label>
            <label>Search catalog<input ref="searchField" :value="filter" @input="editSearch(($event.target as HTMLInputElement).value)"
              @keydown.enter.exact.prevent="enterMatch" autocomplete="off" aria-keyshortcuts="Control+K"
              placeholder="Number, name, variant or color"></label>
          </div>
          <p v-if="colorError" role="status">Color names unavailable. Search by number or color ID.
            <button type="button" @click="refreshColor()">Retry colors</button>
          </p>
          <p v-if="cameraColor" role="status">Camera color suggestion · {{ cameraColor }}</p>
          <ul v-if="showMatches" ref="catalogResults" aria-label="Catalog matches" class="catalog-matches">
            <li v-for="item in visibleMatches" :key="item.id">
              <button type="button" class="variant-option" :disabled="!!cameraMatch && !intake?.canReview"
                :aria-pressed="catalogId === item.id" @click="chooseMatch(item.id)">
                <strong>{{ item.itemNumber }}</strong><span>{{ item.name }}</span>
                <small><svg v-if="colorReference(item)?.rgb" class="swatch" aria-hidden="true"><rect width="100%" height="100%" :fill="colorReference(item)?.rgb ?? undefined" /></svg>{{ [colorLabel(item), item.variant, item.condition, item.completeness, sourceLabel(item), recentColorRank(item) < recentColors.size ? 'Recent color' : ''].filter(Boolean).join(' · ') }}</small>
              </button>
              <button v-if="partColor(item) !== undefined" type="button" class="favorite-color"
                :aria-label="'Favorite color ID ' + item.colorId" :aria-pressed="favoriteColor(item)"
                title="Favorite this color in this browser" @click="toggleFavoriteColor(item, $event)">
                <span aria-hidden="true">{{ favoriteColor(item) ? '★' : '☆' }}</span>
              </button>
            </li>
          </ul>
          <button v-if="showMatches && matches.length > visibleMatches.length" ref="moreMatches" type="button" class="register-variant"
            @click="showMoreMatches">Show more matches ({{ matches.length - visibleMatches.length }} remaining)</button>
          <p v-if="filter && !matches.length && !candidate">No eligible catalog variants match.</p>
          <button v-if="filter && (!candidate || identitySuggested)" type="button" class="register-variant" :disabled="!enabled" @click="registerItem()">Register catalog variant</button>
          <div v-if="candidate" class="identity">
            <div><strong>{{ candidate.itemNumber }}</strong><span>{{ candidate.name }}</span>
              <small><svg v-if="colorReference(candidate)?.rgb" class="swatch" aria-hidden="true"><rect width="100%" height="100%" :fill="colorReference(candidate)?.rgb ?? undefined" /></svg>{{ identityDetails }}</small>
            </div>
            <PartVariantPicker v-if="identityConfirmed && partColor(candidate) !== undefined"
              :item="candidate" :catalog="workspace.catalog" :controls="catalogControls" :palette="palette"
              intake :disabled="switchBlocked" @select="usePartVariant" />
            <CatalogReferences v-if="ready" :key="catalogBasis" :item="candidate" :context="context" :enabled="enabled"
              :color="colorReference(candidate)" :colors-ready="!!palette" :refresh-color="refreshColor" @failure="emit('failure',$event)" />
            <div v-if="shades.length" class="shades" role="group" aria-label="Similar colors">
              <small>Similar colors for this part</small>
              <button v-for="shade in shades" :key="shade.item.id" type="button" @click="chooseMatch(shade.item.id)"
                :disabled="!enabled || (!!cameraMatch && !intake?.canReview)">
                <svg class="swatch" aria-hidden="true"><rect width="100%" height="100%" :fill="shade.rgb" /></svg>{{ shade.name }} · ID {{ shade.item.colorId }}
              </button>
            </div>
            <button v-if="partColor(candidate) !== undefined && (!showMatches || !visibleMatches.some(item => item.id === candidate?.id))"
              type="button" class="favorite-color selected-color" :aria-pressed="favoriteColor(candidate)"
              @click="toggleFavoriteColor(candidate, $event)">Favorite color ID {{ candidate.colorId }}</button>
            <p v-if="identitySuggested">Camera suggestion · confirm the physical variant.</p>
            <label v-if="identitySuggested" class="check"><input ref="physicalCheck" type="checkbox" :checked="identityConfirmed" :disabled="!intake?.canReview" @change="verifyIdentity">
              I verified this item, color and condition.
            </label>
          </div>
          <div v-if="candidate?.itemType === 'set'" class="fields">
            <SetContentsFields v-model:box="box" v-model:instructions="instructions" />
          </div>
          <StockNotesEntry v-if="candidate" :key="catalogBasis + ':' + reset" :figure="candidate.itemType === 'minifigure'"
            :condition="preferences.condition" :saving="saving" @change="editStockNotes" />
        </section>
        <section v-if="candidate && eligibleFigure && (identityConfirmed || revisedFigure)" class="panel pane entry" aria-label="Minifigure inspection">
          <div class="verify-actions">
            <button v-if="!inspecting" type="button" :disabled="!enabled" @click="beginInspection">Verify pieces</button>
            <button v-else type="button" :aria-expanded="expanded" @click="expanded = !expanded">
              {{ expanded ? 'Collapse inspection' : 'Resume inspection' }}</button>
            <button v-if="inspecting && !checks.length" type="button" @click="clearInspection()">Close empty inspection</button>
            <span v-if="inspecting && !expanded">{{ totals.present }} of {{ totals.required }} present</span>
          </div>
          <p v-if="draftWarning" role="status">{{ draftWarning }}</p>
          <template v-if="inspecting && expanded">
            <button v-if="previous && !checks.length" type="button" :disabled="!enabled" @click="reuse">
              Use list from {{ previous.reference }} · clear all checks</button>
            <div v-if="revisedFigure" class="warning" role="alert">
              The figure catalog entry changed. Review its identity and recheck the original list.
              <button type="button" :disabled="!enabled" @click="confirmChangedFigure">Confirm current figure and clear checks</button>
            </div>
            <FigureInspection v-model="checks" :figure="candidate" :workspace-id="workspaceId" :catalog="workspace.catalog"
              :disabled="saving || !enabled || revisedFigure" @failure="emit('failure',$event)" />
            <FigureValues :workspace-id="workspaceId" :catalog="workspace.catalog" :checks="checks" :currency="currency"
              @failure="emit('failure',$event)" />
            <label v-if="checks.length" class="check"><input v-model="listConfirmed" type="checkbox">
              I confirmed the required parts and alternatives for this figure.</label>
          </template>
          <template v-if="bagging">
            <p class="hint">Keep this figure off sale until every piece is verified. Each bag holds one figure.</p>
            <label>Holding location (optional)<input v-model="holding" maxlength="80" placeholder="Tray or drawer"></label>
          </template>
        </section>
        <section class="panel pane entry" aria-label="Count and pricing">
          <h2>Count and pricing</h2>
          <div class="fields">
            <label>Quantity<input v-model="quantity" ref="quantityField" type="number" min="1" :max="remainingQuantity || undefined"
              step="1" inputmode="numeric" @input="scaleQuantityBasis = ''" @keydown.enter.exact.prevent="destination?.focus()"></label>
            <label>Cost per piece{{ currency ? ' (' + currency + ')' : '' }}<input :value="cost" inputmode="decimal" maxlength="21" placeholder="Unknown"
              @input="editCost(($event.target as HTMLInputElement).value)"></label>
          </div>
          <p v-if="pieces && currency" class="hint">Receipt item cost · {{ amounts.costInvalid ? 'Review unit cost' : money(amounts.cost, currency) }}</p>
          <div v-if="!bagging" class="pricing">
            <label class="check"><input v-model="draft" type="checkbox"> Create an unpublished draft offer</label>
            <div v-if="ready && recordedPrices.length" class="recorded-prices" role="group" aria-label="Matching offer prices">
              <strong>Recorded prices for matching stock</strong>
              <div class="guide">
                <button v-for="row in recordedPrices.slice(0, showAllPrices ? undefined : 3)" :key="row.minor"
                  type="button" :disabled="saving" @click="enterPrice(row.minor, fractionDigits(denomination), true)">
                  Use {{ money(row.minor, denomination) }} · {{ row.units }} {{ row.units === 1 ? 'unit' : 'units' }}
                </button>
                <button v-if="recordedPrices.length > 3" type="button" :aria-expanded="showAllPrices"
                  @click="showAllPrices = !showAllPrices">{{ showAllPrices ? 'Show fewer' : 'Show all prices' }}</button>
              </div>
              <small>Use a price for this draft only. Review existing listings in Pricing.</small>
            </div>
            <p v-if="guideBusy" role="status">Reading cached price guide…</p>
            <div v-if="guide?.recommendation" class="guide">
              <span>Guide · {{ money(guide.recommendation.price.minor, guide.recommendation.price.currency) }} per unit</span>
              <button type="button" @click="applyPrice">Use guide price</button>
            </div>
            <p v-else-if="guide?.reason" class="hint">{{ guideText[guide.reason] ?? 'No current guide price for this variant.' }}</p>
            <p v-if="guideError" class="warning" role="status">{{ guideError }}</p>
            <div v-if="draft" class="fields">
              <label>Selling price per unit<input v-model="price" inputmode="decimal" @input="copiedPrice = false"></label>
              <label>Selling currency<input v-model="priceCurrency" maxlength="3"></label>
            </div>
          </div>
          <IntakeLabelOptions v-if="!bagging && candidate?.itemType === 'minifigure'" :key="catalogBasis + ':' + reset" :stations="stations" :catalog-id="candidate.id"
            :preferred-station="preferences.station"
            :catalog-revision="candidate.revision" @change="(intent, valid) => { intakeLabel = intent; labelValid = valid }" />
        </section>
        <div v-if="!bagging" class="panel pane">
          <AddPartBins v-model="selectedBin" ref="destination" :workspace-id="workspaceId" :catalog="candidate" :quantity="pieces"
            :connected="ready" :as-of="workspace.asOf" :reset="reset" @choice="confirmedBin = $event" @failure="emit('failure',$event)" />
        </div>
      </div>
    </div>
    <div v-if="!showBags" class="bench-save" aria-label="Add Part actions" role="group">
      <div><p v-if="waitingForFit" role="status">Checking bin before saving… Press Escape to cancel.</p><p v-else-if="missing" class="hint">{{ missing }}</p><p v-else-if="bagging">{{ purchase?.reference }} · One figure off sale</p><p v-else>{{ purchase?.reference }} · {{ confirmedBin?.location.code }}{{ confirmedBin?.lockBin ? ' · Lock bin on save' : '' }}</p>
        <p v-if="message" role="alert" class="warning">{{ message }}</p></div>
      <button type="button" :disabled="saving" @click="discardEntry">Clear part</button>
      <button class="primary" type="button" :disabled="!!missing" aria-keyshortcuts="Control+Enter" @click="save()">
        {{ saving ? 'Saving…' : bagging ? 'Save to Awaiting Parts' : pieces && confirmedBin ? 'Save ' + pieces + ' to ' + confirmedBin.location.code : 'Save part' }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.add-part{display:grid;gap:.85rem;min-width:0}.bench-context,.pane{padding:.8rem 1rem}
.bench-context{display:flex;align-items:end;gap:.7rem 1rem;flex-wrap:wrap}.bench-context a{align-self:center;margin-left:auto}.add-part a{color:#355340;text-underline-offset:2px}
.bench-context .check{min-height:35px}
.switch-batch{padding:1.2rem;overflow-wrap:anywhere}.switch-batch h2{margin:0}
.switch-batch div{display:flex;gap:.6rem;flex-wrap:wrap;justify-content:flex-end}
.bench-heading{display:flex;justify-content:space-between;align-items:center;gap:.25rem;flex-wrap:wrap}
.bench-heading h2{margin:0}.bench-heading button{font-size:.82rem;min-height:1.9rem;padding:.22rem .5rem}
.verify-actions{display:flex;flex-wrap:wrap;align-items:center;gap:.5rem}
.add-part :deep(:is(button, input, select, summary, textarea)){scroll-margin-block:1rem 6rem}
.bench-context label:not(.check),.fields label{display:grid;gap:.22rem;min-width:0}.bench-context label{max-width:100%}.bench-context select{max-width:100%}
.bench-columns{display:grid;grid-template-columns:minmax(0,.9fr) minmax(0,1.1fr);gap:.85rem;align-items:start}
.bench-camera,.bench-entry,.entry{display:grid;gap:.75rem;min-width:0}.pane{overflow-wrap:anywhere}
.bench-camera{position:sticky;top:.6rem}
.capture-prompt{background:#f4efe2;border:1px solid var(--line);border-radius:.4rem;padding:.55rem .65rem;margin-bottom:.55rem}
.capture-prompt p{margin:0 0 .4rem}.capture-prompt div{display:flex;flex-wrap:wrap;gap:.4rem}
.bench-preferences summary{cursor:pointer;font-weight:600}.bench-preferences button{margin-top:.5rem}
.saved-labels summary{cursor:pointer;font-weight:600}.saved-labels>label{display:grid;gap:.25rem;margin-top:.5rem}.saved-labels select{min-width:0;width:100%}
.pane h2{font-size:1rem;margin:0 0 .3rem}.fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,10rem),1fr));gap:.55rem}
.fields input,.fields select{min-width:0;width:100%}
.check{display:flex;align-items:center;gap:.45rem}.check input{width:auto;min-height:0}
.catalog-matches{list-style:none;margin:0;padding:0;display:grid;gap:.3rem;max-height:14rem;overflow:auto}
.catalog-matches li{display:flex;gap:.3rem}
.variant-option{flex:1;min-width:0;display:flex;gap:.3rem .6rem;flex-wrap:wrap;text-align:left;white-space:normal;overflow-wrap:anywhere}
.variant-option small{width:100%;color:var(--muted)}
.variant-option[aria-pressed=true]{background:#eaf5ed;border-color:#286448;color:#173d2b}
.favorite-color{align-self:start;min-width:2.4rem}
.favorite-color[aria-pressed=true]{background:#fff1cf;color:#624809;border-color:#9b7619}
.favorite-color:not(.selected-color){font-size:1.1rem}
.selected-color{margin-top:.35rem}
.register-variant{justify-self:start}
.identity{background:#eef4ef;padding:.55rem .65rem;border:1px solid var(--line);border-radius:.35rem}
.identity>div{display:flex;column-gap:.5rem;flex-wrap:wrap}.identity small{display:block;width:100%;color:var(--muted)}
.swatch{width:1rem;height:1rem;border:1px solid #717970;border-radius:.2rem;vertical-align:text-bottom;margin-right:.35rem}
.shades{margin-top:.45rem;row-gap:.3rem}.shades button{max-width:100%;overflow-wrap:anywhere}
.identity p,.saved p,.guide,.hint,.bench-save p{margin:.25rem 0}.hint{color:var(--muted)}
.pricing{display:grid;gap:.4rem}.guide{display:flex;align-items:center;gap:.6rem;flex-wrap:wrap}
.recorded-prices{display:grid;gap:.4rem;padding:.55rem;background:var(--soft);border-radius:.35rem}
.recorded-prices small{color:var(--muted)}.recorded-prices button{white-space:normal}
.bench-save{position:sticky;bottom:0;z-index:2;display:flex;gap:.55rem;align-items:center;justify-content:flex-end;flex-wrap:wrap;
  background:var(--panel,#fff);border:1px solid var(--line);border-radius:.45rem;padding:.55rem .7rem;box-shadow:0 -2px 10px #1c302218}
.bench-save div{margin-right:auto;min-width:0;overflow-wrap:anywhere}.bench-save .primary{min-width:8rem}
@media(max-width:960px){
  .bench-columns{grid-template-columns:minmax(0,1fr)}.bench-camera{position:static}
  .bench-save:has(.primary:disabled):not(:has([role=alert])){position:static}
}
@media(max-width:600px){
  .bench-context{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:.35rem .7rem;font-size:13px}
  .bench-context .check{min-height:2rem}.bench-context a{font-size:12px}
  .add-part :deep(:is(button, input, select, summary, textarea)){scroll-margin-bottom:9rem}
  .bench-save{font-size:13px;gap:.3rem .55rem;padding:.35rem .65rem}
  .bench-save div{flex-basis:100%}.bench-save .primary{flex:1}
}
</style>
