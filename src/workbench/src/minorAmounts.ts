// API item costs are expressed in currency minor units. Preserve up to three
// more places, including amounts carried as strings beyond JS safe integers.
export function scaledMinor(value: number | string): bigint {
  const text = String(value)
  if (!/^-?\d+(?:\.\d{1,3}0*)?$/.test(text)) throw new RangeError('Invalid minor-unit precision.')
  const [integer, fraction = ''] = text.split('.')
  return BigInt(integer + fraction.slice(0, 3).padEnd(3, '0'))
}

export function sumMinor(amounts: readonly (number | string)[]): bigint {
  return amounts.reduce<bigint>((sum, amount) => sum + scaledMinor(amount), 0n)
}

export function minorText(scaled: bigint): string {
  const digits = (scaled < 0n ? -scaled : scaled).toString().padStart(4, '0')
  const fraction = digits.slice(-3).replace(/0+$/, '')
  return (scaled < 0n ? '-' : '') + digits.slice(0, -3) + (fraction ? '.' + fraction : '')
}

export function minorDifference(total: number, amount: number): string {
  return minorText(scaledMinor(total) - scaledMinor(amount))
}

export const unitCostSyntax = /^(?:\d{1,10}(?:\.\d{1,3})?|\.\d{1,3})$/

function itemCostMinor(text: string, quantity: number, currencyDigits: number): number {
  const [whole, fraction = ''] = text.split('.')
  const scaled = BigInt(whole + fraction.padEnd(currencyDigits + 3, '0')) * BigInt(quantity)
  if (scaled > 100_000_000_000n) throw new Error('Total item cost exceeds the allowed range.')
  // JSON commands take numbers. Convert only once, after multiplying exactly.
  return Number(minorText(scaled))
}

export function receiptTotal(text: string, quantity: number, currencyDigits: number): number | null {
  const entered = text.trim()
  if (!entered) return null
  if (!unitCostSyntax.test(entered))
    throw new Error('Enter a nonnegative cost per piece with up to 3 decimal places or leave it unknown.')
  return itemCostMinor(entered, quantity, currencyDigits)
}

export function parseAllocation(text: string, currencyDigits: number): number {
  const entered = text.trim()
  const max = Math.max(3, currencyDigits)
  if (!/^(?:\d{1,10}(?:\.\d+)?|\.\d+)$/.test(entered) || (entered.split('.')[1]?.length ?? 0) > max)
    throw new Error('Enter a cost with up to ' + max + ' decimal places.')
  return itemCostMinor(entered, 1, currencyDigits)
}
