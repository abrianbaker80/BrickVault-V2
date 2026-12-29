import type { Catalog } from './api'

export type PieceCheck = {
  catalogId: string; catalogRevision: number; required: number
  present: number; missing: number; damaged: number; wrong: number
  alternateId: string | null; alternateRevision: number | null
}

export const observations = { present: 'Present', missing: 'Missing', damaged: 'Damaged', wrong: 'Wrong' }
export type Observation = keyof typeof observations
export const emptyCounts = { present: 0, missing: 0, damaged: 0, wrong: 0 }

export function unchecked(row: PieceCheck) {
  return row.required - row.present - row.missing - row.damaged - row.wrong
}

export function isInspectionPart(item: Catalog, figure: Catalog) {
  return item.itemType === 'part' && item.completeness !== 'incomplete' && item.integrationEligible && item.colorState === 'known' &&
    item.colorId !== null && (figure.condition !== 'new' || item.condition === 'new')
}

export function checkPiece(row: PieceCheck, kind: Observation): PieceCheck {
  // A single piece can be reclassified in one click. On a multi-piece row,
  // only classify an unchecked unit so an issue can never be overwritten.
  if (row.required === 1) return { ...row, ...emptyCounts, [kind]: row[kind] ? 0 : 1 }
  return unchecked(row) > 0 ? { ...row, [kind]: row[kind] + 1 } : row
}

export function summarizePieces(rows: PieceCheck[]) {
  return rows.reduce((total, row) => ({
    required: total.required + row.required,
    present: total.present + row.present,
    problems: total.problems + row.damaged + row.wrong + row.missing,
    unchecked: total.unchecked + unchecked(row)
  }), { required: 0, present: 0, problems: 0, unchecked: 0 })
}
