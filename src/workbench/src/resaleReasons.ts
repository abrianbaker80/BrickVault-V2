import type { components } from './schema'

type Allocation = components['schemas']['ProjectResaleAllocation']
export const resaleReasons: Record<Exclude<Allocation['reason'], 'allocated'>, string> = {
  'review-holds': 'Review the protected pieces before using their costs.',
  'missing-materials': 'Reserve all required pieces to compare the full material cost.',
  'different-currencies': 'The costs and sale must be in the same currency. No currency conversion was made.',
  'unknown-cost': 'Some material costs are unknown.',
  'incomplete-charges': 'Resolve the outstanding invoice charges first.',
  'no-cost': 'The total material cost is zero, so there is no basis for a split.',
  'negative-cost': 'Review discounts that exceed a purchase’s material cost.',
  'unverified-source': 'The material cost could not be traced to each original purchase.'
}
