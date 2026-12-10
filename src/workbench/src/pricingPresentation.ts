import { label, requestReasons } from './presentation'
import type { PricingLot, PricingMoney } from './pricingApi'

export function priceText(price: PricingMoney | null | undefined) {
  return price ? price.currency + ' ' + (price.minor / 10 ** price.scale).toFixed(price.scale) : 'Unavailable'
}

export function pricingLotName(row: PricingLot) {
  return 'Lot ' + row.lot.inventoryId + ' · ' + row.lot.itemNumber
}

const messages: Record<string, string> = {
  ...requestReasons,
  price_locked: 'Price locked by the operator.',
  rule_required: 'A rule is required for this currency.',
  guide_unavailable: 'No matching price guide observation is available.',
  guide_identity_unverified: 'The lot needs verified catalog identity for a guide-based recommendation.',
  guide_does_not_match_set_contents: 'The guide cannot verify set completeness, box, or instructions. Set a manual override to propose a price.',
  guide_expired: 'The last matching guide is older than the rule permits.',
  recommendation_out_of_range: 'The calculation rounds outside the allowed price range.',
  binding_changed: 'The lot binding has changed.',
  publication_currency_unsupported: 'This simulator publisher supports USD only. The recommendation stays in the offer currency.',
  publication_offer_unverified: 'The offer needs current, verified stock backing for publication.',
  listing_price_unverified: 'The listing price needs verified simulator evidence.',
  publication_already_open: 'Review the open publication request for this offer.',
  price_already_matches: 'The proposal matches the listing price on record.',
  pricing_snapshot_changed: 'The lot or its pricing evidence changed after preview. Create a new preview.',
  local_evidence_changed: 'The lot or its backing changed before publication. Create a new preview.',
  pricing_override_changed: 'The lot controls changed before publication. Create a new preview.',
  pricing_rule_changed: 'The currency rule changed before publication. Create a new preview.',
  pricing_guide_changed: 'The guide evidence changed before publication. Create a new preview.',
  refresh_interrupted: 'The refresh was interrupted. Request a new read to try again.',
  guide_has_no_samples: 'The source returned no matching samples.',
  guide_http_error: 'The simulator did not return a successful guide response.',
  guide_scope_mismatch: 'The source response had a different catalog identity, condition, or currency.',
  simulator_not_configured: 'Commission a loopback simulator to refresh this guide.'
}
export function pricingReason(reason: string) {
  return messages[reason] ?? label(reason.replaceAll('_', ' '))
}
export const pricingGuideName = (guide: string) => guide === 'sold' ? 'Last six months of sales' : 'Current listings'
export const pricingLotLink = (id: string) => '#pricing/lots/' + id
export const pricingBatchLink = (id: string) => '#pricing/batches/' + id
export const pricingPublicationLink = (id: string) => '#observations/publication/requests/' + id
