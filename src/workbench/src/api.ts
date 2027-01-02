import type { components, operations } from './schema'
import * as valid from './validators.cjs'
import { sameLabel, validLabel } from './binLabels'
import { contentKey } from './setContents'
import { validOfferSources } from './pooledOffers'
import { componentNames, validInvoice } from './purchaseInvoice'
import { scaledMinor, sumMinor } from './minorAmounts'
import { validSweep, validSweepLots } from './observationChecks'
import type { AddPartBody, AddPartReceipt, AddPartSaved } from './addPart'

type Schema = components['schemas']
export type Session = Schema['Session']
export type Workspace = Schema['Workspace']
export type InventoryReconciliationAttempt = Schema['InventoryReconciliationAttempt']
export type InventoryReconciliationPage = Schema['InventoryReconciliationPage']
export type InventoryReconciliationDetail = Schema['InventoryReconciliationDetail']
export type InventoryReconciliationCommand = Schema['InventoryReconciliationCommand']
export type InventoryObservationPage = Schema['InventoryObservationPage']
export type InventorySweepSummary = Schema['InventorySweepSummary']
export type InventoryScopeRead = Schema['InventoryScopeRead']
export type InventorySweepDetail = Schema['InventorySweepDetail']
export type LotReadbackPage = Schema['LotReadbackPage']
export type OrderDiscoveryPage = Schema['OrderDiscoveryPage']
export type MarketplaceAdmissionStatus = Schema['MarketplaceAdmissionStatus']
export type PublicationPreview = Schema['PublicationPreview']
export type PublicationPage = Schema['PublicationPage']
export type PublicationRow = Schema['PublicationRow']
export type PublicationIssuerClosure = Schema['PublicationIssuerClosure']
export type PublicationIssuerClosureSummary = Schema['PublicationIssuerClosureSummary']
export type PublicationIssuerClosureCommand = Schema['PublicationIssuerClosureCommand']
export type PublicationIssuerEvidence = Schema['PublicationIssuerEvidence']
export type PublicationIntent = Schema['PublicationIntentCommand']
export type PublicationResolution = Schema['PublicationResolutionCommand']
export type OrderContentsFilter = 'all' | 'awaiting' | 'review'
export type OrderDiscoverySweepSummary = Schema['OrderDiscoverySweepSummary']
export type OrderRevisionPage = Schema['OrderRevisionPage']
export type OrderRevision = NonNullable<OrderRevisionPage['selected']>
export type OrderRevisionLine = OrderRevision['lines'][number]
export type LotOwnershipPage = Schema['LotOwnershipPage']
export type LotOwnershipBinding = Schema['LotOwnershipBinding']
export type LotOwnershipBacking = Schema['LotOwnershipBacking']
export type OrderLotOwnershipPage = Schema['OrderLotOwnershipPage']
export type CustomerDemandLine = Schema['CustomerDemandPage']['lines'][number]
export type Catalog = Schema['CatalogRow']
export type Location = Schema['LocationRow']
export type CapacityPage = Schema['LocationCapacitySnapshot']
export type CapacityReceipt = Schema['LocationCapacityEvidence']
export type RegistryRow = Schema['LocationRegistryRow']
export type RegistrySnapshot = Schema['LocationRegistrySnapshot']
export type RegistryEvidence = Schema['LocationRegistryEvidence']
export type Diagnostic = Schema['Diagnostic']
export type CatalogInput = Omit<Schema['CatalogCommand'], 'commandId' | 'id' | 'expectedRevision' | 'variantOf'>
export type LocationInput = Pick<Schema['LocationCommand'], 'code' | 'name'>
export type RecountPreviewRequest = Schema['RecountPreviewRequest']
export type RecountSelection = ReadonlyMap<string, Schema['FinancialOpeningPosition'] | null>
export type RecountTarget = Schema['RecountTarget']
export type RecountPreviewPage = Schema['RecountPreviewPage']
export type RecountBatchPage = Schema['RecountBatchPage']
export type RecountQueuePage = Schema['RecountQueuePage']
export type RecountBatchList = Schema['RecountBatchList']
export type StockPage = Schema['StockRegisterPage']
export type PositionMovementPage = Schema['PositionMovementPage']
export type BuyerHistory = Schema['BuyerReservationHistory']
export type PositionTimelinePage = Schema['StockPositionTimeline']
export type TimelineEvent = Schema['StockPositionTimelineEvent']
export type ReceiptLot = Schema['StockReceiptLot']
export type StockPosition = Schema['StockRegisterRow']
export type StockQuery = Omit<NonNullable<operations['searchStockPositions']['parameters']['query']>, 'opening'>
export type BinTransferSnapshot = Schema['BinTransferSnapshot']
export type CountSnapshot = Schema['BinCountSnapshot']
export type CountPosition = Schema['CountPosition']
export type CountObservation = Schema['StockCountObservation']
export type OpeningCountPage = Schema['OpeningCountPage']
export type OpeningCountCommand = Schema['OpeningCountCommand']
export type OpeningCountEvent = OpeningCountPage['events'][number]
export type TransferPosition = BinTransferSnapshot['positions'][number]
export type TransferCommand = Schema['TransferCommand']
export type CatalogControls = {
  enabled: boolean; pending: boolean; feedback: string; workspaceId: string
  dispatch: (command: Extract<Command, { kind: 'catalog' }>) => Promise<{ entityId: string; revision: number } | undefined>
}
export type TransferControls = { enabled: boolean; pending: boolean; feedback: string; workspaceId: string; dispatch: Dispatch }
export type ReceivingWorkspace = Schema['LossReceivingWorkspace'] & {
  pooledOffersSupported?: boolean; setContentsSupported?: boolean; invoiceSupported?: boolean; receiptPrecisionSupported?: boolean
}
export type Purchase = ReceivingWorkspace['purchases'][number]
export type OfferTargetPreview = Schema['OfferTargetPreview']
export type QuarantineSnapshot = Schema['StockQuarantineSnapshot']
export type QuarantineEvidence = Schema['StockQuarantineEvidence']
export type DraftBackingPage = Schema['DraftBackingSnapshot']
export type DraftOfferHistory = Schema['DraftBackingHistory'] & { pooledOffersSupported?: boolean }
export type WithdrawalEvidence = Schema['DraftBackingWithdrawalEvidence']
export type SetPositionContents = Schema['SetPositionContents']
export type SetInspectionEvidence = Schema['SetInspectionEvidence']
export type PartOutReview = Schema['StockPartOutReview'] & { setContentsSupported?: boolean }
export type PartOutEvidence = Schema['StockPartOutEvidence']
export type PartOutCommand = Schema['StockPartOutCommand']
export type RecoveryReview = Schema['StockLossRecoveryReview'] & { setContentsSupported?: boolean }
export type RecoveryEvidence = Schema['StockLossRecoveryEvidence']
export type RecoveryCommand = Schema['StockLossRecoveryCommand']
export type StockLoss = Schema['StockLossSnapshot']
export type StockLossCommand = Schema['StockLossCommand']
export type ReceivingCommand = { workspaceId: string } & (
  | { kind: 'location-capacity'; body: Schema['LocationCapacityCommand'] }
  | { kind: 'location-label'; body: Schema['LocationLabelCommand'] }
  | { kind: 'location-archive'; body: Schema['LocationArchiveCommand'] }
  | { kind: 'quarantine'; body: Schema['StockQuarantineCommand'] }
  | { kind: 'quarantine-release'; body: Schema['StockQuarantineReleaseCommand'] }
  | { kind: 'offer-withdrawal'; body: Schema['DraftBackingWithdrawalCommand'] }
  | { kind: 'recount'; body: Schema['RecountCommand'] }
  | { kind: 'purchase'; body: Schema['PurchaseCommand'] }
  | { kind: 'invoice-component'; body: Schema['InvoiceComponentCommand'] }
  | { kind: 'delivery'; body: Schema['DeliveryCommand'] }
  | { kind: 'figure-bag'; body: Schema['FigureBagCommand'] }
  | { kind: 'figure-repair'; body: Schema['FigureRepairCommand'] }
  | { kind: 'add-part'; body: Schema['AddPartCommand'] }
  | { kind: 'putaway'; body: Schema['PutawayCommand'] }
  | { kind: 'offer'; body: Schema['OfferCommand'] }
  | { kind: 'pooled-offer'; body: Schema['PooledOfferCommand'] }
  | { kind: 'set-inspection'; body: Schema['SetInspectionCommand'] }
  | { kind: 'project-opening-reservation'; body: Schema['ProjectOpeningReservationCommand'] }
  | { kind: 'project-opening-link'; body: Schema['ProjectOpeningLinkCommand'] }
  | { kind: 'project-custody'; body: Schema['ProjectCustodyCommand'] }
  | { kind: 'project-use'; body: ProjectUseCommand }
  | { kind: 'finished-ownership'; body: FinishedOwnershipCommand }
  | { kind: 'finished-draft'; body: FinishedDraftCommand }
  | { kind: 'finished-disposition'; body: FinishedDispositionCommand }
  | { kind: 'finished-inspection'; body: FinishedInspectionCommand }
  | { kind: 'finished-transfer'; body: FinishedTransferCommand }
  | { kind: 'transfer'; body: TransferCommand }
  | { kind: 'count'; body: Schema['StockCountCommand'] }
  | { kind: 'opening-count'; body: OpeningCountCommand }
  | { kind: 'stock-loss'; body: StockLossCommand }
  | { kind: 'stock-loss-recovery'; body: RecoveryCommand }
  | { kind: 'part-out'; body: PartOutCommand; setCountId?: string }
  | { kind: 'shortage-closure'; body: Schema['StockShortageClosureCommand'] }
  | { kind: 'hold'; body: Schema['StockHoldCommand'] }
  | { kind: 'hold-release'; locationId: string; positionId: string; body: Schema['StockHoldReleaseCommand'] })
export type OwnershipCommand = { workspaceId: string } & (
  | { kind: 'sim-lot-bind'; body: Schema['BindSimLotCommand'] }
  | { kind: 'sim-lot-retire'; body: Schema['RetireSimLotCommand'] }
  | { kind: 'sim-order-lot-resolve'; body: Schema['ResolveSimOrderLotCommand'] })
export type DemandCommand = { workspaceId: string; kind: 'customer-demand-hold-release'; body: Schema['ReleaseCustomerDemandHoldCommand'] }
export type ProjectCommand = { workspaceId: string; kind: 'build-project'; body: Schema['BuildProjectCommand'] }
export type FinishedOwnershipCommand = Schema['FinishedOwnershipCommand']
export type FinishedOwnershipHistory = Schema['FinishedOwnershipHistory']
export type FinishedDraftCommand = Schema['FinishedDraftCommand']
export type FinishedDispositionCommand = Schema['FinishedDispositionCommand']
export type FinishedDispositionStatus = Schema['FinishedDispositionStatus']
export type FinishedInspectionCommand = Schema['FinishedInspectionCommand']
export type FinishedTransferCommand = Schema['FinishedTransferCommand']
export type ProjectUseCommand = Schema['ProjectUseCommand']
export type ProjectUseEvidence = Schema['ProjectUseEvidence']
export type Command = ProjectCommand | ReceivingCommand | OwnershipCommand | DemandCommand | { workspaceId: string } & (
  | { kind: 'catalog'; body: Schema['CatalogCommand'] }
  | { kind: 'location'; body: Schema['LocationCommand'] })
export function isOwnershipCommand(command: Command): command is OwnershipCommand {
  return command.kind === 'sim-lot-bind' || command.kind === 'sim-lot-retire' || command.kind === 'sim-order-lot-resolve'
}
export type Held = { workspaceId: string | null; commandId: string }
export type Dispatch = (command: ReceivingCommand) => Promise<Schema['FinishedOwnershipReceipt'] | Schema['FinishedDraftReceipt'] | Schema['ProjectOpeningReservationReceipt'] | Schema['ProjectOpeningLinkReceipt'] | Schema['FinishedDispositionReceipt'] | Schema['FinishedInspectionReceipt'] | Schema['FinishedTransferReceipt'] | Schema['ProjectUseReceipt'] | Schema['ProjectCustodyReceipt'] | Schema['BuildProjectReceipt'] | Schema['SetInspectionReceipt'] | Schema['Receipt'] | Schema['ReceivingReceipt'] | Schema['TransferReceipt'] | Schema['StockCountReceipt'] | Schema['OpeningCountReceipt'] | Schema['StockHoldReceipt'] | Schema['StockLossReceipt'] | Schema['RecountReceipt'] | Schema['StockQuarantineReceipt'] | Schema['DraftBackingWithdrawalReceipt'] | Schema['StockShortageClosureReceipt'] | Schema['StockLossRecoveryReceipt'] | Schema['StockPartOutReceipt'] | Schema['LocationLabelReceipt'] | Schema['LocationArchiveReceipt'] | Schema['LocationCapacityReceipt'] | Schema['LotOwnershipReceipt'] | AddPartSaved | FigureSaved | undefined>

export function commandLabel(command: Command) {
  switch (command.kind) {
    case 'project-custody': return (command.body.action === 'checkout' ? 'Project checkout of ' : 'Inspected return of ') +
      command.body.quantity + ' from ' + command.body.confirmedSourceLocationCode + ' to ' + command.body.confirmedDestinationLocationCode
    case 'project-use': return (command.body.output ? 'one finished item from ' : 'personal use of ') +
      [...command.body.inputs, ...(command.body.openingInputs ?? [])].reduce((n, row) => n + row.quantity, 0) + ' project pieces'
    case 'project-opening-reservation': {
      const b = command.body
      if (b.action === 'checkout' || b.action === 'return') {
        const returning = b.action === 'return'
        return (returning ? 'Inspected return of ' : 'Check out ') + b.quantity + ' opening pieces from ' +
          (returning ? b.confirmedProjectBinCode : b.confirmedBinCode) + ' to ' + (returning ? b.confirmedBinCode : b.confirmedProjectBinCode)
      }
      return (b.action === 'hold' ? 'Reserve ' : 'Release ') + b.quantity + ' opening pieces in ' + b.confirmedBinCode + ' · listing ' + b.inventoryId
    }
    case 'project-opening-link': return (command.body.action === 'link' ? 'opening hold link' : 'opening hold unlink') +
      ' for legacy project ' + command.body.confirmedProjectNumber + ' · ' + command.body.quantity + ' in ' + command.body.confirmedBinCode
    case 'build-project': return 'Build project ' + command.body.name
    case 'catalog': case 'location': return command.body.name
    case 'location-capacity': return 'Piece limit change for bin '+command.body.locationId
    case 'location-label': return 'Alternate label '+command.body.label
    case 'location-archive': return 'Archive bin '+command.body.confirmedLabel
    case 'quarantine': return 'Quarantine of ' + command.body.quantity + ' in ' + command.body.confirmedLocationCode
    case 'quarantine-release': return 'Inspection release of ' + command.body.quantity + ' in ' + command.body.confirmedLocationCode
    case 'offer-withdrawal': return 'Draft backing withdrawal in ' + command.body.confirmedLocationCode
    case 'recount': return 'Recount batch'
    case 'purchase': return 'Purchase ' + command.body.reference
    case 'invoice-component': return componentNames[command.body.componentKind] + ' · ' + command.body.source
    case 'delivery': return 'Delivery ' + command.body.reference
    case 'figure-bag': return 'Awaiting Parts'
    case 'figure-repair': return 'Repaired figure in ' + command.body.confirmedLocationCode
    case 'add-part': return 'Add Part to ' + command.body.confirmedLocationCode
    case 'putaway': return 'Putaway to ' + command.body.confirmedLocationCode
    case 'offer': return 'Unpublished offer'
    case 'pooled-offer': return 'Unpublished offer from multiple purchases'
    case 'sim-lot-bind': return 'binding for lot ' + command.body.inventoryId
    case 'sim-lot-retire': return 'retirement of binding ' + command.body.bindingId
    case 'sim-order-lot-resolve': return 'review of order ' + command.body.orderId + ' lot ' + command.body.inventoryId
    case 'customer-demand-hold-release': return 'release of ' + command.body.quantity + ' from hold ' + command.body.holdId +
      ' for order ' + command.body.orderId + ' lot ' + command.body.inventoryId
    case 'set-inspection': return 'Set inspection in ' + command.body.confirmedLocationCode
    case 'hold': return 'Build hold for ' + command.body.purpose
    case 'hold-release': return 'Release of ' + command.body.quantity + (command.body.quantity === 1 ? ' held unit' : ' held units')
    case 'shortage-closure': return 'Shortage closure in ' + command.body.confirmedLocationCode
    case 'part-out': return 'Part-out in ' + command.body.confirmedSourceLocationCode
    case 'stock-loss-recovery': return 'Inspected loss recovery in ' + command.body.confirmedLocationCode
    case 'stock-loss': return 'Stock loss in ' + command.body.confirmedLocationCode
    case 'count': return 'Stock count of ' + command.body.countedQuantity + ' in ' + command.body.confirmedLocationCode
    case 'opening-count': return (command.body.action === 'close' ? 'Opening shortage closure' :
      'Opening stock count of ' + command.body.countedQuantity) + ' in ' + command.body.confirmedLocationCode
    case 'finished-ownership': return (command.body.action === 'bind' ? 'Link simulator lot ' : 'Retire simulator link ') + command.body.inventoryId
    case 'finished-draft': return (command.body.action === 'create' ? 'Back draft offer' : 'Withdraw draft backing') + ' · ' + command.body.confirmedLocationCode
    case 'finished-disposition': return ({ loss: 'finished item loss', recover: 'finished item recovery',
      release: 'finished item quarantine release' })[command.body.action]
    case 'finished-inspection': return 'finished item count of ' + command.body.countedQuantity + ' in ' +
      command.body.confirmedLocationCode + (command.body.closeReview ? ' and review closure' : '')
    case 'finished-transfer': return 'one finished item from ' + command.body.confirmedSourceLocationCode + ' to ' + command.body.confirmedDestinationLocationCode
    case 'transfer': return 'Transfer of ' + command.body.quantity + ' from ' + command.body.confirmedSourceLocationCode + ' to ' + command.body.confirmedDestinationLocationCode
  }
}

