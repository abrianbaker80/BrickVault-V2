import type { components } from './schema'

type Opening = components['schemas']['FinancialOpeningPosition']

export function checkedOut(row: Opening) {
  return (row.projectBins ?? []).reduce((total, bin) => total + bin.quantity, 0)
}

export const buildInBin = (row: Opening) => row.buildQuantity - checkedOut(row)
export const reservedInBin = (row: Opening) => row.binQuantity - buildInBin(row) - row.unclaimedQuantity
export const inTransit = (row: Opening) => row.openQuantity - row.binQuantity - checkedOut(row)
