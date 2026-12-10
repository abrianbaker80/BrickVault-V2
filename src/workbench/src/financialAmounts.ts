// Financial report amounts arrive as exact, base-ten strings. Keep that precision
// when summing unmatched evidence or formatting a large receipt-layer total.
export function addFinancialAmounts(left: string, right: string): string {
  const scale = Math.max(left.split('.')[1]?.length ?? 0, right.split('.')[1]?.length ?? 0)
  function units(value: string) {
    const [integer, fraction = ''] = value.split('.')
    return BigInt(integer + fraction.padEnd(scale, '0'))
  }
  const total = units(left) + units(right)
  const magnitude = (total < 0n ? -total : total).toString().padStart(scale + 1, '0')
  const digits = scale ? magnitude.slice(0, -scale) + '.' + magnitude.slice(-scale) : magnitude
  return total < 0n ? '-' + digits : digits
}

export function displayFinancialAmount(value: string | null, currency: string | null): string {
  if (value === null) return 'Unknown'
  const [integer, fraction = ''] = value.split('.')
  const grouped = integer.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
  const precision = fraction.replace(/0+$/, '')
  return (currency ? currency + ' ' : '') + grouped + (precision ? '.' + precision : '')
}