function verifyCustodyReceipt(body: Schema['ProjectCustodyCommand'], receipt: Schema['ProjectCustodyReceipt']) {
  if (receipt.commandId !== body.commandId || receipt.entityId === body.sourcePlacementId ||
      receipt.kind !== 'project-' + body.action || body.inspected !== (body.action === 'return') ||
      receipt.revision !== body.expectedRevision + (body.inspected ? 2 : 3)) throw new ContractFailure()
}

function checkDisposition(status?: FinishedDispositionStatus, revision?: number) {
  if (status && (status.commandId === emptyId || status.lossId === emptyId ||
      status.revision < 2 || (revision !== undefined && status.revision > revision) ||
      ((status.state === 'lost') !== (status.commandId === status.lossId)))) throw new ContractFailure()
}

export async function readFinishedInspections(workspaceId: string, positionId: string, before?: number) {
  const page = await read('finished-inspections/' + encodeURIComponent(positionId) + (before ? '?before=' + before : ''),
    valid.FinishedInspectionHistory, { headers: { 'X-Workspace-Id': workspaceId } })
  const newest = Math.min(page.inspectionVersion, (before ?? Infinity) - 1)
  checkDisposition(page.disposition, page.revision)
  if (page.positionId !== positionId || page.locationId === emptyId || (!page.inspectionVersion && page.reviewRequired) ||
      (page.disposition?.state === 'lost' && page.reviewRequired) ||
      page.rows.length !== Math.min(25, newest) ||
      page.nextBefore !== (newest > 25 ? newest - 24 : undefined)) throw new ContractFailure()
  const seen = new Set<string>()
  for (const [i, row] of page.rows.entries()) {
    const previous = page.rows[i - 1]
    if (row.version !== newest - i || row.commandId === emptyId || seen.has(row.commandId) ||
        row.correlationId === emptyId || row.locationId === emptyId || row.stockRevision > page.revision ||
        (row.stockRevision === page.revision && row.locationId !== page.locationId) ||
        (previous && (row.stockRevision > previous.stockRevision ||
          (previous.stockRevision === row.stockRevision && previous.locationId !== row.locationId))) ||
        (row.version === page.inspectionVersion && page.reviewRequired !== row.reviewRequired &&
          (!page.disposition || row.stockRevision >= page.disposition.revision)) ||
        ((row.countedQuantity === 0) !== (row.assessment === 'missing')) ||
        ((row.countedQuantity > 1) !== (row.assessment === 'extra')) ||
        (row.assessment !== 'match' && (!row.reviewRequired || row.observedContents)) ||
        (row.closedReview && row.reviewRequired) || row.discrepancyId === emptyId ||
        ((row.reviewRequired || row.closedReview) !== !!row.discrepancyId)) throw new ContractFailure()
    seen.add(row.commandId)
  }
  return page
}

export async function readFinishedDrafts(workspaceId: string, positionId: string, before?: number) {
  const { value: page, supports } = await readWithCapabilities('finished-drafts/' + encodeURIComponent(positionId) + (before ? '?before=' + before : ''),
    valid.FinishedDraftHistory, { headers: { 'X-Workspace-Id': workspaceId } })
  const newest = Math.min(page.draftVersion, (before ?? Infinity) - 1)
  if (page.positionId !== positionId || page.locationId === emptyId ||
      page.rows.length !== Math.min(25, newest) || page.nextBefore !== (newest > 25 ? newest - 24 : undefined) ||
      new Set(page.rows.map(row => row.commandId)).size !== page.rows.length) throw new ContractFailure()
  for (const [i,row] of page.rows.entries()) {
    if (row.version !== newest - i || row.stockRevision > page.revision || row.inspectionVersion > page.inspectionVersion ||
        [row.offerId,row.commandId,row.correlationId,row.locationId,row.catalogId].includes(emptyId) ||
        (row.action === 'create') !== (row.commandId === row.offerId)) throw new ContractFailure()
  }
  return { ...page, estimateSupported: supports('X-BrickVault-Finished-Estimate'),
    comparisonSupported: supports('X-BrickVault-Finished-Comparison'), ownershipSupported: supports('X-BrickVault-Finished-Ownership'),
    inventoryOrdersSupported: supports('X-BrickVault-Inventory-Orders') }
}

export async function readFinishedEstimate(workspaceId: string, positionId: string, offerId: string) {
  const estimate = await read('finished-drafts/' + encodeURIComponent(positionId) + '/estimate?' +
    new URLSearchParams({ offerId }), valid.FinishedDraftEstimate, { headers: { 'X-Workspace-Id': workspaceId } })
  const { allocation } = estimate
  if (estimate.positionId !== positionId || estimate.offerId !== offerId) throw new ContractFailure()
  const rows = allocation.purchases
  if (allocation.reason === 'allocated') {
    if (estimate.openingMaterials || allocation.unallocatedMinor || !rows.length ||
        new Set(rows.map(row => row.purchaseId)).size !== rows.length ||
        rows.some(row => row.purchaseId === emptyId || scaledMinor(row.materialMinor) < 0n) ||
        sumMinor(rows.map(row => row.materialMinor)) <= 0n ||
        rows.reduce((total, row) => total + row.shareMinor, 0) !== allocation.saleMinor) throw new ContractFailure()
  } else if (rows.length || allocation.unallocatedMinor !== allocation.saleMinor ||
      (estimate.openingMaterials && allocation.reason !== 'unverified-source')) throw new ContractFailure()
  return estimate
}

export function isMarketplaceId(id: string) {
  return /^[1-9]\d{0,18}$/.test(id) && BigInt(id) <= 9223372036854775807n
}

export async function readInventoryOrders(workspaceId: string, inventoryId: string, before?: string) {
  if (!isMarketplaceId(inventoryId) || (before !== undefined && !isMarketplaceId(before))) throw new ContractFailure()
  const query = new URLSearchParams({ inventoryId })
  if (before) query.set('before', before)
  const page = await read('marketplace/lot-ownership/orders?' + query, valid.InventoryOrderPage,
    { headers: { 'X-Workspace-Id': workspaceId } })
  if (page.inventoryId !== inventoryId || (page.nextBefore !== null &&
      (page.rows.length !== 20 || page.nextBefore !== page.rows.at(-1)?.orderId))) throw new ContractFailure()
  let previous = before ? BigInt(before) : undefined
  for (const row of page.rows) {
    if (!isMarketplaceId(row.orderId) || row.lotRevision > row.latestRevision ||
        (row.reviewRequired && ['accepted', 'unchanged'].includes(row.latestRead)) ||
        (!row.reviewRequired && ['review', 'interrupted'].includes(row.latestRead))) throw new ContractFailure()
    const id = BigInt(row.orderId)
    if (previous !== undefined && id >= previous) throw new ContractFailure()
    previous = id
  }
  return page
}

export async function readFinishedComparison(workspaceId: string, positionId: string, offerId: string, inventoryId: string) {
  const result = await read('finished-drafts/' + encodeURIComponent(positionId) + '/comparison?' +
    new URLSearchParams({ offerId, inventoryId }), valid.FinishedDraftComparison, { headers: { 'X-Workspace-Id': workspaceId } })
  const { lot, attempt, issues, owners } = result
  const flags = new Set(issues)
  const missing = issues.filter(issue =>
    ['no_sweep', 'incomplete_sweep', 'sweep_predates_item', 'lot_not_observed'].includes(issue))
  if (result.positionId !== positionId || result.offerId !== offerId || result.inventoryId !== inventoryId ||
      flags.size !== issues.length || (attempt && !validSweep(attempt)) ||
      missing.length !== (lot ? 0 : 1) || flags.has('no_sweep') !== !attempt ||
      flags.has('incomplete_sweep') !== (!!attempt && attempt.status !== 'complete') ||
      flags.has('lot_already_bound') !== owners.some(owner => !owner.retiredAt) ||
      flags.has('lot_has_other_owner') !== owners.some(owner => owner.offerId !== offerId) ||
      flags.has('price_currency_unverified') !== (result.currency !== 'USD')) throw new ContractFailure()
  if (lot) {
    const scope = attempt?.scopes.find(row => row.scope === lot.scope)
    if (lot.inventoryId !== inventoryId || !scope?.lotCount ||
        lot.isStockRoom !== (lot.scope === 'S') || lot.stockRoomId !== (lot.isStockRoom ? 'A' : null) ||
        flags.has('stockroom_only') !== lot.isStockRoom || flags.has('quantity_mismatch') !== (lot.quantity !== 1) ||
        flags.has('observed_price_unknown') !== (lot.unitPrice == null) ||
        flags.has('set_contents_unverified') !== !!result.setContents ||
        // Unicode White_Space matches the API. JS trim also removes the format character U+FEFF.
        flags.has('description_review_required') !== /\P{White_Space}/u.test(lot.description)) throw new ContractFailure()
  } else if (issues.some(issue => ['catalog_identity_mismatch', 'set_contents_unverified', 'description_review_required',
    'stockroom_only', 'quantity_mismatch', 'observed_price_unknown', 'unit_price_mismatch'].includes(issue))) throw new ContractFailure()
  return result
}

export async function readFinishedOwnership(workspaceId: string, positionId: string, before?: number) {
  const page = await read('finished-drafts/' + encodeURIComponent(positionId) + '/ownership' + (before ? '?before=' + before : ''),
    valid.FinishedOwnershipHistory, { headers: { 'X-Workspace-Id': workspaceId } })
  const newest = Math.min(page.ownershipVersion, (before ?? Infinity) - 1)
  if (page.positionId !== positionId || page.rows.length !== Math.min(25, newest) ||
      page.nextBefore !== (newest > 25 ? newest - 24 : undefined) ||
      new Set(page.rows.map(row => row.command.commandId)).size !== page.rows.length) throw new ContractFailure()
  for (const [i, row] of page.rows.entries()) {
    const c = row.command
    if (row.version !== newest - i || row.version !== c.expectedOwnershipVersion + 1 || c.positionId !== positionId ||
        (row.version % 2 === 1) !== (c.action === 'bind') || BigInt(c.inventoryId) > 9223372036854775807n ||
        [row.correlationId,c.commandId,c.offerId,c.catalogId,c.locationId,c.sweepId].includes(emptyId)) throw new ContractFailure()
    const earlier = page.rows[i + 1]
    if (earlier && c.action === 'retire' && (c.offerId !== earlier.command.offerId || c.inventoryId !== earlier.command.inventoryId))
      throw new ContractFailure()
  }
  return page
}

export async function recoverFinishedOwnership(workspaceId: string, body: FinishedOwnershipCommand) {
  const version = body.expectedOwnershipVersion + 1
  const page = await readFinishedOwnership(workspaceId, body.positionId, version < 2147483647 ? version + 1 : undefined)
  const row = page.rows[0]
  if (!row || row.version !== version) return undefined
  const { setContents, ...fields } = body
  if (contentKey(row.command.setContents) !== contentKey(setContents) ||
      (Object.keys(fields) as (keyof typeof fields)[]).some(key => fields[key] !== row.command[key])) throw new ContractFailure()
  return row
}

export async function recoverFinishedDraft(workspaceId: string, body: FinishedDraftCommand) {
  const version = body.expectedDraftVersion + 1
  const page = await readFinishedDrafts(workspaceId, body.positionId, version < 2147483647 ? version + 1 : undefined)
  const row = page.rows[0]
  if (!row || row.version !== version) return undefined
  if (row.commandId !== body.commandId || row.action !== body.action || row.offerId !== body.offerId ||
      row.stockRevision !== body.expectedRevision || row.inspectionVersion !== body.expectedInspectionVersion ||
      row.locationId !== body.locationId || row.locationCode !== body.confirmedLocationCode || row.reason !== body.reason ||
      row.catalogId !== body.catalogId || row.catalogRevision !== body.catalogRevision || row.currency !== body.currency ||
      row.unitPriceMinor !== body.unitPriceMinor || contentKey(row.setContents) !== contentKey(body.setContents)) throw new ContractFailure()
  return row
}

export async function recoverFinishedInspection(workspaceId: string, body: FinishedInspectionCommand) {
  const version = body.expectedInspectionVersion + 1
  const page = await readFinishedInspections(workspaceId, body.positionId, version < 2147483647 ? version + 1 : undefined)
  const row = page.rows[0]
  if (!row || row.version !== version) return undefined
  if (row.commandId !== body.commandId || row.stockRevision !== body.expectedRevision ||
      row.locationId !== body.locationId || row.locationCode !== body.confirmedLocationCode ||
      row.countedQuantity !== body.countedQuantity || row.assessment !== body.assessment ||
      row.observedContents?.includesBox !== body.observedContents?.includesBox ||
      row.observedContents?.includesInstructions !== body.observedContents?.includesInstructions ||
      row.closedReview !== body.closeReview || row.reason !== body.reason) throw new ContractFailure()
  return row
}

export async function readFinishedTransfers(workspaceId: string, positionId: string, before?: number) {
  const page = await read('finished-transfers/' + encodeURIComponent(positionId) + (before ? '?before=' + before : ''),
    valid.FinishedTransferHistory, { headers: { 'X-Workspace-Id': workspaceId } })
  const newest = Math.min(page.revision, (before ?? Infinity) - 1)
  checkDisposition(page.disposition, page.revision)
  if (page.positionId !== positionId || page.locationId === emptyId ||
      page.rows.length !== Math.min(25, newest - 1) ||
      page.nextBefore !== (newest > 26 ? newest - 24 : undefined)) throw new ContractFailure()
  const seen = new Set<string>()
  const newestDisposition = page.rows.find(row => row.disposition)
  if (page.disposition && page.disposition.revision <= newest && page.disposition.revision >= (page.rows.at(-1)?.revision ?? 2) &&
      (newestDisposition?.revision !== page.disposition.revision || newestDisposition.commandId !== page.disposition.commandId ||
        newestDisposition.disposition?.state !== page.disposition.state || newestDisposition.disposition?.lossId !== page.disposition.lossId))
    throw new ContractFailure()
  for (const [i, row] of page.rows.entries()) {
    const event = row.disposition
    if (event) {
      if (!!event.reducedOfferId !== (event.reducedDraftVersion !== undefined) ||
          (event.reducedOfferId && (event.reducedOfferId === emptyId || event.action !== 'loss'))) throw new ContractFailure()
      if (!page.disposition || row.revision > page.disposition.revision || event.referenceId === emptyId || event.lossId === emptyId ||
          (event.assessment !== 'match' && event.observedContents) ||
          (event.action !== 'recover' && (row.sourceLocationId !== row.destinationLocationId ||
            row.sourceLocationCode !== row.destinationLocationCode)) ||
          (event.action === 'loss' && (event.assessment !== 'missing' || event.state !== 'lost' || event.lossId !== row.commandId)) ||
          (event.action === 'recover' && (event.lossId !== event.referenceId || event.state === 'lost' ||
            event.assessment === 'missing' || (event.assessment !== 'match' && event.state !== 'quarantined'))) ||
          (event.action === 'release' && (event.assessment !== 'match' || event.state !== 'available')))
        throw new ContractFailure()
    }
    if (row.revision !== newest - i || row.commandId === emptyId || seen.has(row.commandId) ||
        row.correlationId === emptyId || row.sourceLocationId === emptyId || row.destinationLocationId === emptyId ||
        (!event && row.sourceLocationId === row.destinationLocationId) ||
        (i > 0 && row.destinationLocationId !== page.rows[i - 1].sourceLocationId) ||
        (row.revision === page.revision && row.destinationLocationId !== page.locationId)) throw new ContractFailure()
    seen.add(row.commandId)
  }
  return page
}

export async function recoverFinishedTransfer(workspaceId: string, body: FinishedTransferCommand) {
  const revision = body.expectedRevision + 1
  const page = await readFinishedTransfers(workspaceId, body.positionId, revision < 2147483647 ? revision + 1 : undefined)
  const row = page.rows[0]
  if (!row || row.revision !== revision) return undefined
  if (row.disposition || row.commandId !== body.commandId || row.sourceLocationId !== body.sourceLocationId ||
      row.destinationLocationId !== body.destinationLocationId || row.reason !== body.reason ||
      (row.inspectionVersion ?? 0) !== (body.expectedInspectionVersion ?? 0) ||
      row.sourceLocationCode !== body.confirmedSourceLocationCode ||
      row.destinationLocationCode !== body.confirmedDestinationLocationCode) throw new ContractFailure()
  return row
}

export async function recoverFinishedDisposition(workspaceId: string, body: FinishedDispositionCommand) {
  const revision = body.expectedRevision + 1
  const page = await readFinishedTransfers(workspaceId, body.positionId, revision < 2147483647 ? revision + 1 : undefined)
  const row = page.rows[0]
  if (!row || row.revision !== revision) return undefined
  const event = row.disposition
  if (!event || row.commandId !== body.commandId || row.sourceLocationId !== body.sourceLocationId ||
      row.destinationLocationId !== body.destinationLocationId || row.reason !== body.reason ||
      (row.inspectionVersion ?? 0) !== body.expectedInspectionVersion ||
      row.sourceLocationCode !== body.confirmedSourceLocationCode || row.destinationLocationCode !== body.confirmedDestinationLocationCode ||
      event.action !== body.action || event.referenceId !== body.referenceId || event.assessment !== body.assessment ||
      event.reducedOfferId !== body.reducedOfferId || event.reducedDraftVersion !== body.reducedDraftVersion ||
      contentKey(event.observedContents) !== contentKey(body.observedContents)) throw new ContractFailure()
  return row
}

export function verifyOpeningReservation(body: Schema['ProjectOpeningReservationCommand'], receipt: Schema['ProjectOpeningReservationReceipt']) {
  if (receipt.commandId !== body.commandId || receipt.entityId !== body.holdId ||
      receipt.revision !== body.expectedRevision + 1 || receipt.correlationId === emptyId) throw new ContractFailure()
  return receipt
}

