import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch, type Ref } from 'vue'
import { api, recoverOpeningReservation, recoverOpeningLink, recoverFinishedDraft, recoverFinishedOwnership, recoverFinishedDisposition, recoverFinishedInspection, recoverFinishedTransfer, recoverCustody, recoverProjectUse, ApiFailure, commandLabel, ContractFailure, explain, forget, InvalidCommand, isOwnershipCommand, readJournal, remember } from './api'
import { recoverPutaway } from './recoverPutaway'
import { recoverTransfer } from './recoverTransfer'
import { retireSetCount } from './setDraft'
import { recoverPartOut } from './recoverPartOut'
import { contentKey, inspectionLink } from './setContents'
import {validOfferCatalog} from './pooledOffers'
import {capacityLink,confirmsCapacityRejection} from './binCapacity'
import { registryLink, sameLabel } from './binLabels'
import { recoverInspection } from './recoverInspection'
import { partOutLink, recoveryLink, closureLink, countReceiptLink, lossReceiptLink, draftBackingLink, quarantineLink } from './countLinks'
import { recoverStockLoss } from './stockLoss'
import { inspectionStorage, retireInspection } from './figures'
import { addPartReadback, type AddPartNotice } from './addPart'
import type { CatalogInput, Command, Held, LocationInput, ReceivingWorkspace, Session, Workspace } from './api'

