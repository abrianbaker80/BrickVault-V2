import type { AddPartGuide } from './addPart'
import type { Catalog } from './api'
import { time } from './presentation'
import { pricingGuideName, pricingReason } from './pricingPresentation'
import { fractionDigits } from './receiving'

export type ComponentGuideResult = {
  value?: { minor: number; rule: string; source: string; until: string }; reason?: string
}

const unverified = 'No verified matching guide.'
const emptyId = '00000000-0000-0000-0000-000000000000'
const validId = (id: string) => typeof id === 'string' && id.length === 36 &&
  /^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/i.test(id) && id !== emptyId
const decimals = 19
const maximumGuideAmount = 1_000_000_000n * 10n ** BigInt(decimals)

function instant(value: string | null) {
  if (typeof value !== 'string' || value.trim() !== value ||
      !/^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(value)) return NaN
  const day = value.slice(0, 10)
  const midnight = new Date(day + 'T00:00:00Z')
  // Date.parse can normalize nonexistent calendar days.
  return Number.isFinite(midnight.getTime()) && midnight.toISOString().slice(0, 10) === day ? Date.parse(value) : NaN
}

function guideAmount(value: string) {
  if (typeof value !== 'string' || value.length > 20 || value.trim() !== value || !/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(value)) return
  const [whole, fraction = ''] = value.split('.')
  // Compare evidence without converting the provider's decimals to floating point.
  const scaled = BigInt((whole || '0') + fraction.padEnd(decimals, '0'))
  if (scaled <= maximumGuideAmount) return scaled
}

export function componentGuide(item: Catalog, guide: AddPartGuide, currency: string): ComponentGuideResult {
  if (item.variant !== null) return { reason: 'The guide cannot verify this variant.' }
  const condition = item.condition === 'new' ? 'N' : item.condition === 'used' ? 'U' : undefined
  const part = item.itemType === 'part' && item.colorState === 'known' && item.colorId !== null &&
    Number.isInteger(item.colorId) && item.colorId >= 0
  const figure = item.itemType === 'minifigure' && (item.completeness === 'complete' || item.completeness === 'not-applicable') &&
    ((item.colorState === 'not-applicable' && item.colorId === null) || (item.colorState === 'known' && item.colorId === 0))
  if (item.itemType === 'set') return { reason: 'The guide cannot verify set completeness, box, or instructions.' }
  if (!item.integrationEligible || !condition || (!part && !figure) || item.itemNumber.trim() !== item.itemNumber ||
      !/^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$/.test(item.itemNumber))
    return { reason: 'Review the catalog revision.' }
  if (!guide || currency.length !== 3 || !/^[A-Z]{3}$/.test(currency)) return { reason: unverified }
  if (guide.reason !== null) return { reason: typeof guide.reason === 'string' && guide.reason ? pricingReason(guide.reason) : unverified }

  const { observation, recommendation, rule } = guide
  const scope = observation?.scope, evidence = observation?.evidence, price = recommendation?.price
  // Add Part may reuse an observation from an older rule when its scope matches.
  if (!rule || !scope || !evidence || !recommendation || !price || !observation || observation.status !== 'observed' || observation.failure !== null ||
      !validId(rule.id) || !validId(observation.id) || !validId(observation.ruleId) || recommendation.source !== 'guide-rule' ||
      recommendation.decisionId !== rule.id || recommendation.guideAttemptId !== observation.id ||
      scope.source !== 'bricklink-simulator' || scope.coverage !== 'item-condition-color' ||
      scope.itemType !== (part ? 'PART' : 'MINIFIG') || scope.itemNumber !== item.itemNumber ||
      scope.condition !== condition || scope.colorId !== (part ? item.colorId : 0) ||
      (rule.guideType !== 'sold' && rule.guideType !== 'stock') || scope.guideType !== rule.guideType ||
      scope.currency !== currency || rule.currency !== currency || price.currency !== currency ||
      price.scale !== fractionDigits(currency) || !Number.isSafeInteger(price.minor) || price.minor < 1 || price.minor > 100_000_000 ||
      rule.rounding !== 'half-away-from-zero' || !Number.isInteger(rule.maxAgeHours) || rule.maxAgeHours < 1 || rule.maxAgeHours > 8760 ||
      !Number.isInteger(rule.multiplierBasisPoints) || rule.multiplierBasisPoints < 1 || rule.multiplierBasisPoints > 100_000)
    return { reason: unverified }

  const input = { minimum: evidence.minimum, maximum: evidence.maximum, average: evidence.average,
    'quantity-weighted': evidence.quantityWeighted }[rule.statistic]
  const min = guideAmount(evidence.minimum), max = guideAmount(evidence.maximum)
  const average = guideAmount(evidence.average), weighted = guideAmount(evidence.quantityWeighted)
  if (!Number.isInteger(evidence.sampleCount) || !Number.isInteger(evidence.quantity) || evidence.sampleCount < 1 ||
      evidence.quantity < evidence.sampleCount || evidence.quantity > 2_147_483_647 || !input || recommendation.inputValue !== input ||
      min === undefined || max === undefined || average === undefined || weighted === undefined ||
      average < min || average > max || weighted < min || weighted > max) return { reason: unverified }

  // Verify the returned price against the positive, half-away-from-zero
  // interval in Pricing.Calculate. Never replace a mismatching server value.
  const numerator = guideAmount(input)! * BigInt(rule.multiplierBasisPoints) * 10n ** BigInt(price.scale)
  const denominator = 10n ** BigInt(decimals) * 10_000n
  if ((numerator + denominator / 2n) / denominator !== BigInt(price.minor)) return { reason: unverified }

  const now = Date.now(), asOf = instant(guide.asOf), ruleAt = instant(rule.recordedAt)
  const attempted = instant(observation.attemptedAt), finished = instant(observation.finishedAt), until = instant(recommendation.validUntil)
  if (!(attempted <= finished && finished <= asOf && ruleAt <= asOf && asOf <= now) ||
      until !== finished + rule.maxAgeHours * 3_600_000 || !recommendation.validUntil || !observation.finishedAt) return { reason: unverified }
  if (until <= now) return { reason: 'Guide expired.' }
  return { value: { minor: price.minor, rule: rule.id, until: recommendation.validUntil,
    source: 'BrickLink simulator · ' + pricingGuideName(scope.guideType) + ' · Recorded ' + time(observation.finishedAt) } }
}
