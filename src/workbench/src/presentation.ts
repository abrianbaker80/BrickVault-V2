export function label(value: string) {
  const text = value.replaceAll('-', ' ')
  return text[0].toUpperCase() + text.slice(1)
}

export const requestReasons = {
  'admission-budget': 'Waiting for the shared request allowance.',
  'admission-policy-review': 'The operator needs to confirm the store limit and order reserve after restore.',
  'admission-cooldown': 'Waiting for the store cooldown to expire.',
  'admission-busy': 'Another store request is in progress.',
  throttled: 'The store limited this request.',
  maintenance: 'The store reported maintenance.'
}

const formatter = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'medium' })
export function time(value: string) {
  return formatter.format(new Date(value))
}
