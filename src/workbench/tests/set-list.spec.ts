import { expect, test, type Page } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { stripTypeScriptTypes } from 'node:module'
import type { Catalog } from '../src/api'
import { setListBytes, setMatches, type SetItem } from '../src/setList'

// Run the source module with the browser's XML parser, independently of the signed-in workspace.
const source = readFileSync(new URL('../src/setList.ts', import.meta.url), 'utf8')
const parserModule = 'data:text/javascript;base64,' + Buffer.from(stripTypeScriptTypes(source)).toString('base64')

async function parse(page: Page, lists: string[]) {
  return page.evaluate(async ({ url, lists }) => {
    const { parseSetList } = await import(url) as typeof import('../src/setList')
    return lists.map(xml => {
      try { return { items: parseSetList(xml) } }
      catch (error) { return { error: error instanceof Error ? error.message : String(error) } }
    })
  }, { url: parserModule, lists })
}

const inventory = (rows: string) => '<INVENTORY>' + rows + '</INVENTORY>'
const part = '<ITEM><ITEMTYPE>P</ITEMTYPE><ITEMID>test-1</ITEMID><COLOR>5</COLOR><MINQTY>3</MINQTY><CONDITION>N</CONDITION></ITEM>'
const figure = '<ITEM><ITEMID>mf-1</ITEMID><QTY>2</QTY><CONDITION>U</CONDITION><ITEMTYPE>M</ITEMTYPE></ITEM>'

test('reads exact parts and figures with either quantity field and both figure color conventions', async ({ page }) => {
  const withZero = figure.replace('mf-1', 'mf-2').replace('<QTY>', '<COLOR>0</COLOR><QTY>')
  const xml = '\uFEFF<?xml version="1.0" encoding="UTF-8"?>\n' +
    inventory(part.replace('test-1', 'Test&amp;1') + '\n' + figure + withZero)
  const [result] = await parse(page, [xml])
  expect(result.items).toEqual([
    { kind: 'part', number: 'Test&1', color: 5, quantity: 3, condition: 'new' },
    { kind: 'minifigure', number: 'mf-1', color: null, quantity: 2, condition: 'used' },
    { kind: 'minifigure', number: 'mf-2', color: null, quantity: 2, condition: 'used' }
  ])
})

test('requires one unambiguous identity and rejects unsupported fields and invalid XML', async ({ page }) => {
  const invalid = [
    inventory(''), inventory(part + part), inventory(figure + figure.replace('<QTY>', '<COLOR>0</COLOR><QTY>')),
    inventory(part.replace('<COLOR>5</COLOR>', '')), inventory(part.replace('>5<', '>0<')),
    inventory(figure.replace('<QTY>', '<COLOR>7</COLOR><QTY>')), inventory(part.replace('>P<', '>S<')),
    inventory(part.replace('<MINQTY>', '<QTY>1</QTY><MINQTY>')),
    inventory(part.replace('<MINQTY>3</MINQTY>', '')), inventory(part.replace('>3<', '>0<')),
    inventory(part.replace('>3<', '>1.5<')), inventory(part.replace('>N<', '>X<')),
    inventory(part.replace('test-1', ' test-1')), inventory(part.replace('<COLOR>', '<COLOR>5</COLOR><COLOR>')),
    inventory(part.replace('</ITEM>', '<PRICE>3</PRICE></ITEM>')), inventory(part.replace('<ITEM>', '<ITEM edition="1">')),
    inventory(part.replace('test-1', '<NUMBER>test-1</NUMBER>')), inventory(part + 'extra text'),
    inventory(part).replace('</INVENTORY>', ''), '<LIST>' + part + '</LIST>',
    '<?xml version="1.0" encoding="ISO-8859-1"?>' + inventory(part), '<!DOCTYPE INVENTORY>' + inventory(part)
  ]
  const results = await parse(page, invalid)
  results.forEach((result, index) => expect(result.error, invalid[index]).toBeTruthy())
})

test('enforces distinct-row, combined quantity and UTF-8 byte limits at their boundaries', async ({ page }) => {
  const rows = Array.from({ length: 2_000 }, (_, i) => part.replace('test-1', 'item-' + i)).join('')
  const fullQuantity = inventory(part.replace('>3<', '>999998<') + figure)
  const unicode = inventory(part.replace('test-1', 'Pièce'))
  const fullBytes = unicode + ' '.repeat(setListBytes - Buffer.byteLength(unicode))
  const [count, overflow, total, excess, exact, oversized] = await parse(page, [
    inventory(rows), inventory(rows + part), fullQuantity, fullQuantity.replace('999998', '999999'), fullBytes, fullBytes + ' '
  ])
  expect(count.items).toHaveLength(2_000)
  expect(overflow.error).toContain('2,000')
  expect(total.items?.map(row => row.quantity)).toEqual([999998, 2])
  expect(excess.error).toContain('1,000,000')
  expect(exact.items?.[0].number).toBe('Pièce')
  expect(oversized.error).toContain('512 KiB')
})

test('matches exact confirmed catalog identities and keeps eligible variants available for review', () => {
  const catalog: Catalog = {
    id: '11111111-1111-4111-8111-111111111111', revision: 2, itemType: 'part', itemNumber: 'Test-1',
    variant: null, name: 'Training brick', colorState: 'known', colorId: 5, condition: 'new',
    completeness: 'complete', source: 'Training', license: 'operator-owned', mapping: 'confirmed', integrationEligible: true
  }
  const spec: SetItem = { kind: 'part', number: 'Test-1', color: 5, condition: 'new', quantity: 1 }
  expect(setMatches(catalog, spec)).toBe(true)
  expect(setMatches({ ...catalog, source: 'Other', variant: 'Revised mold', completeness: 'not-applicable' }, spec)).toBe(true)
  const mismatches: Partial<Catalog>[] = [
    { itemNumber: 'test-1' }, { itemType: 'set' }, { colorId: 7 }, { colorState: 'unknown' }, { condition: 'used' },
    { completeness: 'incomplete' }, { mapping: 'ambiguous' }, { integrationEligible: false }
  ]
  for (const changes of mismatches) expect(setMatches({ ...catalog, ...changes }, spec)).toBe(false)
  const figureSpec: SetItem = { ...spec, kind: 'minifigure', color: null }
  const figureCatalog: Catalog = { ...catalog, itemType: 'minifigure', colorId: null, colorState: 'not-applicable' }
  expect(setMatches(figureCatalog, figureSpec)).toBe(true)
  expect(setMatches({ ...figureCatalog, colorId: 0, colorState: 'known' }, figureSpec)).toBe(true)
  expect(setMatches({ ...figureCatalog, colorState: 'unknown' }, figureSpec)).toBe(false)
  expect(setMatches({ ...figureCatalog, colorId: 7, colorState: 'known' }, figureSpec)).toBe(false)
})