type ReadState = 'loading' | 'ready' | 'disconnected' | 'partial'
export function useWorkbench(page: Ref<string>) {
  const session = shallowRef<Session | null>(null)
  const workspaceRead = shallowRef<{ data: Workspace; allAudit: boolean } | null>(null)
  const workspace = computed(() => workspaceRead.value?.data ?? null)
  const activityWorkspace = computed(() => workspaceRead.value?.allAudit ? workspaceRead.value.data : null)
  const receiving = shallowRef<ReceivingWorkspace | null>(null)
  const signedOut = ref(false)
  const readState = ref<ReadState>('loading')
  const error = ref('')
  const notice = ref<{ buildProject?: { id: string; commandId: string; revision: number; use?: true; finished?: boolean }; message: string; correlationId: string; sourceLocationId?: string; inspectedPosition?: string; finishedPosition?: string; disposedPosition?: string; transferDestination?: string; putawayPosition?: string; countLink?: string; openingCountLink?: string; lossLink?: string; recountLink?: string; quarantineReceipt?: string; withdrawalLink?: string; closureReceipt?:string; recoveryReceipt?:string; partOutReceipt?:string; registryReceipt?:string; capacityReceipt?:string; setReceipt?:string; addPart?:AddPartNotice; savedBag?:string } | null>(null)
  const pending = shallowRef<Command[]>([])
  const held = shallowRef<Held[]>([])
  const journalError = ref('')
  const authBusy = ref(false)
  const submitting = ref(false)
  let generation = 0
  let timer: number | undefined
  function readScope(view: string) {
    if (view === 'receiving' || view === 'add-part') return 'receiving'
    return view === 'activity' ? 'activity' : 'references'
  }

  function loadPending() {
    if (!session.value) return
    try {
      const journal = readJournal(session.value.workspaceId)
      pending.value = journal.commands
      held.value = journal.held
      journalError.value = ''
    } catch {
      journalError.value = 'Command recovery storage is unavailable or damaged. New commands are paused.'
    }
  }
  function clearSession(message = '') {
    ++generation
    session.value = null
    workspaceRead.value = null
    receiving.value = null
    pending.value = []
    held.value = []
    signedOut.value = true
    readState.value = 'ready'
    notice.value = null
    error.value = message
  }
  function expired(reason: unknown) {
    if (!(reason instanceof ApiFailure) || reason.status !== 401) return false
    clearSession('Your session ended. Sign in to continue.')
    return true
  }
  async function beginRefresh(background = false, verified?: { session: Session; references?: Workspace }) {
    const current = ++generation
    if (!background) {
      readState.value = 'loading'
      error.value = ''
    }
    try {
      const authenticated = verified?.session ?? await api.session()
      if (current !== generation) return
      if (session.value?.workspaceId !== authenticated.workspaceId) {
        workspaceRead.value = null
        receiving.value = null
        notice.value = null
        error.value = ''
        readState.value = 'loading'
      }
      session.value = authenticated
      signedOut.value = false
      loadPending()
      const allAudit = page.value === 'activity'
      const finished = Promise.all([
        (page.value === 'catalog' || page.value === 'locations' ? verified?.references : undefined) ?? api.workspace(allAudit),
        readScope(page.value) === 'receiving' ? api.receiving() : null
      ]).then(([result, stock]) => {
        if (current !== generation) return
        if (result.complete && stock?.complete && !validOfferCatalog(stock,result.catalog)) throw new ContractFailure()
        workspaceRead.value = { data: result, allAudit }
        receiving.value = stock
        readState.value = result.complete && (!stock || stock.complete) ? 'ready' : 'partial'
      }).catch(reason => failedRefresh(current, reason))
      return { workspaceId: authenticated.workspaceId, finished }
    } catch (reason) { failedRefresh(current, reason) }
  }
  function failedRefresh(current: number, reason: unknown) {
    if (current !== generation) return
    if (reason instanceof ApiFailure && reason.status === 401) {
      clearSession(session.value ? 'Your session ended. Sign in to continue.' : '')
    } else {
      error.value = explain(reason)
      readState.value = 'disconnected'
    }
  }
  async function refresh(background = false) {
    const read = await beginRefresh(background)
    await read?.finished
  }
  async function signIn(password: string) {
    if (authBusy.value) return
    authBusy.value = true
    error.value = ''
    try {
      session.value = await api.signIn(password)
      signedOut.value = false
      await refresh()
    } catch (reason) {
      error.value = reason instanceof ApiFailure && reason.status === 401
        ? 'Sign-in failed. Check the operator password and try again.' : explain(reason)
    } finally { authBusy.value = false }
  }
  async function signOut() {
    if (!session.value || submitting.value || authBusy.value) return
    authBusy.value = true
    try {
      await api.signOut(session.value.csrfToken)
      clearSession()
    } catch (reason) {
      if (!expired(reason)) error.value = 'Sign-out was not confirmed. ' + explain(reason)
    } finally { authBusy.value = false }
  }
  function disconnected() {
    ++generation
    readState.value = 'disconnected'
    error.value = 'The private connection is offline. Reconnect and refresh to continue.'
  }
  function reconnect() {
    if (!signedOut.value && !authBusy.value && !submitting.value) void refresh()
  }
  function checkVisible() {
    if (document.visibilityState === 'visible' && session.value && readState.value === 'ready' &&
        !submitting.value && !authBusy.value) void refresh(true)
  }
  watch(page, (next, previous) => {
    // Inventory needs current bin and catalog revisions too. A finished item can
    // have appeared since the previous register loaded the shared snapshot.
    if (session.value && (next === 'catalog' || next === 'locations' || next === 'projects' || next === 'inventory' || readScope(next) !== readScope(previous))) {
      void refresh()
    }
  })
  onMounted(() => {
    loadPending()
    void refresh()
    window.addEventListener('offline', disconnected)
    window.addEventListener('online', reconnect)
    window.addEventListener('storage', loadPending)
    document.addEventListener('visibilitychange', checkVisible)
    timer = window.setInterval(checkVisible, 15000)
  })
  onBeforeUnmount(() => {
    ++generation
    window.removeEventListener('offline', disconnected)
    window.removeEventListener('online', reconnect)
    window.removeEventListener('storage', loadPending)
    document.removeEventListener('visibilitychange', checkVisible)
    window.clearInterval(timer)
  })

  const canSend = computed(() => Boolean(session.value && readState.value === 'ready' && !journalError.value &&
    !authBusy.value && !submitting.value))
  const canCreate = computed(() => canSend.value && !pending.value.length)

  async function resolveSizeRejection(command: Command, reason: ApiFailure, firstAttempt: boolean) {
    // A plain loss or quarantine receipt does not identify the project release.
    // Only replaying the exact paired command can prove both actions.
    if (!firstAttempt && (command.kind === 'stock-loss' || command.kind === 'quarantine') && command.body.projectRelease) {
      error.value = 'The retry was too large. The checkout decision is still pending. Retry the original command before moving pieces.'
      readState.value = 'disconnected'
      return
    }
    if (!firstAttempt && (command.kind === 'build-project' || isOwnershipCommand(command) || command.kind === 'opening-count' || command.kind === 'figure-repair' || command.kind === 'figure-bag' ||
        command.kind === 'customer-demand-hold-release')) {
      const original = command.kind === 'build-project' ? 'project save' : command.kind === 'opening-count' ? 'opening count'
        : command.kind === 'figure-repair' || command.kind === 'figure-bag' ? 'figure save'
        : command.kind === 'customer-demand-hold-release' ? 'buyer hold release' : 'lot ownership command'
      error.value = 'The retry was too large. Confirmation is still pending for the original ' + original + '.'
      readState.value = 'disconnected'
      return
    }
    // A previous attempt may already have committed before its response was lost.
    if (!firstAttempt) {
      const checking = generation
      try {
        let references: Workspace | undefined
        let committed: { correlationId: string } | undefined
        let transferDestination: string | undefined
        let putawayPosition: string | undefined
        let partOutReceipt: string | undefined
        let registryReceipt:string|undefined
        let capacityReceipt:string|undefined
        let setReceipt:string|undefined
        let recoveryReceipt: string | undefined
        let closureReceipt: string | undefined
        let countLink: string | undefined
        let lossLink: string | undefined
        let recountLink: string | undefined
        let withdrawalLink: string | undefined
        let quarantineReceipt: string | undefined
        let buildProject: NonNullable<typeof notice.value>['buildProject']
        if (command.kind === 'project-opening-reservation') {
          committed = await recoverOpeningReservation(command.workspaceId, command.body)
        } else if (command.kind === 'project-opening-link') {
          committed = await recoverOpeningLink(command.workspaceId, command.body)
        } else if (command.kind === 'finished-ownership') {
          committed = await recoverFinishedOwnership(command.workspaceId, command.body)
          if (checking !== generation) return
          if (!committed) {
            error.value = 'The listing decision is still pending. Retry the original command.'
            return
          }
        } else if (command.kind === 'finished-draft') {
          committed = await recoverFinishedDraft(command.workspaceId, command.body)
          if (checking !== generation) return
          if (!committed) {
            error.value = 'The draft offer is still pending. Retry its original command.'
            return
          }
        } else if (command.kind === 'finished-disposition') {
          committed = await recoverFinishedDisposition(command.workspaceId, command.body)
          if (checking !== generation) return
          if (!committed) {
            error.value = 'The original finished item action is still pending. Retry the same command before changing this item.'
            return
          }
        } else if (command.kind === 'finished-inspection') {
          committed = await recoverFinishedInspection(command.workspaceId, command.body)
          if (checking !== generation) return
          if (!committed) {
            error.value = 'The original inspection is still pending. Retry the same command before inspecting or moving the item.'
            return
          }
        } else if (command.kind === 'finished-transfer') {
          committed = await recoverFinishedTransfer(command.workspaceId, command.body)
          if (checking !== generation) return
          if (!committed) {
            error.value = 'The original finished item transfer is still pending. Retry the same command before moving this item again.'
            return
          }
        } else if (command.kind === 'project-use') {
          const receipt = await recoverProjectUse(command.workspaceId, command.body)
          committed = receipt
          buildProject = { id: receipt.entityId, commandId: receipt.commandId, revision: receipt.revision, use: true, finished: !!command.body.output }
        } else if (command.kind === 'project-custody') {
          const receipt = await recoverCustody(command.workspaceId, command.body)
          committed = receipt
          transferDestination = receipt.entityId
        } else if(command.kind==='set-inspection'){
          const body=command.body
          try {
            const row=await api.setInspection(body.positionId,{commandId:body.commandId})
            if (!row.complete || row.positionId!==body.positionId || row.revision!==body.expectedRevision+1 || row.purchaseId!==body.purchaseId ||
                row.locationId!==body.locationId || !sameLabel(row.confirmedLocationCode,body.confirmedLocationCode) ||
                row.catalogId!==body.catalogId || row.catalogRevision!==body.catalogRevision ||
                row.quantity!==body.quantity || row.reason!==body.reason || contentKey(row.setContents)!==contentKey(body.setContents)) {
              throw new Error('Set inspection receipt mismatch')
            }
            committed=row; setReceipt=inspectionLink(body.positionId,row.id)
          } catch (failure) {
            if (!(failure instanceof ApiFailure && failure.status===404 && failure.detail?.code==='unknown_set_inspection')) throw failure
          }
        } else if(command.kind==='location-capacity'){
          const body=command.body
          try{
            const result=await api.capacityReceipt(body.locationId,{commandId:body.commandId}),event=result.event
            if(!result.complete || event.revision!==body.expectedRevision+1 || event.pieceLimit!==body.pieceLimit ||
                event.reason!==body.reason)throw new Error('Piece limit receipt mismatch')
            committed=event;capacityReceipt=capacityLink(result.locationId,event.id)
          }catch(e){if(!(e instanceof ApiFailure && e.status===404 && e.detail?.code==='unknown_location_capacity_event'))throw e}
        } else if (command.kind==='location-label' || command.kind==='location-archive') {
          try {
            const result=await api.registryReceipt(command.body.locationId,{commandId:command.body.commandId})
            const event=result.event
            if (!result.complete || event.revision!==command.body.expectedRevision+1 ||
                (command.kind==='location-label' ? event.kind!=='label-added' || event.label!==command.body.label :
                  event.kind!=='archived' || !event.label || !sameLabel(event.label,command.body.confirmedLabel) ||
                  event.reason!==command.body.reason || event.physicalQuantity!==command.body.expectedPhysicalQuantity ||
                  event.positionCount!==command.body.expectedPositionCount)) throw new Error('Registry receipt mismatch')
            committed=event
            registryReceipt=registryLink(result.locationId,event.id)
          } catch(e) {if(!(e instanceof ApiFailure && e.status===404 && e.detail?.code==='unknown_location_registry_event')) throw e}
        } else if (command.kind === 'quarantine' || command.kind === 'quarantine-release') {
          const body = command.body
          try {
            const row = await api.quarantineReceipt(body.locationId, body.positionId, { commandId:body.commandId })
            if (!row.complete || row.kind !== command.kind || row.purchaseId !== body.purchaseId ||
                row.revision !== body.expectedRevision + 1 || !sameLabel(row.confirmedLocationCode,body.confirmedLocationCode) ||
                row.catalogId !== body.catalogId || row.catalogRevision !== body.catalogRevision || row.quantity !== body.quantity ||
                row.reason !== body.reason || (command.kind === 'quarantine-release' &&
                (row.quarantineId !== command.body.quarantineId || row.inspectionResult !== command.body.inspectionResult))) throw new Error('Quarantine receipt mismatch')
            committed = row
            quarantineReceipt = quarantineLink(body.locationId, body.positionId, row.id)
          } catch (failure) {
            if (!(failure instanceof ApiFailure && failure.status === 404 && failure.detail?.code === 'unknown_quarantine_receipt')) throw failure
          }
        } else if (command.kind === 'offer-withdrawal') {
          const body = command.body
          try {
            const row = await api.withdrawalReceipt(body.locationId,body.positionId,{commandId:body.commandId})
            if (!row.complete || row.revision !== body.expectedRevision + 1 || row.purchaseId !== body.purchaseId ||
                row.offerId !== body.offerId || !sameLabel(row.confirmedLocationCode,body.confirmedLocationCode) ||
                row.quantity !== body.quantity || row.reason !== body.reason) throw new Error('Withdrawal receipt mismatch')
            committed = row
            withdrawalLink = draftBackingLink(body.locationId,body.positionId,'receipts',row.id)
          } catch (failure) {
            if (!(failure instanceof ApiFailure && failure.status === 404 && failure.detail?.code === 'unknown_draft_backing_withdrawal')) throw failure
          }
        } else if (command.kind === 'recount') {
          try {
            const result = await api.recountBatch(command.workspaceId, command.body.previewId)
            if (!result.complete || result.commandId !== command.body.commandId) throw new Error('Recount receipt mismatch')
            committed = result
            recountLink = '#inventory/recounts/' + result.batchId
          } catch (failure) {
            if (!(failure instanceof ApiFailure && failure.status === 404 && failure.detail?.code === 'unknown_recount_batch')) throw failure
          }
        } else if (command.kind === 'part-out') {
          const row = await recoverPartOut(command.body)
          if (row) {
            committed = row
            partOutReceipt = partOutLink(row.sourcePositionId,row.id)
          }
        } else if (command.kind === 'stock-loss-recovery') {
          const row=await recoverInspection(command.body)
          if (row) {
            committed=row
            recoveryReceipt=recoveryLink(row.location.id,row.positionId,row.postingId,row.id)
          }
        } else if (command.kind === 'shortage-closure') {
          const body=command.body
          try {
            const row=await api.closure(body.locationId,body.positionId,body.caseId,{commandId:body.commandId})
            if (!row.complete || row.purchaseId!==body.purchaseId || row.revision!==body.expectedRevision+1 ||
                row.recountObservation.id!==body.expectedObservationId || !sameLabel(row.confirmedLocationCode,body.confirmedLocationCode) ||
                row.reason!==body.reason) throw new Error('Shortage closure receipt mismatch')
            committed=row
            closureReceipt=closureLink(body.locationId,body.positionId,body.caseId,'receipt',row.id)
          } catch (failure) {
            if (!(failure instanceof ApiFailure && failure.status===404 && failure.detail?.code==='unknown_shortage_closure')) throw failure
          }
        } else if (command.kind === 'stock-loss') {
          const recovered = await recoverStockLoss(command.body)
          if (recovered) {
            committed = recovered
            lossLink = lossReceiptLink(command.body.locationId,command.body.positionId,recovered.postingId)
          }
        } else if (command.kind === 'hold' || command.kind === 'hold-release') {
          // A delayed original can still commit after an empty receipt lookup.
          // Keep the pending command on every failed read, including a scoped 404.
          if (command.kind === 'hold') {
            const data = await api.positionHolds(command.body.locationId, command.body.positionId, '', command.body.commandId)
            const hold = data.holds[0]
            if (!data.complete || data.purchaseId !== command.body.purchaseId || hold.purpose !== command.body.purpose ||
                hold.reason !== command.body.reason || hold.quantity !== command.body.quantity ||
                hold.project?.id !== command.body.project?.id || hold.project?.revision !== command.body.project?.revision ||
                hold.expectedPurchaseRevision !== command.body.expectedRevision || !sameLabel(hold.confirmedLocationCode,command.body.confirmedLocationCode)) throw new Error('Hold receipt mismatch')
            committed = hold
          } else {
            const data = await api.holdReleases(command.locationId, command.positionId, command.body.holdId, '', command.body.commandId)
            const release = data.releases[0]
            if (!data.complete || release.reason !== command.body.reason || release.quantity !== command.body.quantity ||
                release.purchaseId !== command.body.purchaseId || release.expectedPurchaseRevision !== command.body.expectedRevision ||
                release.shortageId !== (command.body.shortageId ?? null) ||
                release.expectedObservationId !== (command.body.expectedObservationId ?? null)) throw new Error('Release receipt mismatch')
            committed = release
          }
        } else if (command.kind === 'count') {
          try {
            const result = await api.binCounts(command.body.locationId, { commandId: command.body.commandId, positionId: command.body.positionId })
            if (!result.complete) throw new Error('Incomplete count history')
            const observation = result.observations[0]
            if (observation.purchaseId !== command.body.purchaseId || observation.countedQuantity !== command.body.countedQuantity ||
                observation.expectedPurchaseRevision !== command.body.expectedRevision || !sameLabel(observation.locationCode,command.body.confirmedLocationCode) ||
                observation.reason !== command.body.reason) throw new Error('Count receipt mismatch')
            committed = observation
            countLink = countReceiptLink(command.body.locationId, observation.id)
          } catch (failure) {
            if (!(failure instanceof ApiFailure && failure.status === 404 && failure.detail?.code === 'unknown_count_observation')) throw failure
          }
        } else if (command.kind === 'location' || command.kind === 'catalog') {
          references = await api.workspace()
          if (!references.complete) throw new Error('Incomplete reference history')
          const entry = references.audit.find(row => row.commandId === command.body.commandId)
          if (entry && (entry.kind !== command.kind || entry.revision !== command.body.expectedRevision + 1 ||
              (command.body.id && entry.entityId !== command.body.id))) throw new Error('Reference receipt mismatch')
          committed = entry
        } else if (command.kind === 'invoice-component') {
          const body = command.body
          const originalSession = await api.session()
          if (checking !== generation || originalSession.workspaceId !== command.workspaceId) return
          const stock = await api.receiving()
          if (checking !== generation) return
          const purchase = stock.purchases.find(p => p.id === body.purchaseId)
          if (!stock.complete || !stock.invoiceSupported || !purchase?.invoice || purchase.currency !== body.currency)
            throw new ContractFailure()
          const entry = purchase.invoice.components.find(row => row.commandId === body.commandId)
          if (entry && (entry.revision !== body.expectedRevision + 1 || entry.componentKind !== body.componentKind ||
              entry.amountMinor !== body.amountMinor || entry.source !== body.source || entry.effectiveDate !== body.effectiveDate)) throw new ContractFailure()
          // A delayed original can still commit against the revision in this snapshot.
          if (!entry && purchase.revision <= body.expectedRevision) {
            error.value = 'The retry was too large. The original invoice entry is still pending. Retry this same command to confirm it.'
            return
          }
          committed = entry
        } else if (command.kind === 'pooled-offer') {
          const originalSession = await api.session()
          if (checking !== generation || originalSession.workspaceId !== command.workspaceId) return
          committed = await api.confirmPooledOffer(command, originalSession.csrfToken)
        } else if (command.kind === 'transfer' || command.kind === 'putaway') {
          const receipt = command.kind === 'transfer'
            ? await recoverTransfer(command.workspaceId, command.body)
            : await recoverPutaway(command.body)
          if (checking !== generation) return
          if (!receipt) {
            error.value = 'The original ' + command.kind + ' is still pending. Retry the same command before moving any more pieces.'
            return
          }
          committed = receipt
          if (command.kind === 'transfer') transferDestination = receipt.entityId
          else putawayPosition = receipt.entityId
        } else {
          const snapshot = await api.workspace(true)
          if (!snapshot.complete) throw new Error('Incomplete command history')
          committed = snapshot.audit.find(row => row.commandId === command.body.commandId)
        }
        const authenticated = await api.session()
        if (checking !== generation) return
        if (authenticated.workspaceId !== command.workspaceId) throw new Error('Workspace changed')
        if (committed) {
          if (command.kind === 'part-out' && command.setCountId)
            await retireSetCount(command.workspaceId, authenticated.actor, command.body.sourcePositionId, command.setCountId)
          if (checking !== generation) return
          forget(command)
          loadPending()
          notice.value = { message: 'Confirmed the original ' + commandLabel(command) + '.', buildProject,
            inspectedPosition: command.kind === 'finished-inspection' ? command.body.positionId : undefined,
            finishedPosition: command.kind === 'finished-transfer' ? command.body.positionId : undefined,
            disposedPosition: command.kind === 'finished-disposition' || command.kind === 'finished-draft' || command.kind === 'finished-ownership' ? command.body.positionId : undefined,
            correlationId: committed.correlationId, transferDestination, putawayPosition, setReceipt, capacityReceipt, registryReceipt, countLink, lossLink, recountLink, quarantineReceipt, withdrawalLink, closureReceipt, recoveryReceipt, partOutReceipt, sourceLocationId: command.kind === 'transfer' || command.kind === 'project-custody' ? command.body.sourceLocationId : undefined }
          const read = await beginRefresh(false, { session: authenticated, references })
          await read?.finished
          return
        }
      } catch (failure) {
        if (checking !== generation || expired(failure)) return
        error.value = 'The server rejected the retry size. Reconnect to verify the original command before continuing.'
        readState.value = 'disconnected'
        return
      }
    }
    forget(command)
    loadPending()
    error.value = explain(reason)
  }

  async function send(command: Command, firstAttempt = false) {
    if (!canSend.value || !session.value || command.workspaceId !== session.value.workspaceId) return
    ++generation
    submitting.value = true
    notice.value = null
    error.value = ''
    try {
      const { csrfToken: csrf, actor } = session.value
      const receipt = !firstAttempt && command.kind === 'add-part'
        ? await addPartReadback(command.workspaceId, command.body).catch(reason => {
          if (reason instanceof ApiFailure && reason.status === 404 && reason.detail?.code === 'add_part_receipt_missing')
            return api.save(command, csrf)
          throw reason
        }) : await api.save(command, csrf)
      if (command.kind === 'project-opening-reservation' && !firstAttempt) {
        const original = await recoverOpeningReservation(command.workspaceId, command.body)
        if (receipt.correlationId !== original.correlationId) throw new ContractFailure()
      }
      if (command.kind === 'project-opening-link' && !firstAttempt) {
        const original = await recoverOpeningLink(command.workspaceId, command.body)
        if (receipt.correlationId !== original.correlationId) throw new ContractFailure()
      }
      if (command.kind === 'opening-count' && !firstAttempt) {
        // The identical POST verifies the full original command, including
        // the scanned alias. The event records the registered spelling.
        const body = command.body
        const page = await api.openingCounts(command.workspaceId, body.positionId, { commandId: body.commandId })
          .catch(reason => {
            if (reason instanceof ApiFailure && (reason.status === 401 || reason.detail?.code === 'workspace_mismatch')) throw reason
            throw new ContractFailure()
          })
        const event = page.events[0]
        if (!page.complete || !event || event.id !== receipt.entityId || event.correlationId !== receipt.correlationId ||
            event.revision !== receipt.revision || event.action !== body.action || event.runId !== body.runId ||
            event.locationId !== body.locationId || event.locationRevision !== body.expectedLocationRevision ||
            !sameLabel(event.locationCode, body.confirmedLocationCode) ||
            event.movementVersion !== body.expectedMovementVersion || event.ledgerQuantity !== body.expectedQuantity ||
            event.countedQuantity !== body.countedQuantity || event.shortageId !== body.shortageId ||
            event.witnessId !== body.witnessId || event.reason !== body.reason) throw new ContractFailure()
      }
      let cleanupIssue = ''
      if (command.kind === 'part-out' && command.setCountId &&
          !await retireSetCount(command.workspaceId, actor, command.body.sourcePositionId, command.setCountId))
        cleanupIssue = ' The posted count could not be cleared from this browser. Check the saved receipt.'
      if (command.kind === 'figure-bag' || (command.kind === 'add-part' && command.body.inspection)) {
        const bench = 'bv2:add-part:' + command.workspaceId + ':' + encodeURIComponent(actor)
        try { retireInspection(inspectionStorage(bench, command.body.purchaseId, command.body.catalogId), command.body.commandId) }
        catch { cleanupIssue = ' The local inspection could not be cleared. Check the saved receipt before starting another figure.' }
      }
      forget(command)
      loadPending()
      const savedNotice = { message: 'figure' in receipt
          ? receipt.figure.reference + (receipt.figure.placementId ? ' · Repair complete. One figure placed in stock.' : ' · Saved to Awaiting Parts. Write this code on the bag.')
          : 'Saved ' + commandLabel(command) + ' · revision ' + receipt.revision + '.',
        buildProject: command.kind === 'build-project' || command.kind === 'project-use'
          ? { id: receipt.entityId, commandId: receipt.commandId, revision: receipt.revision,
              ...(command.kind === 'project-use' ? { use: true as const, finished: !!command.body.output } : {}) } : undefined,
        savedBag: command.kind === 'figure-bag' ? command.body.commandId : undefined,
        addPart: command.kind === 'add-part' && 'addPart' in receipt ? { receipt: receipt.addPart,
          catalogId: command.body.catalogId, catalogRevision: command.body.catalogRevision, quantity: command.body.quantity,
          binCode: command.body.confirmedLocationCode } : undefined,
        setReceipt: command.kind==='set-inspection' ? inspectionLink(command.body.positionId,receipt.entityId) : undefined,
        capacityReceipt: command.kind==='location-capacity' ? capacityLink(command.body.locationId,receipt.entityId) : undefined,
        registryReceipt: command.kind==='location-label' || command.kind==='location-archive' ? registryLink(command.body.locationId,receipt.entityId) : undefined,
        quarantineReceipt: command.kind === 'quarantine' || command.kind === 'quarantine-release' ? quarantineLink(command.body.locationId, command.body.positionId, receipt.entityId) : undefined,
        withdrawalLink: command.kind === 'offer-withdrawal' ? draftBackingLink(command.body.locationId,command.body.positionId,'receipts',receipt.entityId) : undefined,
        partOutReceipt: command.kind==='part-out' ? partOutLink(command.body.sourcePositionId,receipt.entityId) : undefined,
        recoveryReceipt: command.kind==='stock-loss-recovery' ? recoveryLink(command.body.locationId,command.body.positionId,command.body.postingId,receipt.entityId) : undefined,
        closureReceipt: command.kind==='shortage-closure' ? closureLink(command.body.locationId,command.body.positionId,command.body.caseId,'receipt',receipt.entityId) : undefined,
        recountLink: command.kind === 'recount' ? '#inventory/recounts/' + receipt.entityId : undefined,
        correlationId: receipt.correlationId, lossLink: command.kind === 'stock-loss' ? lossReceiptLink(command.body.locationId,command.body.positionId,receipt.entityId) : undefined,
        countLink: command.kind === 'count' ? countReceiptLink(command.body.locationId, receipt.entityId) : undefined,
        openingCountLink: command.kind === 'opening-count'
          ? '#inventory/opening-count/' + command.body.positionId + '/' + command.body.commandId : undefined,
        inspectedPosition: command.kind === 'finished-inspection' ? receipt.entityId : undefined,
        finishedPosition: command.kind === 'finished-transfer' ? receipt.entityId : undefined,
        disposedPosition: command.kind === 'finished-disposition' || command.kind === 'finished-draft' || command.kind === 'finished-ownership' ? receipt.entityId : undefined,
        transferDestination: command.kind === 'transfer' || command.kind === 'project-custody' ? receipt.entityId : undefined,
        putawayPosition: command.kind === 'putaway' ? receipt.entityId : undefined,
        sourceLocationId: command.kind === 'transfer' || command.kind === 'project-custody' ? command.body.sourceLocationId : undefined }
      if (command.kind === 'count' || command.kind === 'stock-loss' || command.kind === 'stock-loss-recovery' || command.kind === 'quarantine' || command.kind === 'quarantine-release') {
        // These flows open an authenticated, exact receipt. Keep writes fenced while the directory refreshes.
        const read = await beginRefresh()
        if (read?.workspaceId !== command.workspaceId) return
        notice.value = savedNotice
      } else {
        notice.value = { ...savedNotice, message: savedNotice.message + cleanupIssue }
        await refresh()
      }
      return receipt
    } catch (reason) {
      if (expired(reason)) return
      if (reason instanceof ApiFailure && reason.status === 413 && reason.detail?.code === 'request_too_large') {
        await resolveSizeRejection(command, reason, firstAttempt)
      } else if (reason instanceof ApiFailure && reason.status === 426 && reason.detail?.code === 'finished_buyers_upgrade_required') {
        if (firstAttempt) { forget(command); loadPending() }
        error.value = firstAttempt ? 'Refresh Workbench to review the finished item’s buyer reservation.' :
          'The original command is pending. Reconnect to a compatible Workbench to verify its receipt.'
      } else if (command.kind === 'finished-ownership' && reason instanceof ApiFailure &&
          reason.status === 426 && reason.detail?.code === 'finished_ownership_upgrade_required') {
        if (firstAttempt) { forget(command); loadPending() }
        error.value = firstAttempt ? 'Refresh Workbench before recording simulator listing ownership.' :
          'The original listing decision is pending. Reconnect to a compatible version to verify it.'
      } else if (reason instanceof ApiFailure && reason.status === 426 && reason.detail?.code === 'pooled_offer_client_upgrade_required' &&
          command.kind === 'offer-withdrawal' && command.body.expectedTotalOfferBackedQuantity === undefined) {
        // The server looks up an exact original receipt before asking for current whole-offer backing.
        forget(command)
        loadPending()
        if (session.value?.workspaceId === command.workspaceId) {
          error.value = 'Review the current backing across all purchases before confirming a new withdrawal. Reference ' + reason.detail.correlationId + '.'
        }
      } else if (reason instanceof ApiFailure && reason.status === 400 && reason.detail?.code === 'invalid_json' &&
          (('setContents' in command.body && command.body.setContents) ||
            (command.kind === 'part-out' && command.body.outputs.some(output => output.setContents)) ||
            (command.kind === 'offer-withdrawal' && command.body.expectedTotalOfferBackedQuantity !== undefined))) {
        if (firstAttempt) {
          forget(command)
          loadPending()
        }
        while (readState.value === 'loading') {
          await new Promise<void>(resolve => watch(readState, () => resolve(), {once:true}))
        }
        if (session.value?.workspaceId === command.workspaceId && readState.value !== 'disconnected') {
          error.value = (firstAttempt ? 'The server could not record these details. Check the server version before trying again.' :
            'Confirmation is still pending. Reconnect to the updated server to verify the original command.') + ' Reference ' + reason.detail.correlationId + '.'
        }
      } else if (command.kind === 'offer' && reason instanceof ApiFailure && reason.detail && (
          (command.body.currency && reason.status === 400 && reason.detail.code === 'invalid_json') ||
          (!command.body.currency && reason.status === 409 && reason.detail.code === 'offer_price_reentry_required'))) {
        const needsReentry = reason.detail.code === 'offer_price_reentry_required'
        // The server checks for an exact saved receipt before requiring a new price.
        if (firstAttempt || needsReentry) {
          forget(command)
          loadPending()
        }
        // Navigation can start a new session read while the original write is in flight.
        while (readState.value === 'loading') {
          await new Promise<void>(resolve => watch(readState, () => resolve(), { once: true }))
        }
        if (session.value?.workspaceId !== command.workspaceId || readState.value === 'disconnected') return
        const reference = ' Reference ' + reason.detail.correlationId + '.'
        if (needsReentry) {
          error.value = 'Verify the original intended unit price, then enter the selling currency and price again in Prepare offer.' + reference
        } else if (firstAttempt) {
          error.value = 'The server rejected the draft with selling currency ' + command.body.currency +
            '. Check the server version before trying again.' + reference
        } else {
          error.value = 'Confirmation is still pending. Reconnect to a server that supports the original draft currency ' +
            command.body.currency + ' and retry the command.' + reference
          readState.value = 'disconnected'
        }
      } else if (reason instanceof ApiFailure && reason.detail?.code === 'workspace_mismatch') {
        await refresh()
        error.value = 'The workspace changed. The original command is held for its issuing workspace.'
      } else if (isOwnershipCommand(command) && reason instanceof ApiFailure && reason.detail &&
          ['lot_ownership_stale', 'lot_ownership_blocked', 'lot_set_contents_mismatch',
            'lot_binding_retired', 'unknown_lot_binding', 'unknown_order_lot', 'order_lot_already_resolved',
            'invalid_lot_ownership_command'].includes(reason.detail.code)) {
        forget(command)
        loadPending()
        await refresh()
        error.value = explain(reason) + ' Review current lot ownership before confirming again.'
      } else if ((command.kind === 'finished-ownership' || command.kind === 'finished-draft' || command.kind === 'finished-transfer' || command.kind === 'finished-inspection' || command.kind === 'finished-disposition' || command.kind === 'project-opening-reservation' || command.kind === 'project-opening-link' || command.kind === 'build-project' || command.kind === 'project-use' || command.kind === 'project-custody' ||
          ((command.kind === 'stock-loss' || command.kind === 'quarantine') && command.body.projectRelease) || command.kind === 'hold' || command.kind === 'hold-release') &&
          reason instanceof ApiFailure && reason.detail?.code === 'command_mismatch') {
        const original = command.kind === 'finished-disposition' || command.kind === 'finished-draft' || command.kind === 'finished-ownership' ? 'finished item' : 'project or hold'
        error.value = 'Confirmation is still pending. The recorded command differs from this ' + original + ' command. Review the original command. Reference ' +
          reason.detail.correlationId + '.'
        readState.value = 'disconnected'
      } else if ((command.kind === 'project-opening-link' || command.kind === 'project-opening-reservation') && reason instanceof ApiFailure && reason.detail &&
          ['project_opening_stale', 'project_opening_confirmation', 'project_hold_limit', 'opening_valuation_incomplete'].includes(reason.detail.code)) {
        forget(command)
        loadPending()
        await refresh()
        error.value = explain(reason)
      } else if (command.kind === 'opening-count' && reason instanceof ApiFailure && reason.detail?.code === 'command_mismatch') {
        error.value = 'Confirmation is still pending. The saved opening count differs from this command. Reference ' +
          reason.detail.correlationId + '.'
        readState.value = 'disconnected'
      } else if (command.kind === 'opening-count' && reason instanceof ApiFailure && reason.detail &&
          ['invalid_opening_count', 'unknown_opening_position', 'opening_count_stale', 'opening_count_bin',
            'opening_count_identity', 'opening_count_witness', 'opening_valuation_incomplete'].includes(reason.detail.code)) {
        forget(command)
        loadPending()
        await refresh()
        error.value = explain(reason)
      } else if ((isOwnershipCommand(command) || command.kind === 'customer-demand-hold-release' || command.kind === 'add-part' ||
          command.kind === 'figure-bag' || command.kind === 'figure-repair') &&
          reason instanceof ApiFailure && reason.detail?.code === 'command_mismatch') {
        const original = command.kind === 'figure-bag' || command.kind === 'figure-repair' ? 'figure save'
          : command.kind === 'add-part' ? 'Add Part save'
          : command.kind === 'customer-demand-hold-release' ? 'buyer hold release' : 'lot ownership command'
        error.value = 'Confirmation is still pending. The recorded request differs from the original ' + original + '. Reference ' + reason.detail.correlationId + '.'
        readState.value = 'disconnected'
      } else if ((command.kind === 'pooled-offer' || command.kind === 'invoice-component') && !firstAttempt && reason instanceof ApiFailure &&
          reason.status === 409 && reason.detail?.code === 'command_mismatch') {
        const original = command.kind === 'pooled-offer' ? 'offer' : 'invoice entry'
        error.value = 'Confirmation is still pending. The recorded request differs from the original ' + original + '. Reference ' +
          reason.detail.correlationId + '.'
        readState.value = 'disconnected'
      } else if (reason instanceof ApiFailure && reason.detail && (confirmsCapacityRejection(command,reason) ||
          ['invalid_quarantine','unknown_quarantine_receipt','quarantine_position_mismatch','quarantine_bin_conflict','quarantine_catalog_conflict',
            'quarantine_shortage_open','quarantine_quantity_unavailable','quarantine_capacity_unavailable','stock_loss_quarantine_unresolved','invalid_draft_backing_withdrawal','draft_backing_bin_conflict','draft_backing_position_mismatch','draft_backing_offer_mismatch',
            'draft_backing_authority_unverified','draft_backing_quantity_unavailable','draft_backing_total_conflict','invalid_recount', 'empty_recount_preview', 'recount_preview_used', 'unknown_recount_preview',
            'figure_pending','figure_bin','figure_source','figure_revision','figure_shortage','figure_grade','figure_conflict',
            'figure_catalog','figure_currency','figure_output','figure_input','figure_bag','figure_cost',
            'stock_notes_invalid','stock_description_mismatch','pooled_offer_unapplied','set_contents_mismatch','set_contents_unverified','set_contents_not_set','set_contents_already_recorded','set_inspection_identity',
            'set_inspection_committed','set_inspection_quantity','set_inspection_bin','invalid_set_inspection',
            'invalid_location_capacity','invalid_location_label','invalid_location_archive','invalid_location_registry_command','duplicate_location_label','location_destination_archived',
            'storage_fit_conflict','storage_rule_stale','invalid_storage_rule',
            'bin_lock_conflict','bin_lock_stale','bin_lock_disabled','bin_lock_identity','bin_lock_state','bin_lock_archived','bin_lock_policy_stale',
            'location_archive_stock_changed','finished_return_bin_required','finished_return_catalog_required','finished_tote_occupied',
            'location_already_archived','location_label_mismatch','invalid_reference', 'duplicate_reference', 'invalid_receiving', 'duplicate_receiving_reference',
            'revision_conflict', 'command_mismatch', 'invoice_currency_mismatch', 'catalog_ineligible', 'catalog_reconfirmation_required', 'bin_confirmation_mismatch',
            'quantity_unavailable', 'delivery_mismatch', 'backing_mismatch', 'invalid_transfer', 'transfer_source_mismatch', 'invalid_finished_inspection', 'invalid_finished_disposition', 'finished_review_required', 'invalid_finished_ownership', 'finished_ownership_conflict', 'finished_buyer_reserved', 'invalid_finished_draft', 'finished_draft_conflict', 'finished_draft_reduction',
            'station_evidence_unavailable', 'intake_identity_changed', 'intake_evidence_mismatch', 'intake_evidence_used', 'intake_weight_stale',
            'intake_label_not_minifigure', 'intake_label_station_missing', 'invalid_station_request',
            'transfer_bin_confirmation_mismatch', 'transfer_quantity_unavailable', 'transfer_backing_unavailable', 'transfer_all_backing_requires_full', 'unknown_location',
            'invalid_count', 'count_position_mismatch', 'count_bin_confirmation_mismatch', 'stock_shortage_open', 'invalid_hold', 'hold_position_mismatch',
            'hold_bin_confirmation_mismatch', 'hold_catalog_ineligible', 'hold_quantity_unavailable', 'hold_shortage_frontier_conflict',
            'invalid_customer_demand','customer_demand_stale','customer_demand_release_blocked','customer_demand_priority','buyer_reserved_stock_unavailable',
            'reserved_stock_unavailable','invalid_stock_loss','stock_loss_position_mismatch','stock_loss_bin_confirmation_mismatch',
            'stock_loss_case_conflict','stock_loss_observation_conflict','stock_loss_no_loss','stock_loss_protected_shortfall',
            'stock_loss_offer_reduction_mismatch','offer_reduction_requires_draft','stock_loss_quarantine_attribution_mismatch','invalid_shortage_closure','shortage_closure_position_mismatch',
            'shortage_closure_bin_conflict','shortage_closure_case_conflict','shortage_closure_observation_conflict',
            'shortage_closure_count_not_exact','shortage_closure_commitments_inconsistent','invalid_stock_loss_recovery','stock_loss_recovery_scope',
            'stock_loss_recovery_bin','stock_loss_recovery_catalog','stock_loss_recovery_amount','invalid_stock_part_out','part_out_scope','part_out_bin',
            'part_out_catalog','part_out_amount','part_out_identity_gain','part_out_cost_mismatch'].includes(reason.detail.code))) {
        forget(command)
        loadPending()
        if (reason.status === 409) await refresh()
        error.value = explain(reason,workspace.value?.locations)
      } else {
        // The gateway, transport or client may fail after commit. Keep the exact payload for replay.
        const message=reason instanceof ApiFailure && reason.detail?.code==='location_capacity_exceeded'
          ? 'The capacity response could not be verified for this command.' : explain(reason)
        error.value = 'Command confirmation is pending. ' + message
        readState.value = 'disconnected'
      }
    } finally {
      submitting.value = false
    }
  }

  async function create(input: { kind: 'catalog'; fields: CatalogInput } | { kind: 'location'; fields: LocationInput }, workspaceId: string) {
    const identity = { commandId: crypto.randomUUID(), expectedRevision: 0 }
    const command: Command = input.kind === 'catalog'
      ? { workspaceId, kind: 'catalog', body: { ...input.fields, ...identity } }
      : { workspaceId, kind: 'location', body: { ...input.fields, ...identity } }
    return record(command)
  }
  async function record(command: Command) {
    loadPending()
    if (!canCreate.value || command.workspaceId !== session.value?.workspaceId) return
    try {
      remember(command)
      loadPending()
    } catch (reason) {
      if (reason instanceof InvalidCommand) { error.value = reason.message; return }
      if (reason instanceof DOMException && reason.name === 'QuotaExceededError') {
        error.value = 'The request has not been sent. This browser has insufficient recovery storage for this command.'
        return
      }
      journalError.value = 'This browser could not save the command for recovery. The request has not been sent.'
      return
    }
    return send(command, true)
  }

  return { session, workspace, activityWorkspace, receiving, signedOut, readState, error, notice, pending, held, journalError, authBusy, submitting,
    canSend, canCreate, refresh, signIn, signOut, create, record, send, expired }
}
