import { label } from './presentation'

const reviewReasons: Record<string, string> = {
  finished_source_shipped: 'This finished unit shipped on another order. Review the remaining buyer shortfall.',
  finished_pack_required: 'The finished unit remains reserved in its tote. Packing is pending.',
  finished_handoff_required: 'The finished unit remains packed and reserved until carrier handoff is recorded.',
  finished_restore_required: 'If the unit is packed, unpack it to its tote. Inspect it before confirming its return bin.',
  finished_terms_changed: 'The order terms differ from the recorded finished offer.',
  finished_price_unverified: 'The order price could not be verified against the finished offer.',
  finished_acquisition_unverified: 'The evidence for when this buyer acquired the finished unit needs review.',
  finished_inspection_required: 'The finished item needs a physical inspection.',
  finished_order_recheck_required: 'The build is back in its bin. Recheck the order before releasing the reservation.',
  finished_binding_changed: 'The finished item’s recorded listing link changed.',
  complete_sweep_required: 'The lot needs evidence from the latest complete inventory sweep.',
  lot_not_observed: 'This lot was absent from the current complete sweep.',
  unknown_offer: 'The selected local offer could not be found.',
  offer_already_bound: 'This local offer already has a current binding.',
  lot_already_bound: 'This inventory lot already has a current binding.',
  lot_has_other_owner: 'This inventory lot belongs to a different local offer history.',
  incompatible_offer: 'The local offer does not match the lot identity or recorded terms.',
  unverified_backing: 'The local offer’s current receipt backing could not be verified.',
  order_time_unknown: 'The original order does not have a known sale date.',
  order_time_unverified: 'The original order date could not be verified against the binding evidence.',
  no_historical_binding: 'No verified binding covers the original order date.',
  amendment_time_unverified: 'The dated binding does not cover the change to this order line.',
  catalog_unverified: 'The current catalog record no longer verifies this offer.',
  price_unverified: 'The currency scale of the recorded local price needs verification.',
  ambiguous_binding: 'More than one binding could cover the original order date.',
  order_lot_mismatch: 'The accepted order line does not match the binding evidence.',
  insufficient_backing: 'The offer does not have enough verified receipt backing for this line.'
}

export function ownershipReason(reason: string) {
  return reviewReasons[reason] ?? label(reason.replaceAll('_', ' '))
}
