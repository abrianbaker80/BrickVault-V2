import { api, ApiFailure, ContractFailure, type Location, type TransferPosition } from './api'
import { checkStoragePlacement, readStorageRules, type StorageRules, type StorageCheck } from './storageRules'

const receiptPageLimit = 4
const fitCheckLimit = 8

type Address = { cabinet: string; drawer: number; slot: number }
type NextBin = { bin: Location; fit: StorageCheck }

function currentAddresses(settings: StorageRules, source: Location, destinations: Location[]) {
  const byId = new Set([source, ...destinations].map(bin => bin.id))
  const addresses = new Map<string, Address>()
  for (const bin of settings.bins) {
    if (byId.has(bin.locationId) && bin.cabinet && bin.drawer !== null && bin.slot !== null)
      addresses.set(bin.locationId, { cabinet: bin.cabinet.toLowerCase(), drawer: bin.drawer, slot: bin.slot })
  }
  return addresses
}

function orderedCandidates(source: Location, destinations: Location[], settings: StorageRules) {
  const cabinets = new Map(settings.bins.map(row => [row.locationId, row.cabinet ?? '']))
  destinations = destinations.filter(bin => [bin.code, bin.name, cabinets.get(bin.id) ?? ''].every(label =>
    label.trim().toLowerCase() !== 'unassigned' && !/smoke-bin-|smk-/i.test(label)))
  const addresses = currentAddresses(settings, source, destinations)
  const origin = addresses.get(source.id)
  const compareAddress = (a: Address, b: Address) => a.drawer - b.drawer || a.slot - b.slot
  const structured = origin ? destinations.flatMap(bin => {
    const address = addresses.get(bin.id)
    return address && address.cabinet === origin.cabinet && compareAddress(address, origin) > 0 ? [{ bin, address }] : []
  }).sort((a, b) => compareAddress(a.address, b.address) || a.bin.code.localeCompare(b.bin.code))
    .map(entry => entry.bin) : []

  const code = /^(.*?)(\d+)$/.exec(source.code)
  if (!code) return structured
  const candidates = new Set(structured)
  const [, prefix, suffix] = code
  const start = BigInt(suffix)
  // Search the active registry, not the gaps in the numbering. Preserve
  // padding and permit natural carry into an extra digit.
  const numbered = destinations.flatMap(bin => {
    const match = /^(.*?)(\d+)$/.exec(bin.code)
    if (!match || match[1].toLowerCase() !== prefix.toLowerCase()) return []
    const number = BigInt(match[2])
    if (number <= start || number.toString().padStart(suffix.length, '0') !== match[2]) return []
    return [{ bin, number }]
  })
  numbered.sort((a, b) => a.number < b.number ? -1 : a.number > b.number ? 1 : 0)
  for (const row of numbered) candidates.add(row.bin)
  return [...candidates]
}

export async function startNextBinSearch(workspace: string, source: Location, destinations: Location[]) {
  const settings = await readStorageRules(workspace)
  return {
    candidates: orderedCandidates(source, destinations, settings),
    allocated: new Set<string>(),
    positions: new Set<string>(),
    cursors: new Set<string>(),
    cursor: '',
    receiptComplete: false,
    index: 0
  }
}

type Search = Awaited<ReturnType<typeof startNextBinSearch>>

export type NextBinResult =
  | { kind: 'found'; suggestion: NextBin }
  | { kind: 'more-receipt' | 'incomplete-receipt' | 'more-fit' | 'receipt-changed' | 'none' }

export async function checkNextBins(search: Search, workspace: string, position: TransferPosition, quantity: number,
  possible: (bin: Location) => boolean, current: () => boolean): Promise<NextBinResult | undefined> {
  if (!search.candidates.length) return { kind: 'none' }
  const line = position.layer

  // The scoped cursor reads one receipt revision. A continuation of fit checks
  // only needs to verify that revision; the verified allocation list stays valid.
  const pages = search.receiptComplete ? 1 : receiptPageLimit
  try {
    for (let index = 0; index < pages; index++) {
      const receipt = await api.receiptLot(line.deliveryId, search.receiptComplete ? '' : search.cursor, '')
      if (!current()) return
      if (receipt.purchaseId !== line.purchaseId) throw new ContractFailure()
      if (receipt.purchaseRevision !== position.purchaseRevision) return { kind: 'receipt-changed' }
      if (!receipt.complete) return { kind: 'incomplete-receipt' }
      if (search.receiptComplete) break

      const ids = new Set(receipt.positions.map(({ layer }) => layer.placementId))
      const total = search.positions.size + ids.size
      const next = receipt.nextPositionAfter
      if (ids.size !== receipt.positions.length || [...ids].some(id => search.positions.has(id)) ||
          (next ? total >= receipt.positionCount || search.cursors.has(next) : total !== receipt.positionCount))
        throw new ContractFailure()

      for (const { location, layer } of receipt.positions) {
        search.positions.add(layer.placementId)
        if (layer.quantity > 0) search.allocated.add(location.id)
      }
      if (!next) {
        search.receiptComplete = true
        break
      }
      search.cursors.add(next)
      search.cursor = next
    }
  } catch (reason) {
    if (reason instanceof ApiFailure && reason.status === 409 && reason.detail?.code === 'stale_lot_page')
      return { kind: 'receipt-changed' }
    throw reason
  }
  if (!search.receiptComplete) return { kind: 'more-receipt' }

  let checked = 0
  while (search.index < search.candidates.length) {
    const bin = search.candidates[search.index]
    if (search.allocated.has(bin.id) || !possible(bin)) {
      search.index++
      continue
    }
    if (checked === fitCheckLimit) return { kind: 'more-fit' }
    const fit = await checkStoragePlacement(workspace, bin.id, line.catalogId, line.catalogRevision, quantity)
    if (!current()) return
    checked++
    search.index++
    if (fit.allowed && possible(bin)) return { kind: 'found', suggestion: { bin, fit } }
  }
  return { kind: 'none' }
}
