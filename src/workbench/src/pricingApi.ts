import { ApiFailure, ContractFailure, read } from './api'
import type { components } from './schema'
import * as validate from './validators.cjs'

type Schema = components['schemas']
export type PricingPage = Schema['PricingPage']
export type PricingLot = Schema['PricingLot']
export type PricingLotHistory = Schema['PricingLotHistory']
export type PricingRule = Schema['PricingRule']
export type PricingBatch = Schema['PricingBatch']
export type PricingLine = Schema['PricingLine']
export type PricingMoney = Schema['PricingMoney']

export type PricingRequest =
  | { kind: 'rule'; body: Schema['PricingRuleCommand'] }
  | { kind: 'control'; bindingId: string; body: Schema['PricingControlCommand'] }
  | { kind: 'refresh'; bindingId: string; body: Schema['PricingRefreshCommand'] }
  | { kind: 'preview'; body: Schema['PricingPreviewCommand'] }
  | { kind: 'send'; batchId: string; body: Schema['PricingSendCommand'] }

const headers = (workspaceId: string) => ({ 'X-Workspace-Id': workspaceId })
const lots = (bindingId: string) => 'pricing/lots/' + encodeURIComponent(bindingId)
const batches = (batchId: string) => 'pricing/batches/' + encodeURIComponent(batchId)
function query(params: Record<string, string | undefined>) {
  const value = new URLSearchParams()
  for (const [key, part] of Object.entries(params)) if (part) value.set(key, part)
  return value.size ? '?' + value : ''
}

export const pricingApi = {
  page: (workspaceId: string, after?: string) =>
    read('pricing' + query({ after }), validate.PricingPage, { headers: headers(workspaceId) }),
  async lot(workspaceId: string, id: string, before?: string) {
    const result = await read(lots(id) + query({ before }), validate.PricingLotHistory, { headers: headers(workspaceId) })
    if (result.lot.lot.bindingId !== id) throw new ContractFailure()
    return result
  },
  async rules(workspaceId: string, currency: string, before?: number) {
    const result = await read('pricing/rules' + query({ currency, before: before?.toString() }),
      validate.PricingRuleHistory, { headers: headers(workspaceId) })
    if (result.some(rule => rule.currency !== currency)) throw new ContractFailure()
    return result
  },
  async batch(workspaceId: string, id: string) {
    const result = await read(batches(id), validate.PricingBatch, { headers: headers(workspaceId) })
    if (result.id !== id) throw new ContractFailure()
    return result
  },
  async write(workspaceId: string, csrf: string, request: PricingRequest) {
    const options = {
      method: 'POST',
      headers: { ...headers(workspaceId), 'X-CSRF-Token': csrf, 'Content-Type': 'application/json' },
      body: JSON.stringify(request.body)
    }
    switch (request.kind) {
      case 'rule': {
        const result = await read('pricing/rules', validate.PricingRule, options)
        if (result.id !== request.body.commandId || result.currency !== request.body.currency) throw new ContractFailure()
        return { result }
      }
      case 'control': {
        const result = await read(lots(request.bindingId) + '/controls', validate.PricingControl, options)
        if (result.id !== request.body.commandId || result.bindingId !== request.bindingId) throw new ContractFailure()
        return { result, bindingId: result.bindingId }
      }
      case 'refresh': {
        const result = await read(lots(request.bindingId) + '/refresh', validate.PricingGuideAttempt, options)
        if (result.id !== request.body.commandId || result.bindingId !== request.bindingId ||
            result.ruleId !== request.body.ruleId) throw new ContractFailure()
        return { result, bindingId: result.bindingId }
      }
      case 'preview': {
        const result = await read('pricing/batches', validate.PricingBatch, options)
        if (result.id !== request.body.commandId || result.lines.length !== request.body.bindingIds.length ||
            !request.body.bindingIds.every(id => result.lines.some(line => line.bindingId === id))) throw new ContractFailure()
        return { result, batchId: result.id }
      }
      case 'send': {
        const result = await read(batches(request.batchId) + '/send', validate.PricingBatch, options)
        if (result.id !== request.batchId || result.token !== request.body.token ||
            result.sendCommandId !== request.body.commandId) throw new ContractFailure()
        return { result, batchId: result.id }
      }
    }
  }
}

const guid = (id: unknown) => typeof id === 'string' && /^[0-9a-f-]{36}$/i.test(id)
function validPending(value: unknown): value is PricingRequest {
  if (value === null || typeof value !== 'object' || !('kind' in value) || !('body' in value)) return false
  switch (value.kind) {
    case 'rule': return validate.PricingRuleCommand(value.body)
    case 'preview': return validate.PricingPreviewCommand(value.body)
    case 'control': return 'bindingId' in value && guid(value.bindingId) && validate.PricingControlCommand(value.body)
    case 'refresh': return 'bindingId' in value && guid(value.bindingId) && validate.PricingRefreshCommand(value.body)
    case 'send': return 'batchId' in value && guid(value.batchId) && validate.PricingSendCommand(value.body)
    default: return false
  }
}
const prefix = (workspaceId: string) => 'brickvault.v2.pricing.pending.' + workspaceId + '.'
export function pendingPricing(workspaceId: string) {
  return Object.keys(localStorage).filter(key => key.startsWith(prefix(workspaceId))).map(key => {
    const value: unknown = JSON.parse(localStorage.getItem(key) || 'null')
    if (!validPending(value) || key !== prefix(workspaceId) + value.body.commandId)
      throw new Error('The saved pricing request is unreadable. Review its receipt in the pricing journal.')
    return value
  })
}
export function keepPricing(workspaceId: string, request: PricingRequest) {
  localStorage.setItem(prefix(workspaceId) + request.body.commandId, JSON.stringify(request))
}
export function clearPricing(workspaceId: string, request: PricingRequest) {
  localStorage.removeItem(prefix(workspaceId) + request.body.commandId)
}
export function finalPricingFailure(cause: unknown) {
  return cause instanceof ApiFailure && !!cause.detail?.code && [
    'invalid_pricing', 'pricing_binding_retired', 'pricing_rule_changed', 'pricing_guide_identity_unverified',
    'pricing_selection_changed', 'pricing_batch_sent', 'pricing_write_in_progress', 'revision_conflict',
    'unknown_pricing_lot', 'unknown_pricing_batch'
  ].includes(cause.detail.code)
}