export async function recoverOpeningReservation(workspaceId: string, body: Schema['ProjectOpeningReservationCommand']) {
  const evidence = await read('build-projects/' + encodeURIComponent(body.projectId) + '/opening-reservations/' +
    encodeURIComponent(body.commandId), valid.ProjectOpeningReservationEvidence, { headers: { 'X-Workspace-Id': workspaceId } })
  if ((Object.keys(body) as (keyof typeof body)[]).some(k => evidence.command[k] !== body[k])) throw new ContractFailure()
  for (const key of ['locationRevision', 'projectLocationId', 'projectLocationRevision', 'confirmedProjectBinCode', 'inspected'] as const)
    if ((body[key] ?? null) !== (evidence.command[key] ?? null)) throw new ContractFailure()
  return verifyOpeningReservation(body, evidence.receipt)
}

function verifyOpeningLink(body: Schema['ProjectOpeningLinkCommand'], receipt: Schema['ProjectOpeningLinkReceipt']) {
  if (receipt.commandId !== body.commandId || receipt.entityId !== body.claimId ||
      receipt.revision !== body.expectedRevision + 1 || receipt.correlationId === emptyId) throw new ContractFailure()
  return receipt
}

export async function recoverOpeningLink(workspaceId: string, body: Schema['ProjectOpeningLinkCommand']) {
  const evidence = await read('build-projects/' + encodeURIComponent(body.projectId) + '/opening-links/' +
    encodeURIComponent(body.commandId), valid.ProjectOpeningLinkEvidence, { headers: { 'X-Workspace-Id': workspaceId } })
  if ((Object.keys(body) as (keyof typeof body)[]).some(k => evidence.command[k] !== body[k])) throw new ContractFailure()
  return verifyOpeningLink(body, evidence.receipt)
}

export async function recoverCustody(workspaceId: string, body: Schema['ProjectCustodyCommand']) {
  const result = await read('build-projects/' + encodeURIComponent(body.projectId) + '/custody/' +
    encodeURIComponent(body.commandId), valid.ProjectCustodyEvidence, { headers: { 'X-Workspace-Id': workspaceId, 'X-BrickVault-Project-Use': '1' } })
  verifyCustodyReceipt(body, result.receipt)
  const { confirmedSourceLocationCode: source, confirmedDestinationLocationCode: destination, ...fields } = result.command
  if (fields.reviewedCatalogRevision !== body.reviewedCatalogRevision ||
      !sameLabel(source, body.confirmedSourceLocationCode) || !sameLabel(destination, body.confirmedDestinationLocationCode) ||
      (Object.keys(fields) as (keyof typeof fields)[]).some(key => fields[key] !== body[key]) ||
      (result.replacementHoldId === null) !== body.inspected || result.replacementHoldId === body.holdId)
    throw new ContractFailure()
  return result.receipt
}

function verifyProjectUseReceipt(body: ProjectUseCommand, receipt: Schema['ProjectUseReceipt']) {
  if (receipt.commandId !== body.commandId || receipt.entityId !== body.projectId ||
      receipt.kind !== 'project-use' || receipt.revision !== body.projectRevision + 1) throw new ContractFailure()
}

function verifyPostedSources({ materials, sources }: ProjectUseEvidence) {
  const currencies = new Set(materials.map(row => row.currency))
  const seen = new Set<string>()
  if (!currencies.size && !sources?.length) return
  if (!sources || sources.length !== currencies.size) throw new ContractFailure()
  for (const { currency, purchases, reason } of sources) {
    if (!currencies.delete(currency)) throw new ContractFailure()
    if (reason !== 'verified') {
      if (purchases.length) throw new ContractFailure()
      continue
    }
    const rows = materials.filter(row => row.currency === currency)
    if (!purchases.length || rows.some(row => row.itemCostMinor === null || row.untrackedMaterials || !row.adjustmentsComplete) ||
        sumMinor(purchases.map(p => p.itemCostMinor)) !== sumMinor(rows.map(row => row.itemCostMinor!)) ||
        sumMinor(purchases.map(p => p.adjustmentMinor)) !== sumMinor(rows.map(row => row.adjustmentMinor))) throw new ContractFailure()
    for (const purchase of purchases) {
      if (seen.has(purchase.purchaseId)) throw new ContractFailure()
      seen.add(purchase.purchaseId)
    }
  }
}

export async function readProjectUse(workspaceId: string, projectId: string, commandId: string, sources = false) {
  const evidence = await read('build-projects/' + encodeURIComponent(projectId) + '/use/' + encodeURIComponent(commandId),
    valid.ProjectUseEvidence, { headers: { 'X-Workspace-Id': workspaceId,
      ...(sources ? { 'X-BrickVault-Project-Sources': '1' } : {}) } })
  const { command, receipt, materials } = evidence
  verifyProjectUseReceipt(command, receipt)
  if (command.commandId !== commandId || command.projectId !== projectId || !validUseInputs(command) ||
      materials.length !== command.inputs.length) throw new ContractFailure()
  const expected = new Set(command.inputs.map(input => input.holdId))
  if (materials.some(row => !expected.delete(row.holdId))) throw new ContractFailure()
  const opening = evidence.openingMaterials ?? [], inputs = command.openingInputs ?? []
  if (opening.length !== inputs.length || opening.some((row, i) =>
    row.holdId !== inputs[i].holdId || row.currency !== 'USD' || scaledMinor(row.itemCostMinor) < 0n))
    throw new ContractFailure()
  const target = command.output, catalog = evidence.outputCatalog
  if (!!target !== !!catalog || (target && catalog && (!catalog.integrationEligible ||
      catalog.id !== target.catalogId || catalog.revision !== target.catalogRevision ||
      (catalog.itemType === 'set') !== !!target.setContents))) throw new ContractFailure()
  if (sources || evidence.sources) verifyPostedSources(evidence)
  return evidence
}

export async function recoverProjectUse(workspaceId: string, body: ProjectUseCommand) {
  const { command, receipt } = await readProjectUse(workspaceId, body.projectId, body.commandId)
  const a = command.output, b = body.output
  if (a?.catalogId !== b?.catalogId || a?.catalogRevision !== b?.catalogRevision || a?.locationId !== b?.locationId ||
      a?.confirmedLocationCode !== b?.confirmedLocationCode || a?.setContents?.includesBox !== b?.setContents?.includesBox ||
      a?.setContents?.includesInstructions !== b?.setContents?.includesInstructions ||
      command.projectRevision !== body.projectRevision || command.confirmed !== body.confirmed ||
      command.inputs.length !== body.inputs.length || command.inputs.some((input, index) => {
        const original = body.inputs[index]
        return input.holdId !== original.holdId || input.positionId !== original.positionId ||
          input.locationId !== original.locationId || input.purchaseId !== original.purchaseId ||
          input.confirmedLocationCode !== original.confirmedLocationCode ||
          input.expectedRevision !== original.expectedRevision || input.quantity !== original.quantity
      })) throw new ContractFailure()
  const posted = command.openingInputs ?? [], original = body.openingInputs ?? []
  if (posted.length !== original.length || posted.some((row, i) => {
    const input = original[i]
    return row.holdId !== input.holdId || row.expectedRevision !== input.expectedRevision ||
      row.positionId !== input.positionId || row.runId !== input.runId || row.locationId !== input.locationId ||
      row.locationRevision !== input.locationRevision || row.confirmedLocationCode !== input.confirmedLocationCode ||
      row.quantity !== input.quantity
  })) throw new ContractFailure()
  return receipt
}

function orderedUseInputs(inputs: { holdId: string }[]) {
  return inputs.every((input, index) => index === 0 || inputs[index - 1].holdId.toLowerCase() < input.holdId.toLowerCase())
}

function validUseInputs(body: ProjectUseCommand) {
  const opening = body.openingInputs ?? []
  const ids = [...body.inputs, ...opening].map(input => input.holdId.toLowerCase())
  return ids.length >= 1 && ids.length <= 2000 && new Set(ids).size === ids.length &&
    (!body.openingInputs || opening.length > 0) &&
    orderedUseInputs(body.inputs) && orderedUseInputs(opening)
}

export const addPartPath = 'receiving/intake/add-part'
const commands = {
  'project-opening-reservation': { path: 'build-projects/opening-reservations', valid: valid.ProjectOpeningReservationCommand },
  'project-opening-link': { path: 'build-projects/opening-links', valid: valid.ProjectOpeningLinkCommand },
  'project-custody': { path: 'build-projects/custody', valid: valid.ProjectCustodyCommand },
  'project-use': { path: 'build-projects/use', valid: (body: unknown) => valid.ProjectUseCommand(body) && validUseInputs(body) },
  'build-project': { path: 'build-projects', valid: valid.BuildProjectCommand },
  'location-capacity': {path:'locations/capacities',valid:valid.LocationCapacityCommand},
  'location-label': {path:'locations/labels',valid:valid.LocationLabelCommand},
  'location-archive': {path:'locations/archives',valid:valid.LocationArchiveCommand},
  quarantine: { path: 'inventory/quarantines', valid: valid.StockQuarantineCommand },
  'quarantine-release': { path: 'inventory/quarantine-releases', valid: valid.StockQuarantineReleaseCommand },
  'offer-withdrawal': { path: 'inventory/draft-backing-withdrawals', valid: valid.DraftBackingWithdrawalCommand },
  recount: { path: 'inventory/recounts/batches', valid: valid.RecountCommand },
  catalog: { path: 'catalog', valid: valid.CatalogCommand },
  location: { path: 'locations', valid: valid.LocationCommand },
  purchase: { path: 'receiving/purchases', valid: valid.PurchaseCommand },
  'invoice-component': { path: 'receiving/invoice-components', valid: valid.InvoiceComponentCommand },
  delivery: { path: 'receiving/deliveries', valid: valid.DeliveryCommand },
  'figure-bag': { path: 'receiving/intake/figures', valid: valid.FigureBagCommand },
  'figure-repair': { path: 'receiving/intake/figures/complete', valid: valid.FigureRepairCommand },
  'add-part': { path: addPartPath, valid: valid.AddPartCommand },
  putaway: { path: 'receiving/putaway', valid: valid.PutawayCommand },
  offer: { path: 'receiving/offers', valid: valid.OfferCommand },
  'pooled-offer': { path: 'receiving/pooled-offers', valid: valid.PooledOfferCommand },
  'sim-lot-bind': { path: 'marketplace/lot-ownership/bind', valid: valid.BindSimLotCommand },
  'sim-lot-retire': { path: 'marketplace/lot-ownership/retire', valid: valid.RetireSimLotCommand },
  'sim-order-lot-resolve': { path: 'marketplace/lot-ownership/resolve', valid: valid.ResolveSimOrderLotCommand },
  'customer-demand-hold-release': { path: 'marketplace/customer-demand/release-hold', valid: valid.ReleaseCustomerDemandHoldCommand },
  'set-inspection': { path: 'inventory/set-inspections', valid: valid.SetInspectionCommand },
  'shortage-closure': { path:'receiving/shortage-closures', valid: valid.StockShortageClosureCommand },
  'part-out': { path: 'receiving/part-outs', valid: valid.StockPartOutCommand },
  'stock-loss-recovery': { path:'receiving/stock-loss-recoveries',valid:valid.StockLossRecoveryCommand },
  'stock-loss': { path: 'receiving/stock-losses', valid: valid.StockLossCommand },
  count: { path: 'receiving/counts', valid: valid.StockCountCommand },
  'opening-count': { path: 'inventory/opening-counts', valid: validOpeningCount },
  hold: { path: 'receiving/holds', valid: valid.StockHoldCommand },
  'hold-release': { path: 'receiving/holds/release', valid: valid.StockHoldReleaseCommand },
  'finished-ownership': { path: 'finished-drafts/ownership', valid: valid.FinishedOwnershipCommand },
  'finished-draft': { path: 'finished-drafts', valid: (body: unknown) => valid.FinishedDraftCommand(body) &&
    (body.action === 'create') === (body.offerId === body.commandId) && body.reason === body.reason.trim() &&
    (body.action !== 'withdraw' || body.expectedDraftVersion > 0) },
  'finished-disposition': { path: 'finished-dispositions', valid: valid.FinishedDispositionCommand },
  'finished-inspection': { path: 'finished-inspections', valid: valid.FinishedInspectionCommand },
  'finished-transfer': { path: 'finished-transfers', valid: valid.FinishedTransferCommand },
  transfer: { path: 'receiving/transfers', valid: valid.TransferCommand }
}

export class ApiFailure extends Error {
  constructor(readonly status: number, readonly detail?: Schema['Error']) {
    super(detail?.message || 'The server could not complete the request.')
  }
}

export class ContractFailure extends Error {
  constructor() { super('This Workbench could not verify the server response. Check the application version.') }
}
function validOpeningCount(body: unknown): body is OpeningCountCommand {
  return valid.OpeningCountCommand(body) && validLabel(body.confirmedLocationCode) && !!body.reason.trim() &&
    (body.action === 'observe' ? body.countedQuantity !== null && body.shortageId === null && body.witnessId === null :
      body.countedQuantity === null && !!body.shortageId && !!body.witnessId && body.shortageId !== body.witnessId)
}
export function checkedAddPart(receipt: AddPartReceipt, body: AddPartBody): AddPartSaved {
  if (receipt.commandId !== body.commandId || receipt.purchaseId !== body.purchaseId ||
      receipt.purchaseRevision !== body.expectedRevision + (body.draftPrice ? 3 : 2) || Boolean(receipt.offerId) !== Boolean(body.draftPrice))
    throw new ContractFailure()
  return { commandId: receipt.commandId, entityId: receipt.deliveryId, revision: receipt.purchaseRevision,
    correlationId: receipt.correlationId, kind: 'add-part', addPart: receipt }
}

type FigureSaved = {
  commandId: string; entityId: string; correlationId: string; revision: number
  kind: 'figure-bag' | 'figure-repair'; figure: Schema['FigureResult']
}
export class InvalidCommand extends Error {}

async function request(path: string, options: RequestInit = {}) {
  if (window.location.protocol !== 'https:') throw new Error('Open the private HTTPS address to connect.')
  const timeout = AbortSignal.timeout(15000)
  const response = await fetch('/api/v1/' + path, {
    ...options, cache: 'no-store', mode: 'same-origin', credentials: 'same-origin', redirect: 'error',
    signal: options.signal ? AbortSignal.any([options.signal, timeout]) : timeout,
    headers: { Accept: 'application/json', ...options.headers, 'X-BV-Bin-Locks': '1', 'X-BV-Storage-Rules': '1',
      'X-BrickVault-Price-Scale': '1', 'X-BrickVault-Receipt-Precision': '1',
      'X-BrickVault-Set-Contents': '1', 'X-BrickVault-Finished-Stock': '1', 'X-BrickVault-Finished-Inspections': '1',
      'X-BrickVault-Finished-Drafts': '1', 'X-BrickVault-Finished-Ownership': '1', 'X-BrickVault-Finished-Buyers': '3',
      'X-BrickVault-Finished-Return-Review': '1', 'X-BrickVault-Finished-Return-Bins': '1', 'X-BrickVault-Finished-Postage': '1', 'X-BrickVault-Handoff-Labels': '1', 'X-BrickVault-Finished-Fulfillment': '3', 'X-BrickVault-Finished-Dispositions': '1', 'X-BrickVault-Project-Opening-Custody': '1',
      'X-BrickVault-Finished-Handoff': '1', 'X-BrickVault-Finished-Returns': '1',
      'X-BrickVault-Project-Opening-Use': '1', 'X-BrickVault-Project-Opening-Finished': '1',
      'X-BrickVault-Invoice-Components': '1', 'X-BrickVault-Invoice-Allocation': '1',
      'X-BrickVault-Buyer-Demand': '1', 'X-BrickVault-Fulfillment-Stock': '1' }
  })
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null)
    throw new ApiFailure(response.status, valid.Error(body) ? body : undefined)
  }
  return response
}

async function validatedBody<T>(response: Response, guard: (value: unknown) => value is T) {
  const data: unknown = await response.json().catch(() => null)
  if (!guard(data)) throw new ContractFailure()
  return data
}

export async function read<T>(path: string, guard: (value: unknown) => value is T, options?: RequestInit) {
  return validatedBody(await request(path, options), guard)
}

export async function readWithCapabilities<T>(path: string, guard: (value: unknown) => value is T, options: RequestInit) {
  const response = await request(path, options)
  return { value: await validatedBody(response, guard), supports: (name: string) => capability(response, name) }
}

async function readWithOfferSources<T>(path: string, guard: (value: unknown) => value is T) {
  const response = await request(path + '&pooledOffers=true')
  return { value: await validatedBody(response, guard), supported: capability(response, 'X-BrickVault-Pooled-Offers'),
    setContentsSupported: capability(response, 'X-BrickVault-Set-Contents'), response }
}

