import type { Catalog } from './api'
import { activeDemand, listPlan, type Project } from './buildProjects'

export type WantedItem = { number: string; color: number; condition: 'new' | 'used'; quantity: number }
const limit = 500, maxQuantity = 1_000_000
export const maxFileBytes = 512 * 1024

function identity(item: WantedItem) {
  return JSON.stringify([item.number.toUpperCase(), item.color, item.condition])
}

// Source and variant have no fields in this XML format. Selection must stay explicit.
export function representable(item: Catalog) {
  return item.integrationEligible && item.itemType === 'part' && item.colorState === 'known' &&
    item.colorId !== null && item.colorId > 0 && (item.condition === 'new' || item.condition === 'used') &&
    (item.completeness === 'complete' || item.completeness === 'not-applicable') &&
    item.itemNumber === item.itemNumber.trim() && !/[\u0000-\u001f\ufffe\uffff]/.test(item.itemNumber)
}

export function matches(item: Catalog, row: WantedItem) {
  return representable(item) && item.itemNumber === row.number && item.colorId === row.color && item.condition === row.condition
}

export function wantedList(projects: Project[], projectId?: string) {
  const issues = new Set<string>()
  const identities = new Set<string>()
  const active = projects.filter(project => listPlan(project, projectId))
  for (const plan of active) {
    for (const line of plan.lines) {
      if (line.holds.some(hold => !hold.credited))
        issues.add(plan.name + ' · Review the protected hold for ' + line.catalog.itemNumber + ' before exporting.')
      if (line.catalog.revision !== line.currentRevision)
        issues.add(plan.name + ' · Review catalog change for ' + line.catalog.itemNumber + ' before exporting.')
    }
  }
  const rows = activeDemand(active, projectId).flatMap(group => {
    const quantity = group.required - group.available
    if (quantity <= 0) return []
    const item = group.catalog
    if (!representable(item) || item.colorId === null || item.condition === 'unknown') {
      issues.add(item.itemNumber + ' · Only complete parts or parts with no applicable completeness, a positive color ID and new or used condition can be exported.')
      return []
    }
    if (quantity > maxQuantity) issues.add(item.itemNumber + ' · Choose a smaller scope. The limit is 1,000,000 pieces per row.')
    const row: WantedItem = { number: item.itemNumber, color: item.colorId, condition: item.condition, quantity }
    if (identities.has(identity(row))) issues.add(row.number + ' · Different catalog records would become the same XML item. Review each project separately.')
    identities.add(identity(row))
    return [{ group, row }]
  })
  if (rows.length > limit) issues.add('Choose a smaller scope. A wanted list can include up to 500 distinct parts.')
  return { rows, issues: [...issues], count: active.length }
}

export function wantedXml(items: WantedItem[]) {
  const lines = items.map(item => {
    const number = item.number.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    return '  <ITEM><ITEMTYPE>P</ITEMTYPE><ITEMID>' + number + '</ITEMID><COLOR>' + item.color +
      '</COLOR><MINQTY>' + item.quantity + '</MINQTY><CONDITION>' + (item.condition === 'new' ? 'N' : 'U') + '</CONDITION></ITEM>'
  })
  return ['<?xml version="1.0" encoding="UTF-8"?>', '<INVENTORY>', ...lines, '</INVENTORY>', ''].join('\n')
}

function children(parent: Element) {
  if (parent.attributes.length || [...parent.childNodes].some(node =>
    node.nodeType !== Node.ELEMENT_NODE && (node.nodeType !== Node.TEXT_NODE || node.textContent?.trim())))
    throw new Error('Use only wanted-list fields without attributes or extra text.')
  return [...parent.children]
}

function positive(value: string, max: number) {
  return /^[1-9][0-9]*$/.test(value) && Number(value) <= max
}

// Accept only the five fields in a BrickVault parts wanted list. Do not silently drop price, remarks or alternate conditions.
export function parseWantedList(text: string): WantedItem[] {
  const body = text.replace(/^<\?xml\s+version=(?:"1\.0"|'1\.0')(?:\s+encoding=(?:"UTF-8"|'UTF-8'))?\s*\?>/i, '')
  if (body.includes('<!') || body.includes('<?')) throw new Error('Use plain XML without declarations, document types or processing instructions.')
  const root = new DOMParser().parseFromString(body, 'application/xml').documentElement
  if (root.tagName !== 'INVENTORY' || root.namespaceURI || root.getElementsByTagName('parsererror').length)
    throw new Error('Choose a valid INVENTORY XML file.')
  const items = children(root)
  if (!items.length || items.length > limit) throw new Error('Choose a list with 1 to 500 items.')
  const seen = new Set<string>()
  return items.map((item, index) => {
    const label = 'Row ' + (index + 1) + ' · '
    const fields = children(item)
    const get = (name: string) => fields.find(field => field.tagName === name)?.textContent ?? ''
    const number = get('ITEMID'), color = get('COLOR'), quantity = get('MINQTY'), condition = get('CONDITION')
    if (item.tagName !== 'ITEM' || fields.length !== 5 || fields.some(field => field.attributes.length || field.children.length) ||
        get('ITEMTYPE') !== 'P' || !number || number !== number.trim() || number.length > 64 || /[\u0000-\u001f]/.test(number) ||
        !positive(color, 2147483647) || !positive(quantity, maxQuantity) || !['N', 'U'].includes(condition))
      throw new Error(label + 'Use only ITEMTYPE P, ITEMID, a positive COLOR, MINQTY from 1 to 1,000,000 and CONDITION N or U.')
    const row: WantedItem = { number, color: Number(color), quantity: Number(quantity), condition: condition === 'N' ? 'new' : 'used' }
    if (seen.has(identity(row))) throw new Error(label + 'Duplicate item. Review the quantities and keep one line per item.')
    seen.add(identity(row))
    return row
  })
}
