import type { Catalog, CatalogInput } from './api'

export function catalogFields(row: Catalog): CatalogInput {
  const { itemType, itemNumber, name, variant, colorState, colorId, condition, completeness, source, license, mapping } = row
  return { itemType, itemNumber, name, variant, colorState, colorId, condition, completeness, source, license, mapping }
}

// The catalog uniqueness constraint excludes display name, source rights and mapping.
export function sameIdentity(a: CatalogInput, b: CatalogInput) {
  return a.source === b.source && a.itemType === b.itemType && a.itemNumber === b.itemNumber && a.variant === b.variant &&
    a.colorState === b.colorState && a.colorId === b.colorId && a.condition === b.condition && a.completeness === b.completeness
}

export function needsMapping(item: Catalog) {
  return !item.integrationEligible && item.mapping !== 'confirmed' &&
    (item.license === 'operator-owned' || item.license === 'permitted') &&
    item.colorState !== 'unknown' && item.condition !== 'unknown' && item.completeness !== 'unknown'
}