function capability(response: Response, name: string) {
  const version = response.headers.get(name)
  if (version !== null && version !== '1') throw new ContractFailure()
  return version === '1'
}
function verifyPositionContents(layer: StockPosition['layer'], supported: boolean) {
  const sameIdentity = layer.catalogRevision === layer.currentCatalog.revision
  const set = layer.currentCatalog.itemType === 'set'
  if ((layer.setContents && (!supported || (sameIdentity && !set))) ||
      (set && !layer.setContents && layer.freeToBackQuantity > 0)) throw new ContractFailure()
}
function openingMills(value: string) {
  // Opening costs are declared in USD to the thousandth. Allow insignificant
  // trailing zeroes without rounding a finer amount into the declaration.
  if (!/^(?:0|[1-9]\d{0,15})(?:\.\d{1,3}0*)?$/.test(value)) throw new ContractFailure()
  return scaledMinor(value)
}
export const emptyId = '00000000-0000-0000-0000-000000000000'
function checkPosition(positions: Set<string>, positionId: string) {
  const key = positionId.toLowerCase()
  if (!uuid.test(key) || key === emptyId || positions.has(key)) throw new ContractFailure()
  positions.add(key)
}
function verifyBinStock(page: BinTransferSnapshot, id: string, supported: boolean) {
  if (page.location.id !== id || id === emptyId || page.openingInventory?.length === 0) throw new ContractFailure()
  const positions = new Set<string>()
  let physical = 0, backed = 0, unbacked = 0, available = 0
  for (const { layer, backing } of page.positions) {
    checkPosition(positions, layer.placementId)
    verifyPositionContents(layer, supported)
    if (layer.currentCatalog.id !== layer.catalogId || layer.quantity !== layer.backedQuantity + layer.unbackedQuantity ||
        layer.freeToBackQuantity + (layer.quarantinedQuantity ?? 0) > layer.unbackedQuantity ||
        backing.reduce((sum, offer) => sum + offer.quantity, 0) !== layer.backedQuantity ||
        new Set(backing.map(offer => offer.offerId)).size !== backing.length) throw new ContractFailure()
    physical += layer.quantity
    backed += layer.backedQuantity
    unbacked += layer.unbackedQuantity
    available += layer.freeToBackQuantity
  }
  physical += verifyOpeningRows(page.openingInventory ?? [], positions, id, page.location.code)
  if (page.finishedInventory?.length === 0) throw new ContractFailure()
  for (const row of page.finishedInventory ?? []) {
    checkFinished(row, positions)
    if (row.buyer?.toteCode || row.locationId !== id || row.binCode !== page.location.code) throw new ContractFailure()
    physical++
  }
  if (physical !== page.physicalOnHand || backed !== page.backedQuantity ||
      unbacked !== page.unbackedQuantity || available !== page.freeToBackQuantity) throw new ContractFailure()
}
export function verifyOpeningRows(opening: Schema['FinancialOpeningPosition'][], positions: Set<string>,
                           locationId?: string, binCode?: string) {
  // One admitted snapshot has a single declared rate. Picked and packed
  // pieces remain reserved but do not count toward bin occupancy.
  let physical = 0
  const rate = opening.length ? openingMills(opening[0].unitCost) : 0n
  for (const row of opening) {
    checkPosition(positions, row.positionId)
    const { originalQuantity, openQuantity, binQuantity, shippedQuantity, buildQuantity, customerQuantity, unclaimedQuantity } = row
    const used = row.consumedQuantity ?? 0
    if ((row.consumedQuantity !== undefined) !== (row.consumedItemCost !== undefined) ||
        !Number.isSafeInteger(used) || used < 0 || (row.projectId && used > 0) ||
        openingMills(row.consumedItemCost ?? '0') !== rate * BigInt(used)) throw new ContractFailure()
    const validId = (id: string) => uuid.test(id) && id !== emptyId
    const bins = row.projectBins ?? []
    const away = bins.reduce((total, b) => total + b.quantity, 0)
    if (row.projectBins && (!bins.length || new Set(bins.map(b => b.holdId)).size !== bins.length ||
        bins.some(b => !validId(b.holdId) || b.holdId === row.positionId || !validId(b.projectId) ||
          !validId(b.locationId) || b.locationId === row.locationId || !/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,47}$/.test(b.binCode) ||
          !Number.isSafeInteger(b.quantity) || b.quantity < 1))) throw new ContractFailure()
    if (row.projectId !== undefined || row.sourcePositionId !== undefined) {
      if (!row.projectId || !validId(row.projectId) || !row.sourcePositionId || !validId(row.sourcePositionId) ||
          row.sourcePositionId === row.positionId || row.countShortageOpen || bins.length ||
          originalQuantity !== binQuantity || buildQuantity !== binQuantity) throw new ContractFailure()
    }
    if (!uuid.test(row.runId) || row.runId === emptyId || row.runId !== opening[0].runId ||
        !uuid.test(row.locationId) || row.locationId === emptyId || !/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,47}$/.test(row.binCode) ||
        (locationId && row.locationId !== locationId) || (binCode && row.binCode !== binCode) || !row.itemNumber.trim() ||
        (row.countShortageOpen !== undefined && row.countShortageOpen !== true) ||
        !/^[1-9]\d{0,18}$/.test(row.inventoryId) || BigInt(row.inventoryId) > 9223372036854775807n ||
        [row.colorId, originalQuantity, openQuantity, binQuantity, shippedQuantity, buildQuantity, customerQuantity, unclaimedQuantity]
          .some(n => !Number.isInteger(n) || n < 0 || n > 2147483647) ||
        originalQuantity < 1 || originalQuantity !== openQuantity + shippedQuantity + used ||
        openQuantity !== buildQuantity + customerQuantity + unclaimedQuantity ||
        away > buildQuantity || binQuantity + away > openQuantity || binQuantity + away < buildQuantity + unclaimedQuantity ||
        row.currency !== 'USD' || rate < 1n || rate >= 1000000000n || openingMills(row.unitCost) !== rate ||
        openingMills(row.originalItemCost) !== rate * BigInt(originalQuantity) ||
        openingMills(row.remainingItemCost) !== rate * BigInt(openQuantity) ||
        openingMills(row.shippedItemCost) !== rate * BigInt(shippedQuantity)) throw new ContractFailure()
    physical += binQuantity
  }
  return physical
}
type OpeningCountQuery = { before?: number; commandId?: never } | { commandId: string; before?: never }
function verifyOpeningCounts(page: OpeningCountPage, positionId: string, { before, commandId }: OpeningCountQuery) {
  const { position, events, revision, openShortageId } = page
  verifyOpeningRows([position], new Set())
  if (position.positionId !== positionId || !!position.countShortageOpen !== !!openShortageId ||
      (openShortageId && !revision)) throw new ContractFailure()
  const ids = new Set<string>(), commands = new Set<string>()
  for (const [index, row] of events.entries()) {
    checkPosition(ids, row.id)
    checkPosition(commands, row.commandId)
    if (row.positionId !== positionId || row.runId !== position.runId || row.locationId !== position.locationId ||
        row.movementVersion > page.movementVersion || row.locationRevision > page.locationRevision ||
        (row.movementVersion === page.movementVersion && row.ledgerQuantity !== position.binQuantity) ||
        !validLabel(row.locationCode) || row.revision > revision || !row.reason.trim() ||
        (commandId && row.commandId !== commandId) || (before !== undefined && row.revision >= before) ||
        (row.revision === revision && row.openShortageId !== openShortageId)) throw new ContractFailure()
    if (row.action === 'close') {
      if (row.revision < 3 || row.countedQuantity !== null || !row.shortageId || !row.witnessId ||
          row.shortageId === row.witnessId || row.openShortageId !== null)
        throw new ContractFailure()
    } else if (row.countedQuantity === null || row.shortageId !== null || row.witnessId !== null ||
        (row.countedQuantity < row.ledgerQuantity && !row.openShortageId) ||
        (row.revision === 1 && row.openShortageId !== (row.countedQuantity < row.ledgerQuantity ? row.id : null)))
      throw new ContractFailure()
    const newer = events[index - 1]
    if (newer && (newer.revision !== row.revision + 1 || newer.movementVersion < row.movementVersion ||
        newer.locationRevision < row.locationRevision)) throw new ContractFailure()
    if (newer?.action === 'close' && (newer.witnessId !== row.id || newer.shortageId !== row.openShortageId ||
        row.countedQuantity !== row.ledgerQuantity || newer.ledgerQuantity !== row.ledgerQuantity ||
        newer.movementVersion !== row.movementVersion || newer.locationRevision !== row.locationRevision))
      throw new ContractFailure()
    if (newer?.action === 'observe' && newer.openShortageId !== (row.openShortageId ??
        (newer.countedQuantity! < newer.ledgerQuantity ? newer.id : null))) throw new ContractFailure()
  }
  if (!page.complete) return
  if (commandId) {
    if (events.length !== 1 || page.nextBefore !== null) throw new ContractFailure()
  } else {
    const first = before === undefined ? revision : Math.min(revision, before - 1)
    if (events.length !== Math.min(first, 25) || (first && events[0].revision !== first) ||
        page.nextBefore !== (first > 25 ? events.at(-1)?.revision : null)) throw new ContractFailure()
  }
}
function checkFinished(row: Schema['FinishedPosition'], positions: Set<string>) {
  checkPosition(positions, row.positionId)
  checkDisposition(row.disposition)
  if (row.buyer && (!isMarketplaceId(row.buyer.orderId) || !isMarketplaceId(row.buyer.inventoryId) ||
      (row.buyer.parcelLabel && !row.buyer.toteCode) || row.buyer.bindingId === emptyId || row.draft?.action !== 'create')) throw new ContractFailure()
  if (!row.catalog.integrationEligible || row.locationId === emptyId || row.projectId === emptyId ||
      (row.disposition?.state === 'lost' && row.inspection?.current) ||
      (row.catalog.itemType === 'set') !== !!row.setContents) throw new ContractFailure()
}
function verifyRegister(page: StockPage, query: StockQuery) {
  const opening = page.opening?.rows ?? []
  if (page.opening && query.itemType && query.itemType !== 'part') throw new ContractFailure()
  const positions = new Set<string>()
  const bins = new Map<string, string>()
  let receiptUnits = 0
  for (const { layer, location } of page.rows) {
    checkPosition(positions, layer.placementId)
    if ((query.locationId && query.locationId !== location.id) ||
        (query.itemType && query.itemType !== layer.currentCatalog.itemType) ||
        (bins.has(location.id) && bins.get(location.id) !== location.code)) throw new ContractFailure()
    bins.set(location.id, location.code)
    receiptUnits += layer.quantity
  }
  const openingUnits = verifyOpeningRows(opening, positions, query.locationId)
  const term = query.q?.trim().toLowerCase()
  for (const row of opening) {
    const id = row.positionId
    const exact = term === id || term === id.replaceAll('-', '') || term === '{' + id + '}' || term === '(' + id + ')'
    if ((bins.has(row.locationId) && bins.get(row.locationId) !== row.binCode) ||
        (!row.binQuantity && !exact && query.positionId !== id)) throw new ContractFailure()
    bins.set(row.locationId, row.binCode)
  }
  const finished = page.finished?.rows ?? []
  // An older server can ignore the new filter and return a perfectly valid stock page.
  // Only display a review count when the response confirms the narrower scope.
  if (!!query.finishedReview !== !!page.finishedReview || !!query.finishedExceptions !== !!page.finishedExceptions)
    throw new ContractFailure()
  const lost = page.finished?.matchingLost ?? 0
  const shownLost = finished.filter(row => row.disposition?.state === 'lost').length
  if ((!query.finishedExceptions && !query.positionId && (shownLost || lost)) ||
      (query.finishedExceptions && (page.opening || page.rows.length ||
        page.matchingPositions !== (page.finished?.matchingPositions ?? 0) || page.matchingUnits !== page.matchingPositions - lost ||
        finished.some(row => row.disposition?.state !== 'lost' && row.disposition?.state !== 'quarantined' &&
          !(row.returnOrderId && row.inspection?.reviewRequired))))) throw new ContractFailure()
  if (query.finishedReview && (page.opening || page.rows.length ||
      page.matchingPositions !== (page.finished?.matchingPositions ?? 0) || page.matchingUnits !== page.matchingPositions ||
      finished.some(row => !row.inspection?.current || !row.inspection.reviewRequired))) throw new ContractFailure()
  for (const row of finished) {
    checkFinished(row, positions)
    if ((query.positionId && query.positionId !== row.positionId) ||
        (query.locationId && (query.locationId !== row.locationId || row.buyer?.toteCode)) ||
        (query.itemType && row.catalog.itemType !== query.itemType) ||
        (bins.has(row.locationId) && bins.get(row.locationId) !== row.binCode)) throw new ContractFailure()
    bins.set(row.locationId, row.binCode)
  }
  // All stock origins share one cursor and page limit.
  let last = ''
  for (const ids of [page.rows.map(row => row.layer.placementId), opening.map(row => row.positionId), finished.map(row => row.positionId)]) {
    let prior = query.after ?? ''
    for (const id of ids) {
      if (id !== id.toLowerCase() || id <= prior) throw new ContractFailure()
      prior = id
      if (id > last) last = id
    }
  }
  const limit = query.limit ?? 25
  if (positions.size > limit || (page.nextAfter !== null && (page.nextAfter !== last || positions.size !== limit)))
    throw new ContractFailure()
  if (!page.complete) return
  const allShown = !query.after && !page.nextAfter
  function checkTotals(total: number, units: number, shown: number, inBins: number) {
    if (!Number.isSafeInteger(total) || !Number.isSafeInteger(units) || total < shown || units < inBins ||
        (total === shown && units !== inBins) || (allShown && total !== shown)) throw new ContractFailure()
  }
  const count = page.opening?.matchingPositions ?? 0, units = page.opening?.matchingUnits ?? 0
  checkTotals(count, units, opening.length, openingUnits)
  const projectPositions = page.opening?.matchingProjectPositions ?? 0
  const checkedOutHere = opening.filter(row => row.projectId).length
  if (!Number.isSafeInteger(projectPositions) || projectPositions < checkedOutHere ||
      projectPositions > count - opening.length + checkedOutHere) throw new ContractFailure()
  const built = page.finished?.matchingPositions ?? 0
  if (!Number.isSafeInteger(lost) || lost < shownLost || lost > built) throw new ContractFailure()
  checkTotals(built, built - lost, finished.length, finished.length - shownLost)
  checkTotals(page.matchingPositions - count - built, page.matchingUnits - units - (built - lost), page.rows.length, receiptUnits)
  if (!Number.isSafeInteger(page.matchingPositions) || !Number.isSafeInteger(page.matchingUnits) ||
      (page.nextAfter && page.matchingPositions <= positions.size)) throw new ContractFailure()
}
function recountCursor(after: string) {
  const params = new URLSearchParams({limit: '25'})
  if (after) params.set('after', after)
  return '?' + params
}
function verifyRecountTarget(target: RecountTarget) {
  const { opening, purchaseId, purchaseRevision, purchaseReference, deliveryReference, itemName,
    locationId, locationCode, locationRevision, catalogRevision, quantity } = target
  const receiptFields = [purchaseId, purchaseRevision, purchaseReference, deliveryReference]
  if (!opening && !purchaseId) {
    // A selection can include an unknown position. It carries no stock facts.
    if ([...receiptFields, itemName, locationId, locationCode, locationRevision, catalogRevision, quantity]
      .some(value => value !== null)) throw new ContractFailure()
    return
  }
  if (!itemName?.trim() || !locationId || !uuid.test(locationId) || locationId === emptyId || !locationCode || !validLabel(locationCode) ||
      !catalogRevision || !locationRevision || quantity === null || quantity > 2147483647) throw new ContractFailure()
  if (opening) {
    if (receiptFields.some(value => value !== null) || !uuid.test(opening.runId) || opening.runId === emptyId || itemName !== opening.itemNumber ||
        !/^[1-9]\d{0,18}$/.test(opening.inventoryId) || BigInt(opening.inventoryId) > 9223372036854775807n ||
        [opening.countRevision, opening.movementVersion, opening.colorId].some(n => !Number.isInteger(n) || n < 0 || n > 2147483647))
      throw new ContractFailure()
  } else if (purchaseId === emptyId || !purchaseRevision || purchaseReference === null || deliveryReference === null)
    throw new ContractFailure()
}
function verifyRecountPage(page: RecountPreviewPage | RecountQueuePage | RecountBatchPage, after: string) {
  let last = after
  for (const row of page.rows) {
    const target = 'target' in row ? row.target : row
    const id = target.positionId
    if (!uuid.test(id) || id === emptyId || id !== id.toLowerCase() || id <= last) throw new ContractFailure()
    last = id
    verifyRecountTarget(target)
  }
  const count = page.rows.length
  if (count > 25 || (page.nextAfter !== null && (count !== 25 || page.nextAfter !== last))) throw new ContractFailure()
  if (page.complete && (!Number.isSafeInteger(page.total) || page.total < count ||
      (page.nextAfter && page.total <= count) || (!after && !page.nextAfter && page.total !== count))) throw new ContractFailure()
}
function checkedPreview(page: RecountPreviewPage, input: RecountPreviewRequest, after = '') {
  verifyRecountPage(page, after)
  if (page.previewId !== input.previewId || page.mode !== input.scope || page.locationId !== input.locationId ||
      page.q !== input.q || page.itemType !== input.itemType ||
      page.rows.some(row => (row.opening && (!input.includeOpening || (input.itemType && input.itemType !== 'part'))) ||
        (input.locationId && row.locationId !== input.locationId) || (input.scope === 'matching' && !row.locationId))) throw new ContractFailure()
  if (input.scope === 'selected') {
    // Frozen selections are ordered by canonical UUID in PostgreSQL, independent of click order.
    const ids = [...input.positionIds].sort()
    const start = after ? ids.indexOf(after) + 1 : 0
    const end = start + page.rows.length
    if ((after && !start) || page.rows.some((row, i) => row.positionId !== ids[start + i]) ||
        (page.complete && (page.total !== ids.length || !!page.nextAfter !== (end < ids.length)))) throw new ContractFailure()
  }
  return page
}

function invalidTimelineEvent(event: TimelineEvent) {
  if (event.kind === 'figure-input') return event.quantity < 1 || event.physicalDelta !== -event.quantity ||
    event.reservedDelta !== 0 || event.offerBackedDelta !== 0
  if (event.kind === 'set-inspection') return event.quantity < 1 || event.reservedDelta !== 0 || event.offerBackedDelta !== 0 ||
    (event.relatedPositionId ? Math.abs(event.physicalDelta) !== event.quantity : event.physicalDelta !== 0)
  if (event.kind==='part-out' || event.kind==='part-out-output') return !event.transformationId ||
    event.physicalDelta!==(event.kind==='part-out' ? -event.quantity : event.quantity) || event.quantity<1 ||
    event.reservedDelta!==0 || event.offerBackedDelta!==0
  if (event.kind==='stock-loss-recovery') return !event.postingId || event.quantity < 1 ||
    (event.physicalDelta !== event.quantity && !(event.relatedPositionId && event.physicalDelta === 0)) ||
    event.reservedDelta !== 0 || event.offerBackedDelta !== 0 || (event.quarantineDelta ?? 0) < 0 || (event.quarantineDelta ?? 0) > event.physicalDelta
  if (event.kind==='shortage-closure') return !event.caseId || !event.observationId || event.quantity!==event.ledgerQuantityAtWitness ||
    event.physicalDelta!==0 || event.reservedDelta!==0 || event.offerBackedDelta!==0
  return event.kind === 'offer-withdrawal' && (!event.offerId || event.physicalDelta !== 0 || event.reservedDelta !== 0 ||
    event.offerBackedDelta !== -event.quantity || event.quantity < 1)
}

