import { onBeforeUnmount, shallowRef, watch, type ComputedRef } from 'vue'
import { deltaE2000, sRGB } from 'colorjs.io/fn'
import { ContractFailure, InvalidCommand, explain, read, type Catalog } from './api'
import type { components } from './schema'
import * as valid from './validators.cjs'

type Schema = components['schemas']
export type Color = Schema['CatalogVisualColor']
export type ReferenceImage = Schema['CatalogVisualImage']
export type ReferenceCommand = Schema['CatalogVisualColorCommand'] | Schema['CatalogVisualImageCommand']
export type ReferenceContext = { workspaceId: string; csrf: string }
const root = 'catalog/visuals/'
const key = (source: string, id: number) => JSON.stringify([source, id])
const scope = (workspaceId: string) => ({ headers: { 'X-Workspace-Id': workspaceId } })
export const sourceLabel = (item: Catalog) => item.source.replaceAll('\uFEFF', '⟨BOM⟩')

function swatch(rgb: string) {
  const channel = (start: number) => parseInt(rgb.slice(start, start + 2), 16) / 255
  const coords: [number, number, number] = [channel(1), channel(3), channel(5)]
  return { space: sRGB, coords }
}

// Finish words only order the suggestions. They never establish catalog identity.
function finish(name: string) {
  return [/trans/i, /glitter/i, /satin/i, /opal|milky/i, /metal|chrome|pearl|speckle/i]
    .findIndex(pattern => pattern.test(name))
}

export function similarColors(selected: Catalog | undefined, variants: Catalog[], lookup: (item: Catalog) => Color | undefined) {
  const base = selected && lookup(selected)
  if (!selected || !base?.rgb || !base.name) return []
  const origin = swatch(base.rgb)
  const family = finish(base.name)
  return variants.flatMap(item => {
    if (item.source !== selected.source || item.itemNumber !== selected.itemNumber || item.variant !== selected.variant ||
        item.condition !== selected.condition || item.completeness !== selected.completeness || item.colorId === base.colorId) return []
    const color = lookup(item)
    if (!color?.name || !color.rgb) return []
    const distance = deltaE2000(origin, swatch(color.rgb))
    if (distance > 15) return []
    return [{ item, name: color.name, rgb: color.rgb, distance, sameFinish: family === finish(color.name) }]
  }).sort((a, b) => Number(b.sameFinish) - Number(a.sameFinish) || a.distance - b.distance ||
    a.name.localeCompare(b.name) || a.item.colorId! - b.item.colorId!).slice(0, 8)
}

export function usePalette(context: ComputedRef<ReferenceContext>, ready: () => boolean, failure: (reason: unknown) => void) {
  const palette = shallowRef<Map<string, Color>>()
  const error = shallowRef('')
  let generation = 0
  function lookup(item: Catalog) {
    if (!item.integrationEligible || item.itemType !== 'part' || item.colorState !== 'known' || item.colorId === null) return
    return palette.value?.get(key(item.source, item.colorId))
  }
  async function refresh(item?: Catalog) {
    if (!ready()) return
    const request = ++generation
    error.value = ''
    try {
      const data = await read(root + 'colors', valid.CatalogVisualColors, scope(context.value.workspaceId))
      if (request !== generation) return
      const entries = new Map(data.colors.map(color => [key(color.catalogSource, color.colorId), color]))
      if (entries.size !== data.colors.length) throw new ContractFailure()
      palette.value = entries
      if (item) return lookup(item)
    } catch (reason) {
      if (request === generation) {
        palette.value = undefined
        error.value = explain(reason)
        failure(reason)
      }
    }
  }
  watch([context, ready], () => {
    ++generation
    palette.value = undefined
    error.value = ''
    void refresh()
  }, { immediate: true })
  onBeforeUnmount(() => ++generation)
  return { palette, lookup, error, refresh }
}

export async function getReferenceImage(workspaceId: string, item: Catalog) {
  const query = new URLSearchParams({ catalogId: item.id, catalogRevision: String(item.revision) })
  const image = await read(root + 'image?' + query, valid.CatalogVisualImage, scope(workspaceId))
  if (image.catalogId !== item.id || image.catalogRevision !== item.revision ||
      (image.version === 0 ? image.pixels || image.source || image.license || image.commandId :
        !image.source || !image.license || !image.commandId)) throw new ContractFailure()
  return image
}

export async function saveReference(context: ReferenceContext, item: Catalog, body: ReferenceCommand) {
  const options = { method: 'POST', body: JSON.stringify(body),
    headers: { ...scope(context.workspaceId).headers, 'X-CSRF-Token': context.csrf, 'Content-Type': 'application/json' } }
  if ('pixels' in body) {
    if (!valid.CatalogVisualImageCommand(body)) throw new InvalidCommand('Check the image, reference source and usage rights.')
    const result = await read(root + 'image', valid.CatalogVisualImage, options)
    if (result.catalogId !== item.id || result.catalogRevision !== item.revision || !matchesReference(result, body))
      throw new ContractFailure()
  } else {
    if (!valid.CatalogVisualColorCommand(body)) throw new InvalidCommand('Check the color name, swatch, source and usage rights.')
    const result = await read(root + 'colors', valid.CatalogVisualColor, options)
    if (result.catalogSource !== item.source || result.colorId !== item.colorId || !matchesReference(result, body))
      throw new ContractFailure()
  }
}

export function matchesReference(result: Color | ReferenceImage, body: ReferenceCommand) {
  return result.commandId === body.commandId && result.version === body.expectedVersion + 1 &&
    result.source === body.source && result.license === body.license &&
    ('pixels' in result ? 'pixels' in body && result.pixels === body.pixels :
      'name' in body && result.name === body.name && result.rgb === body.rgb)
}
