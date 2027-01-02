import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ApiFailure, ContractFailure, read } from './api'
import * as valid from './validators.cjs'

type Context = { workspaceId: string; orderId: string; csrf: string }
type Saved = { id: string; kind: string; digest: string }
const idPattern = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
function canonical(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonical)
  if (value && typeof value === 'object')
    return Object.fromEntries(Object.entries(value).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0)
      .map(([key, item]) => [key, canonical(item)]))
  return value
}

export function useFulfillmentCommand(props: Context) {
  const prefix = () => 'bv2:fulfillment:' + props.workspaceId + ':' + props.orderId + ':'
  const entries = ref<Saved[]>([])
  const busy = ref(false)
  const storageError = ref(false)
  function load() {
    const found: Saved[] = []
    try {
      for (let index = 0; index < localStorage.length; index++) {
        const key = localStorage.key(index)
        if (!key?.startsWith(prefix())) continue
        const item: Saved = JSON.parse(localStorage.getItem(key)!)
        if (!idPattern.test(item.id) || key !== prefix() + item.id ||
            !/^(fulfillment-(opening-pick|opening-pack|opening-handoff|opening-reservation|custody|postage|document|dispatch|address|refund)|financial-settlement)$/.test(item.kind) ||
            !/^[a-f0-9]{64}$/.test(item.digest)) throw new Error('Unreadable fulfillment journal.')
        found.push(item)
      }
      entries.value = found.sort((a, b) => a.id.localeCompare(b.id))
      storageError.value = false
    } catch {
      storageError.value = true
    }
  }
  load()
  onMounted(() => window.addEventListener('storage', load))
  onBeforeUnmount(() => window.removeEventListener('storage', load))
  const pending = computed(() => entries.value[0] ?? null)
  const options = (body: object, locationContract = false, manifest = false) => ({
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Workspace-Id': props.workspaceId, 'X-CSRF-Token': props.csrf,
      ...(manifest ? { 'X-BrickVault-Finished-Manifest': '1' } : {}),
      ...(locationContract ? { 'X-BV-Location-Contract': '2' } : {}) },
    body: JSON.stringify(body)
  })
  async function submit(path: string, kind: string, body: object) {
    load()
    if (busy.value || pending.value || storageError.value) throw new Error('Inspect the pending action before submitting a new one.')
    busy.value = true
    const id = crypto.randomUUID()
    const storageKey = prefix() + id
    try {
      const data = { ...body, commandId: id }
      const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(canonical({ path, data }))))
      const digest = Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, '0')).join('')
      localStorage.setItem(storageKey, JSON.stringify({ id, kind, digest }))
      load()
      try {
        const custody = kind === 'fulfillment-custody' && 'action' in body ? body.action : undefined
        const returned = custody === 'finished-return'
        const receipt = await read(path, valid.FulfillmentReceipt, options(data,
          kind === 'fulfillment-opening-pick' || custody === 'finished-restore' || returned, returned))
        if (receipt.commandId !== id || receipt.kind !== kind) throw new ContractFailure()
        localStorage.removeItem(storageKey)
        return receipt
      } catch (error) {
        // A valid application rejection confirms this submission failed before commit.
        if (error instanceof ApiFailure && error.detail && [400, 403, 404, 409, 413, 422].includes(error.status) &&
            error.detail.code !== 'command_mismatch') localStorage.removeItem(storageKey)
        throw error
      }
    } finally { busy.value = false; load() }
  }
  async function resolve(reason?: string) {
    load()
    const entry = pending.value
    if (!entry || busy.value || storageError.value) return null
    const key = prefix() + entry.id
    busy.value = true
    try {
      const receipt = reason === undefined
        ? await read('fulfillment/commands/' + entry.id, valid.FulfillmentReceipt, { headers: { 'X-Workspace-Id': props.workspaceId } })
        : await read('fulfillment/closures', valid.FulfillmentReceipt, options({ commandId: entry.id, originalKind: entry.kind,
            orderId: props.orderId, clientDigest: entry.digest, reason }))
      if (receipt.commandId !== entry.id || (receipt.kind !== entry.kind && receipt.kind !== 'fulfillment-closure')) throw new ContractFailure()
      localStorage.removeItem(key)
      return receipt
    } finally { busy.value = false; load() }
  }
  return { submit, pending, busy, storageError, recover: () => resolve(), close: (reason: string) => resolve(reason) }
}