function verifyDraftBalance(page: DraftBackingPage | DraftOfferHistory, bin: string, position: string) {
  const layer = page.position.layer
  if (page.position.location.id !== bin || layer.placementId !== position || (page.complete &&
      (page.physicalOnHand !== layer.quantity || page.offerBackedQuantity !== layer.backedQuantity ||
       page.unavailableQuantity === undefined || page.unavailableQuantity !== layer.quarantinedQuantity ||
       page.heldQuantity + (page.buyerReservedQuantity ?? 0) + page.unavailableQuantity + page.sellableQuantity !== page.physicalOnHand ||
       page.withheldQuantity + page.offerBackedQuantity !== page.sellableQuantity ||
       page.freeToBackQuantity !== layer.freeToBackQuantity || page.freeToBackQuantity > page.withheldQuantity))) throw new ContractFailure()
  const offers = 'offers' in page ? page.offers : [page.offer]
  if (offers.some(o => o.totalOfferBackedQuantity < o.backedQuantity || o.backedQuantity > page.offerBackedQuantity ||
      (o.canWithdraw && (page.hasOpenShortage || o.authority !== 'internal-unpublished' || !o.backedQuantity)))) throw new ContractFailure()
}
function verifyRecoveryTotals(row: {lostQuantity:number; allocatedLostItemCostMinor:number|null; recoveryTotals?:Schema['DeliveryRecoveryTotals']}) {
  const totals=row.recoveryTotals
  if (!totals || totals.grossLostQuantity-totals.recoveredQuantity!==row.lostQuantity) throw new ContractFailure()
  const gross=totals.grossAllocatedItemCostMinor, restored=totals.restoredItemCostMinor
  if (row.allocatedLostItemCostMinor===null ? gross!==null || restored!==null :
      gross===null || restored===null ||
      scaledMinor(gross)!==sumMinor([restored, row.allocatedLostItemCostMinor])) throw new ContractFailure()
}
function recoveryPath(bin:string,position:string,posting:string) {
  return 'receiving/bins/'+encodeURIComponent(bin)+'/positions/'+encodeURIComponent(position)+'/posted-loss/'+encodeURIComponent(posting)
}
function costConserved(original:number|null, restored:number|null, remaining:number|null) {
  return original===null ? restored===null && remaining===null :
    restored!==null && remaining!==null && scaledMinor(original)===sumMinor([restored, remaining])
}
const draftPath = (position: string) => 'inventory/positions/' + encodeURIComponent(position) + '/draft-backing'
function verifyLimit(limit:number|null) {return limit===null || (Number.isSafeInteger(limit) && limit>0)}
function verifyCapacityEvent(event:CapacityReceipt['event']) {
  if (!verifyLimit(event.pieceLimit) || !verifyLimit(event.previousPieceLimit) || !Number.isSafeInteger(event.physicalQuantity) ||
      !Number.isSafeInteger(event.positionCount) || event.positionCount>event.physicalQuantity) throw new ContractFailure()
}
function verifyRegistryRow(row:RegistryRow) {
  const c=row.capacity
  if (!c || !verifyLimit(c.pieceLimit) || c.remainingQuantity!==(c.pieceLimit===null ? null : Math.max(0,c.pieceLimit-row.physicalQuantity)) ||
      c.overCapacityQuantity!==(c.pieceLimit===null ? 0 : Math.max(0,row.physicalQuantity-c.pieceLimit))) throw new ContractFailure()
  if (row.archived !== (row.archivedAt!==null) || row.archived !== (row.archiveEventId!==null) ||
      !Number.isSafeInteger(row.physicalQuantity) || !Number.isSafeInteger(row.positionCount) ||
      row.positionCount>row.physicalQuantity) throw new ContractFailure()
}

function validOrderSweep(sweep: OrderDiscoverySweepSummary) {
  const { scopes, status, finishedAt } = sweep
  return scopes.length === 2 && !scopes[0].filed && scopes[1].filed &&
    (status === 'unfinished') === (finishedAt === null) &&
    (status === 'complete') === scopes.every(scope => scope.status === 'read') &&
    scopes.every(scope => {
      if (scope.status === 'read') return scope.orderCount !== null && scope.observedAt !== null && scope.reason === null
      return scope.orderCount === null && (status === 'unfinished' || scope.status !== 'pending')
    })
}

