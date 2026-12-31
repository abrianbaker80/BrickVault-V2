import type { Catalog } from './api'

export type SetItem = {
  kind: 'part' | 'minifigure'
  number: string
  color: number | null
  condition: 'new' | 'used'
  quantity: number
}

export const setListBytes = 512 * 1024
const maxRows = 2_000
const maxPieces = 1_000_000
const fieldNames = new Set(['ITEMTYPE', 'ITEMID', 'COLOR', 'CONDITION', 'MINQTY', 'QTY'])

function children(parent: Element, name: string, label: string) {
  if (parent.tagName !== name || parent.namespaceURI || parent.attributes.length ||
      [...parent.childNodes].some(node => node.nodeType !== Node.ELEMENT_NODE &&
        (node.nodeType !== Node.TEXT_NODE || !/^[ \t\r\n]*$/.test(node.textContent ?? ''))))
    throw new Error(label + 'Use a plain ' + name + ' element containing only the expected fields.')
  return [...parent.children]
}

function positive(value: string | undefined, maximum: number) {
  return value !== undefined && /^[1-9][0-9]*$/.test(value) && Number(value) <= maximum
}

function readRow(item: Element, label: string): SetItem {
  const fields = new Map<string, string>()
  for (const field of children(item, 'ITEM', label)) {
    const name = field.tagName
    if (!fieldNames.has(name) || fields.has(name) || field.namespaceURI || field.attributes.length ||
        [...field.childNodes].some(node => node.nodeType !== Node.TEXT_NODE))
      throw new Error(label + 'Use each supported field once, with plain text only.')
    fields.set(name, field.textContent ?? '')
  }
  const kind = fields.get('ITEMTYPE'), number = fields.get('ITEMID'), condition = fields.get('CONDITION')
  if ((kind !== 'P' && kind !== 'M') || !number || number !== number.trim() || number.length > 64 ||
      /[\u0000-\u001f]/.test(number) || (condition !== 'N' && condition !== 'U'))
    throw new Error(label + 'Use ITEMTYPE P or M, an exact ITEMID and CONDITION N or U.')
  const count = fields.get('QTY') ?? fields.get('MINQTY')
  if (fields.has('QTY') === fields.has('MINQTY') || !positive(count, maxPieces))
    throw new Error(label + 'Choose one positive QTY or MINQTY up to 1,000,000.')
  const color = fields.get('COLOR')
  if (kind === 'P' && !positive(color, 2_147_483_647))
    throw new Error(label + 'A part requires a positive COLOR.')
  if (kind === 'M' && color !== undefined && color !== '0')
    throw new Error(label + 'For a minifigure, omit COLOR or use 0.')
  return { kind: kind === 'P' ? 'part' : 'minifigure', number, color: kind === 'P' ? Number(color) : null,
    condition: condition === 'N' ? 'new' : 'used', quantity: Number(count) }
}

export function parseSetList(text: string): SetItem[] {
  if (text.length > setListBytes || new TextEncoder().encode(text).length > setListBytes)
    throw new Error('Choose a UTF-8 set list no larger than 512 KiB.')
  const body = text.replace(/^\uFEFF/, '').replace(
    /^<\?xml[ \t\r\n]+version[ \t\r\n]*=[ \t\r\n]*(?:"1\.0"|'1\.0')(?:[ \t\r\n]+encoding[ \t\r\n]*=[ \t\r\n]*(?:"[Uu][Tt][Ff]-8"|'[Uu][Tt][Ff]-8'))?[ \t\r\n]*\?>/, '')
  if (body.includes('<!') || body.includes('<?'))
    throw new Error('Use plain UTF-8 XML with only the INVENTORY and item fields.')
  const doc = new DOMParser().parseFromString(body, 'application/xml')
  if (doc.getElementsByTagName('parsererror').length) throw new Error('Choose a well-formed INVENTORY XML file.')
  const rows = children(doc.documentElement, 'INVENTORY', '')
  if (!rows.length || rows.length > maxRows) throw new Error('Choose a set list with 1 to 2,000 items.')
  let pieces = 0
  const seen = new Set<string>()
  return rows.map((item, index) => {
    const label = 'Row ' + (index + 1) + ' · '
    const row = readRow(item, label)
    const key = JSON.stringify([row.kind, row.number, row.color, row.condition])
    if (seen.has(key)) throw new Error(label + 'Duplicate item. Keep one quantity for each distinct item.')
    seen.add(key)
    pieces += row.quantity
    if (pieces > maxPieces) throw new Error(label + 'The set list exceeds 1,000,000 pieces in total.')
    return row
  })
}

// The list cannot distinguish catalog sources or variants. Return every exact candidate for review.
export function setMatches(item: Catalog, spec: SetItem): boolean {
  if (!item.integrationEligible || item.mapping !== 'confirmed' || item.itemType !== spec.kind ||
      item.itemNumber !== spec.number || item.condition !== spec.condition ||
      (item.completeness !== 'complete' && item.completeness !== 'not-applicable')) return false
  if (spec.kind === 'part')
    return spec.color !== null && spec.color > 0 && item.colorState === 'known' && item.colorId === spec.color
  return spec.color === null && ((item.colorState === 'not-applicable' && item.colorId === null) ||
    (item.colorState === 'known' && item.colorId === 0))
}