export const api = {
  async customerDemand(workspaceId: string, orderId: string) {
    const page = await read('marketplace/orders/' + encodeURIComponent(orderId) + '/customer-demand', valid.CustomerDemandPage,
      { headers: { 'X-Workspace-Id': workspaceId, 'X-BrickVault-Project-Holds': '1' } })
    if (!isMarketplaceId(orderId) || page.orderId !== orderId || new Set(page.lines.map(line => line.inventoryId)).size !== page.lines.length)
      throw new ContractFailure()
    for (const line of page.lines) {
      if (!isMarketplaceId(line.inventoryId)) throw new ContractFailure()
      if (line.finished && (line.shippedQuantity || line.finished.positionId === emptyId || line.finished.locationId === emptyId ||
          (line.finished.parcelLabel && !line.finished.toteCode) || (line.finished.toteCode && !line.finished.reserved) ||
          !line.bindingId || line.bindingId === emptyId || !line.offerId || line.offerId === emptyId ||
          line.positions.length || line.selectionToken !== null || line.backedQuantity !== Number(line.finished.reserved)))
        throw new ContractFailure()
      if (line.shortfallQuantity !== Math.max(0, line.quantity - line.backedQuantity - (line.shippedQuantity ?? 0)) ||
          line.protectedQuantity < line.backedQuantity || (line.status === 'active' && line.protectedQuantity !== line.quantity) ||
          (!line.finished && line.status === 'active' && line.positions.reduce((total, position) => total + position.buyerReservedQuantity, 0) !== line.backedQuantity) ||
          (line.selectionToken !== null && (line.status !== 'active' || !line.shortfallQuantity)) ||
          new Set(line.positions.map(position => position.positionId)).size !== line.positions.length ||
          line.positions.some(position => position.buyerReservedQuantity > position.totalBuyerReservedQuantity ||
            position.totalBuyerReservedQuantity > position.physicalQuantity ||
            Boolean(position.shortageId) !== Boolean(position.observationId) ||
            Boolean(position.observationId) !== (position.observedQuantity !== null) ||
            position.projectHolds.some(hold => hold.project && (hold.project.revision > hold.project.currentRevision ||
              hold.project.originalName !== hold.purpose)) ||
            position.projectHolds.some(hold => hold.minimumReleaseQuantity !== null &&
              (hold.minimumReleaseQuantity < 1 || hold.minimumReleaseQuantity > hold.remainingQuantity)) ||
            new Set(position.projectHolds.map(hold => hold.id)).size !== position.projectHolds.length) ||
          (line.lastHoldRelease?.project && line.lastHoldRelease.project.revision > line.lastHoldRelease.project.currentRevision) ||
          (line.lastHoldRelease?.reviewedProject && (!line.lastHoldRelease.project ||
            line.lastHoldRelease.reviewedProject.revision < line.lastHoldRelease.project.revision ||
            line.lastHoldRelease.reviewedProject.revision > line.lastHoldRelease.project.currentRevision)) ||
          (line.lastHoldRelease && line.lastHoldRelease.allocatedQuantity > line.lastHoldRelease.quantity)) throw new ContractFailure()
    }
    return page
  },
  async lotOwnership(workspaceId: string, inventoryId: string, offerId?: string) {
    const params = new URLSearchParams({ inventoryId })
    if (offerId) params.set('offerId', offerId)
    const page = await read('marketplace/lot-ownership?' + params, valid.LotOwnershipPage,
      { headers: { 'X-Workspace-Id': workspaceId } })
    if (page.inventoryId !== inventoryId || (page.lot && (page.lot.inventoryId !== inventoryId || !page.sweepId || !page.observedAt)) ||
        (page.offer && page.offer.id !== offerId) || (page.selectionToken && (!page.lot || !page.offer)) ||
        page.bindings.some(binding => binding.inventoryId !== inventoryId || binding.lot.inventoryId !== inventoryId ||
          binding.offerId !== binding.offer.id) || page.bindings.filter(binding => !binding.retiredAt).length > 1) throw new ContractFailure()
    return page
  },
  async orderLotOwnership(workspaceId: string, orderId: string, revision: number) {
    const path = 'marketplace/orders/' + encodeURIComponent(orderId) + '/revisions/' + revision + '/lot-ownership'
    const page = await read(path, valid.OrderLotOwnershipPage, { headers: { 'X-Workspace-Id': workspaceId } })
    if (page.orderId !== orderId || page.revision !== revision ||
        new Set(page.lines.map(line => line.inventoryId)).size !== page.lines.length ||
        page.lines.some(line => (line.binding && line.binding.inventoryId !== line.inventoryId) ||
          (line.state === 'resolved' && (!line.resolution || !line.binding || line.resolution.bindingId !== line.binding.id)) ||
          (line.resolution?.state === 'resolved' && line.state !== 'resolved'))) throw new ContractFailure()
    return page
  },
  async orderRevisions(workspaceId: string, orderId: string, revision?: number) {
    const path = 'marketplace/orders/' + encodeURIComponent(orderId) + '/revisions'
    const page = await read(path + (revision === undefined ? '' : '?revision=' + revision),
      valid.OrderRevisionPage, { headers: { 'X-Workspace-Id': workspaceId } })
    const { selected, previous, revisions, latestAttempt, openReview } = page
    const expected = revision ?? revisions[0]?.revision
    if (page.orderId !== orderId || (selected?.revision !== expected) ||
        (previous?.revision !== (selected && selected.revision > 1 ? selected.revision - 1 : undefined)) ||
        (latestAttempt && latestAttempt.orderId !== orderId) ||
        (openReview && (openReview.orderId !== orderId || !['review', 'interrupted'].includes(openReview.status))) ||
        page.attempts.some(attempt => attempt.orderId !== orderId) ||
        revisions.some((row, index) => index > 0 && row.revision !== revisions[index - 1].revision - 1)) throw new ContractFailure()
    for (const detail of [selected, previous]) {
      if (!detail) continue
      const summary = revisions.find(row => row.revision === detail.revision)
      if (summary ? summary.simulatorRevision !== detail.simulatorRevision || summary.requestId !== detail.requestId ||
          summary.observedAt !== detail.observedAt || summary.status !== detail.status || summary.batchCount !== detail.batchCount ||
          summary.uniqueCount !== detail.uniqueCount || summary.totalCount !== detail.totalCount :
          !revisions.length || detail.revision >= revisions.at(-1)!.revision) throw new ContractFailure()
      if (detail.lines.length !== detail.uniqueCount || new Set(detail.lines.map(line => line.inventoryId)).size !== detail.uniqueCount)
        throw new ContractFailure()
      let batch = 0, ordinal = 0, quantity = 0
      detail.lines.sort((a, b) => a.batch - b.batch || a.line - b.line)
      for (const line of detail.lines) {
        if (line.batch === batch + 1) { batch++; ordinal = 0 }
        if (line.batch !== batch || line.line !== ++ordinal) throw new ContractFailure()
        quantity += line.quantity
      }
      if (batch !== detail.batchCount || quantity !== detail.totalCount) throw new ContractFailure()
    }
    return page
  },
  async orderDiscovery(workspaceId: string, before = '', contents: OrderContentsFilter = 'all') {
    const params = new URLSearchParams({ limit: '25', contents })
    if (before) params.set('before', before)
    const page = await read('marketplace/order-discovery?' + params,
      valid.OrderDiscoveryPage, { headers: { 'X-Workspace-Id': workspaceId } })
    const { latestComplete, latestAttempt, orders, nextBefore } = page
    if ((latestComplete && (!latestAttempt || latestComplete.status !== 'complete' || !validOrderSweep(latestComplete))) ||
        (latestAttempt && (!validOrderSweep(latestAttempt) ||
          (latestAttempt.status === 'complete' && latestAttempt.id !== latestComplete?.id))) ||
        (!latestAttempt && orders.length) ||
        (nextBefore !== null && nextBefore !== orders.at(-1)?.orderId)) throw new ContractFailure()
    let previous = before ? BigInt(before) : undefined
    for (const order of orders) {
      const id = BigInt(order.orderId)
      if (id > 9223372036854775807n || (previous !== undefined && id >= previous)) throw new ContractFailure()
      if (!order.contents || (contents === 'review' && !order.contents.openReview) ||
        (contents === 'awaiting' && order.contents.acceptedRevision !== null)) throw new ContractFailure()
      previous = id
    }
    return page
  },
  async marketplaceAdmission(workspaceId: string) {
    return read('marketplace/admission', valid.MarketplaceAdmissionStatus, { headers: { 'X-Workspace-Id': workspaceId } })
  },
  async publication(workspaceId: string, offerId?: string, before = '') {
    const query = new URLSearchParams()
    if (offerId) query.set('offerId', offerId)
    // Bound the number of full event histories rendered at once.
    query.set('limit', '25')
    if (before) query.set('before', before)
    const page = await read('marketplace/publication?' + query, valid.PublicationPage, { headers: { 'X-Workspace-Id': workspaceId } })
    if ((page.nextBefore && page.nextBefore !== page.rows.at(-1)?.id) ||
        new Set(page.rows.map(row => row.id)).size !== page.rows.length ||
        page.rows.some(row => (offerId && row.offerId !== offerId) ||
          row.fenced !== (row.id === page.activeFence?.id))) throw new ContractFailure()
    return page
  },
  async publicationRequest(workspaceId: string, id: string) {
    const row = await read('marketplace/publication/' + encodeURIComponent(id), valid.PublicationRow,
      { headers: { 'X-Workspace-Id': workspaceId } })
    if (row.id !== id) throw new ContractFailure()
    return row
  },
  async publicationReceipt(workspaceId: string, commandId: string) {
    const row = await read('marketplace/publication/commands/' + encodeURIComponent(commandId), valid.PublicationRow,
      { headers: { 'X-Workspace-Id': workspaceId } })
    if (!row.events.some(event => event.commandId === commandId)) throw new ContractFailure()
    return row
  },
  async recentPublicationIssuerClosures(workspaceId: string) {
    return read('marketplace/publication/issuer-closures', valid.PublicationIssuerClosureIndex,
      { headers: { 'X-Workspace-Id': workspaceId } })
  },
  async publicationIssuerClosure(workspaceId: string, id: string) {
    const result = await read('marketplace/publication/issuer-closures/' + encodeURIComponent(id), valid.PublicationIssuerClosurePage,
      { headers: { 'X-Workspace-Id': workspaceId } })
    if (result.closure && (result.closure.commandId !== id || result.evidence)) throw new ContractFailure()
    return result
  },
  async closePublicationIssuer(workspaceId: string, csrf: string, id: string, command: PublicationIssuerClosureCommand) {
    const result = await read('marketplace/publication/issuer-closures/' + encodeURIComponent(id), valid.PublicationIssuerClosure, {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf, 'X-Workspace-Id': workspaceId },
      body: JSON.stringify(command)
    })
    if (result.commandId !== id || result.reconciliationId !== command.reconciliationId || result.reason !== command.reason)
      throw new ContractFailure()
    return result
  },
  async publicationPreview(workspaceId: string, offerId: string) {
    const preview = await read('marketplace/publication/preview?offerId=' + encodeURIComponent(offerId),
      valid.PublicationPreview, { headers: { 'X-Workspace-Id': workspaceId } })
    if (preview.offerId !== offerId || preview.offer.id !== offerId) throw new ContractFailure()
    return preview
  },
  async publicationCommand(workspaceId: string, csrf: string, input: PublicationIntent | PublicationResolution, intentId?: string) {
    const path = intentId ? 'marketplace/publication/' + encodeURIComponent(intentId) + '/resolve' : 'marketplace/publication/intents'
    const row = await read(path, valid.PublicationRow, {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf, 'X-Workspace-Id': workspaceId },
      body: JSON.stringify(input)
    })
    if (row.id !== (intentId ?? input.commandId) ||
        ('offerId' in input && (row.offerId !== input.offerId || row.operation !== input.operation)) ||
        !row.events.some(event => event.commandId === input.commandId && event.operatorReason === input.reason))
      throw new ContractFailure()
    return row
  },
  async inventoryReconciliations(workspaceId: string, before = '') {
    const query = before ? '?' + new URLSearchParams({ before }) : ''
    const result = await read('marketplace/inventory-reconciliation' + query,
      valid.InventoryReconciliationPage, { headers: { 'X-Workspace-Id': workspaceId } })
    if ((result.latestComplete && (result.latestComplete.status !== 'complete' || result.latestComplete.inventoryId !== null)) ||
        new Set(result.attempts.map(attempt => attempt.id)).size !== result.attempts.length ||
        (result.nextBefore && result.nextBefore !== result.attempts.at(-1)?.id)) throw new ContractFailure()
    return result
  },
  async inventoryReconciliation(workspaceId: string, id: string, after = '') {
    const query = after ? '?' + new URLSearchParams({ after }) : ''
    const result = await read('marketplace/inventory-reconciliation/' + encodeURIComponent(id) + query,
      valid.InventoryReconciliationDetail, { headers: { 'X-Workspace-Id': workspaceId } })
    const complete = result.attempt.status === 'complete' && result.attempt.inventoryId === null
    if (result.attempt.id !== id || result.scopes.map(scope => scope.scope).join('') !== 'YSBCNR' ||
        result.scopes.some(scope => (scope.quantity !== null) !== complete || (scope.lotCount !== null) !== complete) ||
        (result.nextAfter && result.nextAfter !== result.lots.at(-1)?.inventoryId)) throw new ContractFailure()
    let previous = BigInt(after || '0')
    for (const lot of result.lots) {
      const inventoryId = BigInt(lot.inventoryId)
      if (inventoryId <= previous ||
          (result.attempt.inventoryId !== null && (lot.inventoryId !== result.attempt.inventoryId ||
            result.attempt.targetStatus !== 'observed'))) throw new ContractFailure()
      previous = inventoryId
    }
    return result
  },
  async requestInventoryReconciliation(workspaceId: string, csrf: string, command: InventoryReconciliationCommand) {
    const result = await read('marketplace/inventory-reconciliation', valid.InventoryReconciliationAttempt, {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf, 'X-Workspace-Id': workspaceId },
      body: JSON.stringify(command)
    })
    if (result.id !== command.commandId || result.inventoryId !== command.inventoryId) throw new ContractFailure()
    return result
  },
  async inventoryObservations(workspaceId: string, before = '') {
    const page = await read('marketplace/observations' + (before ? '?before=' + encodeURIComponent(before) : ''),
      valid.InventoryObservationPage, { headers: { 'X-Workspace-Id': workspaceId } })
    if (!page.attempts.every(validSweep) ||
        (page.latestComplete && (page.latestComplete.status !== 'complete' || !validSweep(page.latestComplete))) ||
        (!page.latestComplete && page.attempts.some(attempt => attempt.status === 'complete')) ||
        new Set(page.attempts.map(attempt => attempt.id)).size !== page.attempts.length ||
        (page.nextBefore && page.nextBefore !== page.attempts.at(-1)?.id)) throw new ContractFailure()
    return page
  },
  async inventorySweep(workspaceId: string, id: string) {
    if (!/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(id)) throw new ContractFailure()
    const detail = await read('marketplace/observations/' + encodeURIComponent(id), valid.InventorySweepDetail,
      { headers: { 'X-Workspace-Id': workspaceId } })
    if (detail.attempt.id !== id || !validSweep(detail.attempt) || !validSweepLots(detail)) throw new ContractFailure()
    return detail
  },
  async lotReadback(workspaceId: string, sweepId: string, after = '') {
    const params = new URLSearchParams({ sweepId })
    if (after) params.set('after', after)
    const page = await read('marketplace/lot-readback?' + params, valid.LotReadbackPage,
      { headers: { 'X-Workspace-Id': workspaceId } })
    if (!page.attempt || page.attempt.id !== sweepId || !validSweep(page.attempt) ||
        (page.nextAfter !== null && page.nextAfter !== page.rows.at(-1)?.inventoryId)) throw new ContractFailure()
    let previous = BigInt(after || '0')
    for (const row of page.rows) {
      const id = BigInt(row.inventoryId)
      if (id <= previous || (row.lot && row.lot.inventoryId !== row.inventoryId) ||
          (row.state === 'matched' && (!row.lot || row.issues.length || page.attempt.status !== 'complete')))
        throw new ContractFailure()
      previous = id
    }
    return page
  },
  async offerTargetPreview(workspaceId: string, offerId: string, destination: OfferTargetPreview['destination'], quantity: number) {
    const params = new URLSearchParams({ destination, quantity: String(quantity) })
    const preview = await read('receiving/offers/' + encodeURIComponent(offerId) + '/target-preview?' + params,
      valid.OfferTargetPreview, { headers: { 'X-Workspace-Id': workspaceId } })
    const reasons = new Set(preview.reasons)
    if (preview.workspaceId !== workspaceId || preview.offerId !== offerId || preview.destination !== destination ||
        preview.requestedQuantity !== quantity || reasons.size !== preview.reasons.length ||
        reasons.has('quantity_exceeds_backing') !== (quantity > preview.totalBackedQuantity)) throw new ContractFailure()
    if (quantity > 0 && reasons.size) {
      if (preview.publicQuantity !== null || preview.stockroomQuantity !== null || preview.withheldQuantity !== null)
        throw new ContractFailure()
    } else if (preview.publicQuantity !== (destination === 'public' ? quantity : 0) ||
        preview.stockroomQuantity !== (destination === 'stockroom' ? quantity : 0) ||
        preview.withheldQuantity !== preview.totalBackedQuantity - quantity) throw new ContractFailure()
    return preview
  },
  async confirmPooledOffer(command: Extract<ReceivingCommand, {kind:'pooled-offer'}>, csrf: string) {
    const body = command.body
    const sources = [body, ...body.additionalSources].map(source => [
      source.purchaseId.toLowerCase(), source.expectedRevision,
      source.backing.map(row => [row.placementId.toLowerCase(), row.quantity])
    ])
    const contents = body.setContents ? [body.setContents.includesBox, body.setContents.includesInstructions] : null
    const fields = ['brickvault.pooled-offer.v1', body.commandId.toLowerCase(), body.catalogId.toLowerCase(),
      body.expectedCatalogRevision, body.currency, body.unitPriceMinor, contents, sources]
    const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(fields)))
    const digest = Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('')
    const response = await request('receiving/pooled-offers/' + encodeURIComponent(body.commandId) + '/confirmation',
      {method:'POST', headers:{'X-CSRF-Token':csrf, 'X-Workspace-Id':command.workspaceId, 'X-BrickVault-Command-Digest':digest}})
    if (response.status === 204) {
      if (response.headers.get('X-BrickVault-Settled-Digest') !== digest) throw new ContractFailure()
      return undefined
    }
    const receipt = await validatedBody(response, valid.ReceivingReceipt)
    if (receipt.kind !== 'offer' || receipt.commandId !== body.commandId || receipt.revision !== body.expectedRevision+1)
      throw new ContractFailure()
    return receipt
  },
  async registryPage(after='') {
    const params=new URLSearchParams({limit:'100',capacity:'true'})
    if (after) params.set('after',after)
    const page=await read('locations/registry?'+params,valid.LocationRegistryPage)
    page.rows.forEach(verifyRegistryRow)
    if (page.nextAfter && page.rows.at(-1)?.location.id!==page.nextAfter) throw new ContractFailure()
    return page
  },
  async lookupLabel(label:string) {
    const page=await read('locations/lookup?'+new URLSearchParams({label,capacity:'true'}),valid.LocationLabelLookup)
    verifyRegistryRow(page.bin)
    if (!sameLabel(label,page.matchedLabel) || page.isCanonical!==sameLabel(page.matchedLabel,page.bin.location.code)) throw new ContractFailure()
    return page
  },
  async binRegistry(id:string,labelAfter='',eventAfter='') {
    const params=new URLSearchParams({labelLimit:'25',eventLimit:'25',capacity:'true'})
    if (labelAfter) params.set('labelAfter',labelAfter)
    if (eventAfter) params.set('eventAfter',eventAfter)
    const page=await read('locations/'+encodeURIComponent(id)+'/registry?'+params,valid.LocationRegistrySnapshot)
    verifyRegistryRow(page.bin)
    if (page.bin.location.id!==id || page.labels.some(l=>l.isCanonical!==sameLabel(l.label,page.bin.location.code))) throw new ContractFailure()
    return page
  },
  async registryReceipt(id:string,selector:{eventId:string}|{commandId:string}) {
    const page=await read('locations/'+encodeURIComponent(id)+'/registry/receipts?'+new URLSearchParams(selector),valid.LocationRegistryEvidence)
    if (page.locationId!==id || ('eventId' in selector ? page.event.id!==selector.eventId : page.event.commandId!==selector.commandId)) throw new ContractFailure()
    return page
  },
  async capacity(id:string,after='') {
    const params=new URLSearchParams({limit:'25'})
    if(after)params.set('after',after)
    const page=await read('locations/'+encodeURIComponent(id)+'/capacity?'+params,valid.LocationCapacitySnapshot)
    verifyRegistryRow(page.bin)
    page.events.forEach(verifyCapacityEvent)
    if(page.bin.location.id!==id || (page.nextAfter && page.nextAfter!==page.events.at(-1)?.id) ||
       new Set(page.events.map(e=>e.id)).size!==page.events.length)throw new ContractFailure()
    return page
  },
  async capacityReceipt(id:string,selector:{commandId:string}|{eventId:string}) {
    const page=await read('locations/'+encodeURIComponent(id)+'/capacity/receipts?'+new URLSearchParams(selector),valid.LocationCapacityEvidence)
    verifyCapacityEvent(page.event)
    if(page.locationId!==id || ('commandId' in selector ? page.event.commandId!==selector.commandId : page.event.id!==selector.eventId))throw new ContractFailure()
    return page
  },
  session: () => read('session', valid.Session),
  signIn(password: string) {
    const bytes = new TextEncoder().encode('operator:' + password)
    const basic = btoa(Array.from(bytes, byte => String.fromCharCode(byte)).join(''))
    return read('session', valid.Session, { method: 'POST', headers: { Authorization: 'Basic ' + basic } })
  },
  async signOut(csrf: string) {
    await request('session', { method: 'DELETE', headers: { 'X-CSRF-Token': csrf } })
  },
  async workspace(allAudit = false) {
    const response = await request(allAudit ? 'workspace?audit=all' : 'workspace')
    const workspace = await validatedBody(response, valid.Workspace)
    if (!capability(response,'X-BrickVault-Invoice-Components') && workspace.audit.some(row => row.kind === 'invoice-component'))
      throw new ContractFailure()
    return workspace
  },
  async positions(query: StockQuery, workspaceId?: string) {
    if ((query.finishedReview || query.finishedExceptions) && !workspaceId) throw new ContractFailure()
    const params = new URLSearchParams({ quarantine: 'true' })
    for (const [key, value] of Object.entries(query))
      if (value !== undefined && value !== '') params.set(key, String(value))
    if (workspaceId !== undefined) params.set('opening', 'true')
    const response = await request('inventory/positions?' + params,
      workspaceId !== undefined ? { headers: { 'X-Workspace-Id': workspaceId } } : {})
    const page = await validatedBody(response, valid.StockRegisterPage)
    const supported = capability(response, 'X-BrickVault-Set-Contents')
    for (const {layer} of page.rows) verifyPositionContents(layer, supported)
    if (workspaceId !== undefined) verifyRegister(page, query)
    else if (page.opening || page.finishedReview || page.finishedExceptions) throw new ContractFailure()
    const finishedDraftsSupported = capability(response, 'X-BrickVault-Finished-Drafts')
    if (!finishedDraftsSupported && page.finished?.rows.some(row => row.draft)) throw new ContractFailure()
    return { ...page, finishedDraftsSupported }
  },
  positionMovements(id: string, after: string) {
    const query = new URLSearchParams({ limit: '25' })
    if (after) query.set('after', after)
    return read('inventory/positions/' + encodeURIComponent(id) + '/movements?' + query, valid.PositionMovementPage)
  },
  async receiptLot(id: string, positionAfter: string, eventAfter: string) {
    const query = new URLSearchParams({ positionLimit: '25', eventLimit: '25', quarantine: 'true', withdrawals: 'true', closures:'true', recoveries:'true', partOuts:'true', buyerDemand:'true' })
    if (positionAfter) query.set('positionAfter', positionAfter)
    if (eventAfter) query.set('eventAfter', eventAfter)
    const response = await request('inventory/receipt-lots/' + encodeURIComponent(id) + '?' + query)
    const lot = await validatedBody(response, valid.StockReceiptLot)
    const supportsContents = capability(response,'X-BrickVault-Set-Contents')
    for (const {layer} of lot.positions) verifyPositionContents(layer, supportsContents)
    if (!supportsContents && lot.events.some(({event}) => event.kind === 'set-inspection' ||
        (event.kind === 'stock-loss-recovery' && event.relatedPositionId))) throw new ContractFailure()
    if (lot.deliveryId !== id || lot.positions.some(p => p.layer.deliveryId !== id || p.layer.purchaseId !== lot.purchaseId))
      throw new ContractFailure()
    if (lot.complete) {
      if (!lot.partOut) throw new ContractFailure()
      const pageEligible = lot.positions.reduce((sum, row) => sum + row.layer.freeToBackQuantity, 0)
      if (pageEligible > lot.freeToBackQuantity ||
          (!positionAfter && !lot.nextPositionAfter && pageEligible !== lot.freeToBackQuantity)) throw new ContractFailure()
      verifyRecoveryTotals(lot)
    }
    if (lot.complete && (lot.receivedQuantity !== lot.unplacedQuantity + lot.positionedQuantity + lot.lostQuantity + (lot.partOut?.consumedQuantity ?? 0) + (lot.fulfillment?.outsideBinQuantity ?? 0) + (lot.fulfillment?.netShippedQuantity ?? 0) ||
        lot.currentOnHandQuantity !== lot.unplacedQuantity + lot.positionedQuantity + (lot.fulfillment?.outsideBinQuantity ?? 0) ||
        lot.positionCount < lot.positions.length ||
        lot.freeToBackQuantity + lot.heldQuantity + (lot.buyerReservedQuantity ?? 0) + lot.offerBackedQuantity > lot.positionedQuantity ||
        (lot.itemCostMinor === null
          ? lot.allocatedLostItemCostMinor !== null || lot.remainingItemCostMinor !== null
          : lot.allocatedLostItemCostMinor === null || lot.remainingItemCostMinor === null ||
            scaledMinor(lot.itemCostMinor) !== sumMinor([lot.allocatedLostItemCostMinor, lot.remainingItemCostMinor,
              lot.partOut?.consumedItemCostMinor ?? 0, lot.fulfillment?.netShippedItemCostMinor ?? 0]))))
      throw new ContractFailure()
    for (const row of lot.events) {
      const event = row.event
      if (invalidTimelineEvent(event) || event.kind === 'transfer-in' ||
          ((event.kind === 'set-inspection' || event.kind === 'stock-loss-recovery') && event.relatedPositionId === row.positionId) ||
          (event.kind === 'transfer-out' && (event.id !== event.relatedPositionId || event.relatedPositionId === row.positionId ||
            !event.relatedLocationId || !event.relatedLocationCode || !event.locationCodeAtEvent ||
            event.physicalDelta !== 0 || event.offerBackedDelta !== 0 || row.transferBackedQuantity > event.quantity)) ||
          (event.kind !== 'transfer-out' && row.transferBackedQuantity !== 0) ||
          (event.kind === 'count' && event.id !== event.observationId) ||
          (event.kind === 'stock-loss' && event.id !== event.postingId)) throw new ContractFailure()
    }
    return lot
  },
  async positionTimeline(id: string, after: string, previous?: StockPosition, buyerAfter?: string) {
    const query = new URLSearchParams({ limit: '25', quarantine: 'true', withdrawals: 'true', closures:'true', recoveries:'true', partOuts:'true' })
    if (after) query.set('after', after)
    if (buyerAfter) query.set('buyerAfter', buyerAfter)
    const response = await request('inventory/positions/' + encodeURIComponent(id) + '/timeline?' + query)
    const page = await validatedBody(response, valid.StockPositionTimeline)
    const supportsContents = capability(response,'X-BrickVault-Set-Contents')
    verifyPositionContents(page.position.layer, supportsContents)
    if (!supportsContents && page.events.some(event => event.kind === 'set-inspection' ||
        (event.kind === 'stock-loss-recovery' && event.relatedPositionId))) throw new ContractFailure()
    const position = page.position
    if (page.positionId !== id || position.layer.placementId !== id || page.originPlacementId !== position.originPlacementId ||
        page.purchaseId !== position.layer.purchaseId || page.deliveryId !== position.layer.deliveryId ||
        page.location.id !== position.location.id || page.location.revision !== position.location.revision ||
        page.location.code !== position.location.code || page.location.name !== position.location.name ||
        position.layer.catalogId !== position.layer.currentCatalog.id) throw new ContractFailure()
    if (previous && (position.originPlacementId !== previous.originPlacementId || position.location.id !== previous.location.id ||
        position.layer.purchaseId !== previous.layer.purchaseId || position.layer.deliveryId !== previous.layer.deliveryId ||
        position.layer.catalogId !== previous.layer.catalogId || position.location.revision < previous.location.revision)) throw new ContractFailure()
    for (const event of page.events) {
      if (invalidTimelineEvent(event) || event.locationId !== page.location.id ||
          (event.kind === 'count' && (event.id !== event.observationId || event.ledgerQuantityAtWitness === null)) ||
          (event.kind === 'stock-loss' && event.id !== event.postingId)) throw new ContractFailure()
      if (event.kind === 'transfer-in' || event.kind === 'transfer-out') {
        const destinationId = event.kind === 'transfer-in' ? id : event.relatedPositionId
        if (!event.relatedPositionId || event.relatedPositionId === id || !event.relatedLocationCode ||
            !event.locationCodeAtEvent || !event.relatedLocationId || event.relatedLocationId === page.location.id ||
            event.id !== destinationId) throw new ContractFailure()
      } else if (event.kind==='part-out-output') {
        if (!event.relatedPositionId || event.relatedPositionId===id || !event.relatedLocationId || !event.relatedLocationCode) throw new ContractFailure()
      } else if (event.kind==='set-inspection' || event.kind==='stock-loss-recovery') {
        if (event.relatedPositionId===id || event.relatedLocationId || event.relatedLocationCode) throw new ContractFailure()
      } else if (event.relatedPositionId) throw new ContractFailure()
    }
    return page
  },
  async quarantine(bin: string, position: string, after = '') {
    const response = await request('inventory/positions/' + encodeURIComponent(position) + '/quarantine' + recountCursor(after) + '&lossAttribution=true&recoveries=true&partOuts=true')
    const result = await validatedBody(response, valid.StockQuarantineSnapshot)
    const layer = result.position.layer
    verifyPositionContents(layer, capability(response,'X-BrickVault-Set-Contents'))
    if (result.position.location.id !== bin || layer.placementId !== position || layer.currentCatalog.id !== layer.catalogId ||
        (result.complete && (result.onHandQuantity !== layer.quantity || result.offerBackedQuantity !== layer.backedQuantity ||
          result.sellableQuantity + result.heldQuantity + (result.buyerReservedQuantity ?? 0) + result.quarantinedQuantity !== result.onHandQuantity ||
          result.offerBackedQuantity > result.sellableQuantity ||
          result.availableToQuarantineQuantity > result.sellableQuantity - result.offerBackedQuantity ||
          result.quarantines.some(q => q.lostQuantity === undefined || q.quantity !== q.remainingQuantity + q.releasedQuantity + q.lostQuantity)))) throw new ContractFailure()
    return result
  },
  async quarantineReceipt(bin: string, position: string, selector: { receiptId:string } | { commandId:string }) {
    const result = await read('inventory/positions/' + encodeURIComponent(position) + '/quarantine/receipts?' +
      new URLSearchParams({...selector,recoveries:'true',partOuts:'true'}), valid.StockQuarantineEvidence)
    if (result.positionId !== position || result.location.id !== bin || result.recordedCatalog.id !== result.catalogId ||
        result.recordedCatalog.revision !== result.catalogRevision || ('receiptId' in selector ? selector.receiptId !== result.id : selector.commandId !== result.commandId) ||
        (result.kind === 'quarantine' ? result.id !== result.quarantineId || result.inspectionResult !== null :
          result.id === result.quarantineId || result.inspectionResult !== 'passed')) throw new ContractFailure()
    return result
  },
  async draftBacking(bin: string, position: string, after: string) {
    const { value: result, supported, setContentsSupported } = await readWithOfferSources(draftPath(position) + recountCursor(after) + '&quarantine=true', valid.DraftBackingSnapshot)
    verifyPositionContents(result.position.layer, setContentsSupported)
    if (!setContentsSupported && result.offers.some(offer => offer.setContents)) throw new ContractFailure()
    if (!supported && result.offers.some(offer => offer.totalOfferBackedQuantity > 1_000_000)) throw new ContractFailure()
    verifyDraftBalance(result,bin,position)
    return result
  },
  async setPosition(position: string) {
    const response = await request('inventory/positions/' + encodeURIComponent(position) + '/set-contents')
    const result = await validatedBody(response, valid.SetPositionContents)
    if (!capability(response,'X-BrickVault-Set-Contents') || result.positionId !== position ||
        result.freeToClassifyQuantity > result.physicalQuantity) throw new ContractFailure()
    return result
  },
  async setInspection(position: string, selector: { inspectionId: string } | { commandId: string }) {
    const response = await request('inventory/positions/' + encodeURIComponent(position) + '/set-inspection-receipt?' + new URLSearchParams(selector))
    const receipt = await validatedBody(response, valid.SetInspectionEvidence)
    if (!capability(response,'X-BrickVault-Set-Contents') || (receipt.positionId !== position && receipt.resultPositionId !== position) ||
        ('inspectionId' in selector ? receipt.id !== selector.inspectionId : receipt.commandId !== selector.commandId) ||
        receipt.quantity > receipt.priorPhysicalQuantity) throw new ContractFailure()
    return receipt
  },
  async draftOfferHistory(bin: string, position: string, offer: string, after: string, buyerAfter?: string) {
    const { value: result, supported, setContentsSupported } = await readWithOfferSources(draftPath(position) + '/' + encodeURIComponent(offer) + '/history' + recountCursor(after) + '&quarantine=true' + (buyerAfter ? '&buyerAfter=' + encodeURIComponent(buyerAfter) : ''), valid.DraftBackingHistory)
    verifyPositionContents(result.position.layer, setContentsSupported)
    if (result.offer.setContents && !setContentsSupported) throw new ContractFailure()
    verifyDraftBalance(result,bin,position)
    if (result.offer.offerId !== offer || (!supported && result.offer.totalOfferBackedQuantity > 1_000_000)) throw new ContractFailure()
    return { ...result, pooledOffersSupported: supported }
  },
  async withdrawalReceipt(bin: string, position: string, selector: { receiptId:string } | { commandId:string }) {
    const { value: result, supported, setContentsSupported } = await readWithOfferSources(draftPath(position) + '/receipts?' + new URLSearchParams(selector), valid.DraftBackingWithdrawalEvidence)
    if (result.setContents && !setContentsSupported) throw new ContractFailure()
    if (!supported && result.priorTotalOfferBackedQuantity > 1_000_000) throw new ContractFailure()
    if (result.positionId !== position || result.location.id !== bin ||
        ('receiptId' in selector ? result.id !== selector.receiptId : result.commandId !== selector.commandId) ||
        result.quantity !== result.priorBackedQuantity - result.remainingBackedQuantity ||
        result.quantity !== result.priorTotalOfferBackedQuantity - result.remainingTotalOfferBackedQuantity ||
        result.remainingBackedQuantity > result.remainingTotalOfferBackedQuantity) throw new ContractFailure()
    return result
  },
  async freezeRecount(input: RecountPreviewRequest, workspaceId: string, csrf: string) {
    const page = await read('inventory/recounts/previews', valid.RecountPreviewPage, {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf, 'X-Workspace-Id': workspaceId },
      body: JSON.stringify(input)
    })
    return checkedPreview(page, input)
  },
  async recountPreview(workspaceId: string, input: RecountPreviewRequest, after: string) {
    const page = await read('inventory/recounts/previews/' + encodeURIComponent(input.previewId) + recountCursor(after),
      valid.RecountPreviewPage, { headers: { 'X-Workspace-Id': workspaceId } })
    return checkedPreview(page, input, after)
  },
  async recountBatch(workspaceId: string, id: string, after = '') {
    const page = await read('inventory/recounts/batches/' + encodeURIComponent(id) + recountCursor(after),
      valid.RecountBatchPage, { headers: { 'X-Workspace-Id': workspaceId } })
    verifyRecountPage(page, after)
    if (page.batchId !== id || id === emptyId || page.total !== page.queued + page.changed + page.alreadyQueued + page.unavailable ||
        page.rows.some(r => (r.outcome === 'queued' && r.queueBatchId !== id) ||
          (r.outcome === 'already-queued' && (!r.queueBatchId || r.queueBatchId === id)) ||
          r.queueBatchId === emptyId || r.observationId === emptyId || r.observationCommandId === emptyId ||
          (r.taskState && !r.target.quantity) ||
          (Boolean(r.queueBatchId) !== Boolean(r.taskState)) ||
          ((r.outcome === 'changed' || r.outcome === 'unavailable') && r.taskState !== null) ||
          (Boolean(r.observationId) !== (r.taskState === 'witnessed')) ||
          ((r.observationCommandId !== undefined) !== (!!r.target.opening && r.taskState === 'witnessed'))))
      throw new ContractFailure()
    return page
  },
  async recountQueue(workspaceId: string, after: string) {
    const page = await read('inventory/recounts/queue' + recountCursor(after), valid.RecountQueuePage,
      { headers: { 'X-Workspace-Id': workspaceId } })
    verifyRecountPage(page, after)
    if (page.rows.some(row => row.batchId === emptyId || !row.target.quantity)) throw new ContractFailure()
    return page
  },
  recountBatches: (workspaceId: string, after: string) => read('inventory/recounts/batches' + recountCursor(after),
    valid.RecountBatchList, { headers: { 'X-Workspace-Id': workspaceId } }),
  async adjustmentReview(binId: string, positionId: string, caseId: string, after = '', workspaceId?: string) {
    const params = new URLSearchParams({ limit: '25', quarantine:'true', draftEligibility:'true' })
    if (workspaceId) params.set('projectCustody', 'true')
    if (after) params.set('after', after)
    const result = await read('receiving/bins/' + encodeURIComponent(binId) + '/positions/' +
      encodeURIComponent(positionId) + '/shortages/' + encodeURIComponent(caseId) + '/adjustment-review?' + params,
      valid.StockAdjustmentReview, workspaceId ? { headers: { 'X-Workspace-Id': workspaceId } } : undefined)
    const needsAttribution = (result.quarantinedQuantity ?? 0) > 0 && result.candidateLossQuantity > 0
    if (result.location.id !== binId || result.positionId !== positionId || result.caseId !== caseId ||
        (result.projectCustody && (!workspaceId || result.projectCustody.remainingQuantity > result.protectedProjectQuantity)) ||
        (result.complete && (result.offers.some(offer => typeof offer.draftReductionEligible !== 'boolean') ||
          result.quarantinedQuantity === undefined || result.quarantineBlocksLoss === undefined ||
          (result.offerCapacityAfterLoss === null) !== needsAttribution ||
          (result.minimumOfferBackingReduction === null) !== needsAttribution)) ||
        result.latestObservation.positionId !== positionId || result.latestObservation.purchaseId !== result.purchaseId ||
        result.latestObservation.locationId !== binId) throw new ContractFailure()
    return result
  },
  async partOutReview(source:string,quantity:number,after='') {
    const query=new URLSearchParams({quantity:String(quantity),limit:'25'})
    if (after) query.set('after',after)
    const setCostHeader = 'X-BrickVault-Part-Out-Set-Cost'
    const response=await request('inventory/positions/'+encodeURIComponent(source)+'/part-out-review?'+query,
      { headers: { [setCostHeader]: '1' } })
    const page=await validatedBody(response,valid.StockPartOutReview)
    const layer=page.position.layer
    const setContentsSupported=capability(response,'X-BrickVault-Set-Contents')
    const setCostExpected=capability(response,setCostHeader) && page.selectionAvailable &&
      layer.currentCatalog.itemType==='set' && layer.currentCatalog.revision===layer.catalogRevision
    verifyPositionContents(layer,setContentsSupported)
    if ((page.complete && !!page.setCost!==setCostExpected) || layer.placementId!==source || layer.catalogId!==layer.currentCatalog.id || page.requestedQuantity!==quantity ||
        (page.complete && (layer.quarantinedQuantity===undefined ||
         page.availableQuantity!==(page.hasOpenShortage ? 0 : layer.quantity-page.heldQuantity-(page.buyerReservedQuantity ?? 0)-layer.backedQuantity-layer.quarantinedQuantity) ||
         page.selectionAvailable!==(quantity<=page.availableQuantity) ||
         (!page.selectionAvailable && page.sourceItemCostMinor!==null)))) throw new ContractFailure()
    return { ...page, setCost: page.complete ? page.setCost : undefined, setContentsSupported }
  },
  async partOutReceipt(source:string,selector:{partOutId:string}|{commandId:string},outputAfter='',residualAfter='',limit=25) {
    const query=new URLSearchParams({...selector,outputLimit:String(limit),residualLimit:String(limit)})
    if (outputAfter) query.set('outputAfter',outputAfter)
    if (residualAfter) query.set('residualAfter',residualAfter)
    const response=await request('inventory/positions/'+encodeURIComponent(source)+'/part-out-receipt?'+query)
    const page=await validatedBody(response,valid.StockPartOutEvidence)
    if (page.outputs.some(o=>o.setContents && o.recordedCatalog.itemType!=='set') ||
        (!capability(response,'X-BrickVault-Set-Contents') && page.outputs.some(o=>o.setContents))) throw new ContractFailure()
    if (page.sourcePositionId!==source || ('partOutId' in selector ? page.id!==selector.partOutId : page.commandId!==selector.commandId) ||
        page.recordedSourceCatalog.id!==page.receipt.catalogId || (page.complete && (
          new Set(page.outputs.map(row=>row.lineId)).size!==page.outputs.length ||
          page.outputs.some(row=>row.disposition==='retained' ? row.quarantineId!==row.positionId : row.quarantineId!==null) ||
          new Set(page.physicalResiduals.map(row=>row.lineId)).size!==page.physicalResiduals.length ||
          (page.sourceItemCostMinor===null ? page.residualItemCostMinor!==null || page.outputs.some(row=>row.itemCostMinor!==null) :
            page.residualItemCostMinor===null || (!outputAfter && !page.nextOutputAfter &&
              scaledMinor(page.sourceItemCostMinor)!==scaledMinor(page.residualItemCostMinor)+
                sumMinor(page.outputs.map(row=>row.itemCostMinor ?? 0))))))) throw new ContractFailure()
    return page
  },
  async recoveryReview(bin:string,position:string,posting:string,after='',historyAfter='') {
    const query=new URLSearchParams({limit:'25',historyLimit:'25'})
    if (after) query.set('after',after)
    if (historyAfter) query.set('historyAfter',historyAfter)
    const response=await request(recoveryPath(bin,position,posting)+'/recovery-review?'+query)
    const page=await validatedBody(response,valid.StockLossRecoveryReview)
    const layer=page.position.layer
    const setContentsSupported=capability(response,'X-BrickVault-Set-Contents')
    verifyPositionContents(layer,setContentsSupported)
    if (page.postingId!==posting || page.position.location.id!==bin || layer.placementId!==position ||
        layer.catalogId!==layer.currentCatalog.id || page.receipt.deliveryId!==layer.deliveryId || page.receipt.catalogId!==layer.catalogId ||
        (page.complete && (page.originalLostQuantity!==page.recoveredQuantity+page.remainingQuantity ||
          !costConserved(page.originalAllocatedItemCostMinor,page.restoredItemCostMinor,page.remainingLostItemCostMinor) ||
          new Set(page.sources.map(s=>s.quarantineId)).size!==page.sources.length || (!after && page.sources[0]?.quarantineId!==null) ||
          page.sources.some(s=>s.originalQuantity!==s.recoveredQuantity+s.remainingQuantity || !costConserved(s.originalItemCostMinor,s.restoredItemCostMinor,s.remainingItemCostMinor)) ||
          page.recoveries.some(h=>h.saleableQuantity+h.quarantineQuantity<=0 || (h.quarantineQuantity>0 ? h.recoveredQuarantineId!==h.id : h.recoveredQuarantineId!==null))))) throw new ContractFailure()
    return { ...page,setContentsSupported }
  },
  async recoveryReceipt(bin:string,position:string,posting:string,exact:{recoveryId:string}|{commandId:string},after='',limit=25) {
    const query=new URLSearchParams({...exact,limit:String(limit)})
    if (after) query.set('after',after)
    const response=await request(recoveryPath(bin,position,posting)+'/recovery-receipt?'+query)
    const page=await validatedBody(response,valid.StockLossRecoveryEvidence)
    if ((page.setContents || page.resultPositionId) && (!capability(response,'X-BrickVault-Set-Contents') || page.recordedCatalog.itemType!=='set')) throw new ContractFailure()
    if (page.postingId!==posting || (page.positionId!==position && page.resultPositionId!==position) || page.resultPositionId===page.positionId || page.location.id!==bin ||
        ('recoveryId' in exact ? page.id!==exact.recoveryId : page.commandId!==exact.commandId) ||
        page.recordedCatalog.id!==page.receipt.catalogId || (page.complete && (
          (page.quarantineQuantity>0 ? page.recoveredQuarantineId!==page.id : page.recoveredQuarantineId!==null) ||
          !page.allocations.length || new Set(page.allocations.map(r=>r.quarantineId)).size!==page.allocations.length ||
          page.allocations.some(r=>r.saleableQuantity+r.quarantineQuantity<1 ||
            (r.restoredItemCostMinor===null)!==(page.restoredItemCostMinor===null)) ||
          (!after && !page.nextAfter && (page.allocations.reduce((sum,r)=>sum+r.saleableQuantity,0)!==page.saleableQuantity ||
            page.allocations.reduce((sum,r)=>sum+r.quarantineQuantity,0)!==page.quarantineQuantity ||
            (page.restoredItemCostMinor!==null &&
              sumMinor(page.allocations.map(r=>r.restoredItemCostMinor ?? 0))!==scaledMinor(page.restoredItemCostMinor))))))) throw new ContractFailure()
    return page
  },
  async postedLoss(bin: string, position: string, exact: { postingId: string } | { observationId: string } | { commandId: string } | { caseId: string }, after = '', limit = 25, quarantineAfter = '', quarantineLimit = 25) {
    const params = new URLSearchParams({ ...exact, limit: String(limit), quarantine: 'true', recoveries: 'true', quarantineLimit: String(quarantineLimit) })
    if (quarantineAfter) params.set('quarantineAfter', quarantineAfter)
    if (after) params.set('after', after)
    const result = await read('receiving/bins/' + encodeURIComponent(bin) + '/positions/' + encodeURIComponent(position) + '/posted-loss?' + params, valid.StockLossSnapshot)
    if (result.location.id !== bin || result.positionId !== position || result.reviewedObservation.positionId !== position ||
        result.reviewedObservation.purchaseId !== result.purchaseId || result.reviewedObservation.locationId !== bin ||
        ('postingId' in exact && result.postingId !== exact.postingId) || ('commandId' in exact && result.commandId !== exact.commandId) ||
        ('caseId' in exact && result.caseId !== exact.caseId)) throw new ContractFailure()
    if (result.complete) {
      const {quarantineAttributions:rows, quarantinedQuantityBefore:before, quarantinedQuantityAfter:afterLoss} = result
      if (!rows || before === undefined || afterLoss === undefined || result.quarantineAttributionRecorded === undefined) throw new ContractFailure()
      const lost = before-afterLoss
      if (lost < 0 || lost > result.lostQuantity || rows.some(q=>q.quantity !== q.priorRemainingQuantity-q.remainingQuantity) ||
          (!quarantineAfter && !result.nextQuarantineAfter && rows.reduce((n,q)=>n+q.quantity,0) !== lost) ||
          (!result.quarantineAttributionRecorded && (lost || rows.length || result.nextQuarantineAfter))) throw new ContractFailure()
    }
    return result
  },
  async positionHolds(binId: string, positionId: string, after = '', commandId = '') {
    const params = new URLSearchParams({ limit: '25', quarantine:'true', buyerDemand: 'true', projectHolds: 'true', projectCustody: 'true' })
    if (after) params.set('after', after)
    if (commandId) params.set('commandId', commandId)
    const result = await read('receiving/bins/' + encodeURIComponent(binId) + '/positions/' +
      encodeURIComponent(positionId) + '/holds?' + params, valid.StockHoldPositionSnapshot)
    if (result.location.id !== binId || result.positionId !== positionId ||
        ((result.buyerReservedQuantity === undefined) !== (result.customerDemandPriority === undefined)) ||
        (result.complete && result.buyerReservedQuantity !== undefined && (result.freeQuantity !== result.ledgerQuantity -
          result.reservedQuantity - result.buyerReservedQuantity - (result.quarantinedQuantity ?? 0) ||
          (result.customerDemandPriority && result.availableToHoldQuantity !== 0))) ||
        (commandId && (result.holds.length !== 1 || result.holds[0].commandId !== commandId))) throw new ContractFailure()
    return result
  },
  async holdReleases(binId: string, positionId: string, holdId: string, after = '', commandId = '') {
    const params = new URLSearchParams({ limit: '25' })
    if (after) params.set('after', after)
    if (commandId) params.set('commandId', commandId)
    const result = await read('receiving/bins/' + encodeURIComponent(binId) + '/positions/' +
      encodeURIComponent(positionId) + '/holds/' + encodeURIComponent(holdId) + '/releases?' + params, valid.StockHoldReleasePage)
    if (result.holdId !== holdId || (commandId && (result.releases.length !== 1 ||
        result.releases[0].commandId !== commandId))) throw new ContractFailure()
    return result
  },
  async closure(bin:string,position:string,caseId:string, selector?: {receiptId:string}|{commandId:string}) {
    const path='receiving/bins/'+encodeURIComponent(bin)+'/positions/'+encodeURIComponent(position)+'/shortages/'+encodeURIComponent(caseId)+'/closure'
    const result=await read(path+(selector && 'commandId' in selector ? '?'+new URLSearchParams(selector) : ''),valid.StockShortageClosureEvidence)
    const {openingObservation:opening,recountObservation:exact}=result
    if (result.location.id!==bin || result.positionId!==position || result.caseId!==caseId ||
        (selector && ('receiptId' in selector ? selector.receiptId!==result.id : selector.commandId!==result.commandId)) ||
        [opening,exact].some(o=>o.locationId!==bin || o.positionId!==position || o.purchaseId!==result.purchaseId) ||
        opening.id!==caseId || opening.id===exact.id || opening.missingQuantity<=0 || exact.expectedPurchaseRevision<=opening.expectedPurchaseRevision ||
        exact.missingQuantity!==0 || exact.unidentifiedSurplusQuantity!==0 || exact.countedQuantity!==result.ledgerQuantity ||
        exact.ledgerQuantity!==result.ledgerQuantity || result.quarantinedQuantity+result.heldQuantity+result.offerBackedQuantity>result.ledgerQuantity)
      throw new ContractFailure()
    return result
  },
  async binCounts(binId: string, query: { positionId?: string; observationId?: string; commandId?: string; after?: string; limit?: string }, withClosures=false) {
    const params=new URLSearchParams(query)
    if (withClosures) params.set('closures','true')
    const result = await read('receiving/bins/' + encodeURIComponent(binId) + '/counts?' + params, valid.BinCountSnapshot)
    const scoped = Boolean(query.positionId || query.commandId || query.observationId)
    const wrongPosition = (id: string) => scoped && id !== result.positionId
    if (withClosures && result.complete && (!result.closures || result.closures.some(c=>wrongPosition(c.positionId) ||
        c.openingObservationId!==c.caseId || c.openingObservationId===c.recountObservationId) ||
        ((query.observationId || query.commandId) && result.closures.length>1))) throw new ContractFailure()
    if (result.location.id !== binId || scoped !== Boolean(result.positionId) || (query.positionId && wrongPosition(query.positionId)) ||
        result.observations.some(o => o.locationId !== binId || wrongPosition(o.positionId) ||
          (query.observationId && o.id !== query.observationId) || (query.commandId && o.commandId !== query.commandId)) ||
        result.positions.some(p => wrongPosition(p.positionId)) || result.shortages.some(s => wrongPosition(s.positionId)) ||
        ((query.observationId || query.commandId) && result.complete && result.observations.length !== 1)) throw new ContractFailure()
    return result
  },
  async openingCounts(workspaceId: string, positionId: string, query: OpeningCountQuery = {}) {
    const params = new URLSearchParams()
    if (query.commandId) params.set('commandId', query.commandId)
    if (query.before !== undefined) params.set('before', String(query.before))
    const path = 'inventory/opening-positions/' + encodeURIComponent(positionId) + '/counts'
    const page = await read(path + (params.size ? '?' + params : ''), valid.OpeningCountPage,
      { headers: { 'X-Workspace-Id': workspaceId } })
    verifyOpeningCounts(page, positionId, query)
    return page
  },
  async binTransfers(id: string, workspaceId: string) {
    const response = await request('receiving/bins/' + encodeURIComponent(id) + '/movements?quarantine=true&opening=true',
      { headers: { 'X-Workspace-Id': workspaceId } })
    const page = await validatedBody(response, valid.BinTransferSnapshot)
    verifyBinStock(page, id, capability(response, 'X-BrickVault-Set-Contents'))
    return page
  },
  async receiving() {
    const { value: page, supported, setContentsSupported, response } = await readWithOfferSources('receiving/current?holds=true&losses=true&quarantine=true&recoveries=true&partOuts=true',valid.LossReceivingWorkspace)
    const invoiceSupported = capability(response, 'X-BrickVault-Invoice-Components')
    const allocationSupported = capability(response, 'X-BrickVault-Invoice-Allocation')
    const receiptPrecisionSupported = capability(response, 'X-BrickVault-Receipt-Precision')
    if (page.purchases.some(purchase =>
      (purchase.pendingChargePrecision !== undefined) !== receiptPrecisionSupported ||
      [...purchase.deliveries, ...(purchase.derivedLayers ?? [])].some(layer =>
        (layer.itemCostPrecision !== undefined) !== receiptPrecisionSupported) ||
      purchase.invoice?.components.some(component =>
        (component.amountPrecision !== undefined) !== receiptPrecisionSupported))) throw new ContractFailure()
    if (page.purchases.some(purchase => Boolean(purchase.invoice) !== invoiceSupported ||
      (invoiceSupported && page.complete && !validInvoice(purchase,allocationSupported)))) throw new ContractFailure()
    if (!validOfferSources(page, supported, setContentsSupported)) throw new ContractFailure()
    if (page.complete) for (const purchase of page.purchases) {
      if (!purchase.derivedLayers) throw new ContractFailure()
      for (const layer of [...purchase.deliveries,...purchase.derivedLayers]) {
        if (!layer.partOut) throw new ContractFailure()
        verifyRecoveryTotals(layer)
      }
    }
    return { ...page, pooledOffersSupported: supported, setContentsSupported, invoiceSupported, receiptPrecisionSupported }
  },
  async diagnostic(id: string) {
    const response = await request('diagnostics/' + encodeURIComponent(id))
    const row = await validatedBody(response, valid.Diagnostic)
    if (!capability(response,'X-BrickVault-Invoice-Components') && row.kind === 'invoice-component') throw new ContractFailure()
    return row
  },
  async save(command: Command, csrf: string) {
    const headers:Record<string,string>={'Content-Type':'application/json','X-CSRF-Token':csrf,'X-Workspace-Id':command.workspaceId}
    if(command.kind==='location' || command.kind==='putaway' || command.kind==='transfer' || command.kind==='finished-ownership' || command.kind==='finished-draft' || command.kind==='finished-disposition' || command.kind==='finished-inspection' || command.kind==='finished-transfer' || command.kind==='project-custody' || command.kind==='project-use' || command.kind==='part-out' || command.kind==='add-part' || command.kind==='figure-repair')headers['X-BV-Location-Contract']='2'
    const options = {
      method: 'POST', headers,
      body: JSON.stringify(command.body)
    }
    const path = commands[command.kind].path
    if (command.kind === 'figure-bag' || command.kind === 'figure-repair') {
      const figure = await read(path, valid.FigureResult, options)
      const repair = command.kind === 'figure-repair'
      if (figure.commandId !== command.body.commandId || !!figure.outputDeliveryId !== repair || !!figure.placementId !== repair ||
          (repair ? command.body.deliveryId !== figure.deliveryId : command.body.itemCostMinor !== figure.itemCostMinor))
        throw new ContractFailure()
      return { commandId: figure.commandId, entityId: figure.outputDeliveryId ?? figure.deliveryId, correlationId: figure.correlationId,
        revision: command.body.expectedRevision + (repair ? 2 : 1), kind: command.kind, figure } satisfies FigureSaved
    }
    if (command.kind === 'add-part') return checkedAddPart(await read(path, valid.AddPartReceipt, options), command.body)
    if (command.kind === 'project-opening-reservation')
      return verifyOpeningReservation(command.body, await read(path, valid.ProjectOpeningReservationReceipt, options))
    if (command.kind === 'project-opening-link')
      return verifyOpeningLink(command.body, await read(path, valid.ProjectOpeningLinkReceipt, options))
    if (command.kind === 'opening-count') {
      const receipt = await read(path, valid.OpeningCountReceipt, options)
      const expectedKind = command.body.action === 'observe' ? 'opening-count' : 'opening-count-close'
      if (receipt.kind !== expectedKind || receipt.commandId !== command.body.commandId || receipt.entityId === emptyId ||
          receipt.revision !== command.body.expectedRevision + 1) throw new ContractFailure()
      return receipt
    }
    if (command.kind === 'finished-inspection') {
      const receipt = await read(path, valid.FinishedInspectionReceipt, options)
      if (receipt.commandId !== command.body.commandId || receipt.entityId !== command.body.positionId ||
          receipt.revision !== command.body.expectedInspectionVersion + 1 || receipt.correlationId === emptyId)
        throw new ContractFailure()
      return receipt
    }
    if (command.kind === 'finished-ownership') {
      const receipt = await read(path, valid.FinishedOwnershipReceipt, options)
      if (receipt.commandId !== command.body.commandId || receipt.entityId !== command.body.positionId ||
          receipt.revision !== command.body.expectedOwnershipVersion + 1 || receipt.correlationId === emptyId) throw new ContractFailure()
      const evidence = await recoverFinishedOwnership(command.workspaceId, command.body).catch(reason => {
        if (reason instanceof ApiFailure && (reason.status === 401 || reason.detail?.code === 'workspace_mismatch')) throw reason
        throw new ContractFailure()
      })
      if (evidence?.correlationId !== receipt.correlationId) throw new ContractFailure()
      return receipt
    }
    if (command.kind === 'finished-draft') {
      const receipt = await read(path, valid.FinishedDraftReceipt, options)
      if (receipt.commandId !== command.body.commandId || receipt.entityId !== command.body.positionId ||
          receipt.revision !== command.body.expectedDraftVersion + 1 || receipt.correlationId === emptyId) throw new ContractFailure()
      return receipt
    }
    if (command.kind === 'finished-transfer' || command.kind === 'finished-disposition') {
      const receipt = command.kind === 'finished-disposition' ? await read(path, valid.FinishedDispositionReceipt, options) :
        await read(path, valid.FinishedTransferReceipt, options)
      if (receipt.commandId !== command.body.commandId || receipt.entityId !== command.body.positionId ||
          receipt.revision !== command.body.expectedRevision + 1 || receipt.correlationId === emptyId) throw new ContractFailure()
      return receipt
    }
    if (command.kind === 'project-custody') {
      const receipt = await read(path, valid.ProjectCustodyReceipt, options)
      verifyCustodyReceipt(command.body, receipt)
      return receipt
    }
    if (command.kind === 'project-use') {
      const receipt = await read(path, valid.ProjectUseReceipt, options)
      verifyProjectUseReceipt(command.body, receipt)
      return receipt
    }
    if (command.kind === 'build-project') {
      const receipt = await read(path, valid.BuildProjectReceipt, options)
      if (receipt.commandId !== command.body.commandId || receipt.kind !== command.kind || receipt.entityId !== command.body.id ||
          receipt.revision !== command.body.expectedRevision + 1) throw new ContractFailure()
      return receipt
    }
    const receipt = command.kind === 'catalog' || command.kind === 'location'
      ? await read(path, valid.Receipt, options)
      : isOwnershipCommand(command) ? await read(path, valid.LotOwnershipReceipt, options)
      : command.kind === 'set-inspection' ? await read(path,valid.SetInspectionReceipt,options)
      : command.kind === 'location-capacity' ? await read(path,valid.LocationCapacityReceipt,options)
      : command.kind === 'location-label' ? await read(path,valid.LocationLabelReceipt,options)
      : command.kind === 'location-archive' ? await read(path,valid.LocationArchiveReceipt,options)
      : command.kind === 'hold' || command.kind === 'hold-release' || command.kind === 'customer-demand-hold-release' ? await read(path, valid.StockHoldReceipt, options)
      : command.kind === 'quarantine' || command.kind === 'quarantine-release' ? await read(path, valid.StockQuarantineReceipt, options)
      : command.kind === 'offer-withdrawal' ? await read(path, valid.DraftBackingWithdrawalReceipt, options)
      : command.kind === 'recount' ? await read(path, valid.RecountReceipt, options)
      : command.kind === 'part-out' ? await read(path, valid.StockPartOutReceipt, options)
      : command.kind === 'stock-loss-recovery' ? await read(path,valid.StockLossRecoveryReceipt,options)
      : command.kind === 'shortage-closure' ? await read(path,valid.StockShortageClosureReceipt,options)
      : command.kind === 'stock-loss' ? await read(path, valid.StockLossReceipt, options)
      : command.kind === 'count' ? await read(path, valid.StockCountReceipt, options)
      : command.kind === 'transfer' ? await read(path, valid.TransferReceipt, options) : await read(path, valid.ReceivingReceipt, options)
    const expectedKind = command.kind === 'pooled-offer' ? 'offer' : command.kind === 'customer-demand-hold-release' ? 'hold-release' : command.kind
    if (receipt.commandId !== command.body.commandId || receipt.kind !== expectedKind ||
        (command.kind === 'catalog' && (receipt.entityId === emptyId || receipt.revision !== command.body.expectedRevision + 1 ||
          (!!command.body.id && receipt.entityId !== command.body.id))) ||
        ((command.kind === 'pooled-offer' || command.kind === 'invoice-component') && receipt.revision !== command.body.expectedRevision + 1) ||
        (command.kind === 'putaway' && (receipt.revision !== command.body.expectedRevision + 1 || receipt.entityId === emptyId)) ||
        (command.kind === 'transfer' && (receipt.revision !== command.body.expectedRevision + 1 ||
          receipt.entityId === command.body.sourcePlacementId || receipt.entityId === emptyId)) ||
        (command.kind === 'set-inspection' && receipt.revision !== command.body.expectedRevision + 1) ||
        ((command.kind === 'quarantine' || command.kind === 'stock-loss') &&
          receipt.revision !== command.body.expectedRevision + (command.body.projectRelease ? 2 : 1)) ||
        (command.kind === 'quarantine-release' && receipt.revision !== command.body.expectedRevision + 1) ||
        ((command.kind === 'location-capacity' || command.kind === 'location-label' || command.kind === 'location-archive' || command.kind === 'part-out' || command.kind === 'stock-loss-recovery' || command.kind === 'shortage-closure' || command.kind === 'offer-withdrawal') && receipt.revision !== command.body.expectedRevision + 1) ||
        (command.kind === 'recount' && (receipt.entityId !== command.body.previewId || receipt.revision !== 1)) ||
        (command.kind === 'sim-lot-retire' && receipt.entityId !== command.body.bindingId)) throw new ContractFailure()
    return receipt
  }
}

const legacy = 'brickvault.v1.pending.'
const prefix = 'brickvault.v2.pending.'
const uuid = /^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/i
const journalKey = (workspaceId: string, commandId: string) => prefix + workspaceId + '.' + commandId
export function readJournal(activeId: string) {
  const queued: Command[] = []
  const held: Held[] = []
  for (const key of Object.keys(localStorage)) {
    if (key.startsWith(legacy)) {
      held.push({ workspaceId: null, commandId: key.slice(legacy.length) })
      continue
    }
    if (!key.startsWith(prefix)) continue
    const raw = localStorage.getItem(key)
    if (raw === null) continue
    const value = JSON.parse(raw)
    const { workspaceId, kind, body } = value
    if (!uuid.test(workspaceId) || key !== journalKey(workspaceId, body.commandId)) throw new Error('Invalid recovery identity')
    if (workspaceId !== activeId) held.push({ workspaceId, commandId: body.commandId })
    else if (Object.hasOwn(commands, kind) && commands[kind as Command['kind']].valid(body) &&
        (kind !== 'hold-release' || (uuid.test(value.locationId) && uuid.test(value.positionId)))) queued.push(value)
    else throw new Error('Invalid recovery record')
  }
  return { commands: queued, held }
}

export function remember(command: Command) {
  const validBody = commands[command.kind].valid(command.body)
  if (!validBody || (command.kind === 'hold-release' && (!uuid.test(command.locationId) || !uuid.test(command.positionId)))) throw new InvalidCommand('Check the required fields and quantities before saving.')
  localStorage.setItem(journalKey(command.workspaceId, command.body.commandId), JSON.stringify(command))
}
export function forget(command: Command) {
  localStorage.removeItem(journalKey(command.workspaceId, command.body.commandId))
}

export function requiresFreshCount(error: unknown) {
  return error instanceof ApiFailure && error.status === 409 && error.detail?.code === 'stock_recount_required'
}

export function explain(error: unknown, locations: Location[] = []) {
  if (error instanceof ApiFailure) {
    const capacity=error.detail?.capacity
    if(error.detail?.code==='location_capacity_exceeded' && capacity){
      const bin=locations.find(l=>l.id===capacity.locationId)?.code || capacity.locationId
      const room=capacity.remainingQuantity,requested=capacity.requestedNetQuantity
      return 'Bin '+bin+' has room for '+room+(room===1?' more piece.':' more pieces.')+' This placement would add '+requested+
        (requested===1?' piece to ':' pieces to ')+capacity.physicalQuantity+' present with a limit of '+capacity.pieceLimit+'. Reference '+error.detail.correlationId+'.'
    }
    if (error.detail?.code === 'finished_buyers_upgrade_required')
      return 'Update Workbench to read finished item buyer reservations. Reference ' + error.detail.correlationId + '.'
    if (error.detail?.code === 'finished_buyer_reserved')
      return 'This finished item is reserved for a buyer. Review the current order before moving it. Reference ' + error.detail.correlationId + '.'
    if (error.detail) return error.message + ' Reference ' + error.detail.correlationId + '.'
    if (error.status === 401) return 'Sign in to access the workspace.'
    if (error.status === 403) return 'Access was denied. Check your session and try again.'
    return 'The server returned HTTP ' + error.status + '.'
  }
  if (error instanceof ContractFailure) return error.message
  return 'The service could not be reached. Check the private connection and retry.'
}
