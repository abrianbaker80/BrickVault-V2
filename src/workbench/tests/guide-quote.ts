import type { AddPartGuide } from '../src/addPart'
import type { Catalog } from '../src/api'

export const ruleId = '44444444-4444-4444-8444-444444444444'
const observationId = '55555555-5555-4555-8555-555555555555'
export const hour = 3_600_000
export const iso = (epoch: number) => new Date(epoch).toISOString()
export type Quote = AddPartGuide & {
  rule: NonNullable<AddPartGuide['rule']>
  recommendation: NonNullable<AddPartGuide['recommendation']>
  observation: NonNullable<AddPartGuide['observation']> & { evidence: NonNullable<NonNullable<AddPartGuide['observation']>['evidence']> }
}

export function quote(item: Pick<Catalog, 'itemType' | 'itemNumber' | 'condition' | 'colorId'>, finished = Date.now() - 60_000): Quote {
  return {
    asOf: iso(finished + 1000), reason: null,
    rule: { id: ruleId, currency: 'USD', revision: 2, guideType: 'sold', statistic: 'average',
      multiplierBasisPoints: 10000, maxAgeHours: 1, rounding: 'half-away-from-zero',
      reason: 'Fictional resale rule', recordedAt: iso(finished + 500) },
    observation: { id: observationId, ruleId: '66666666-6666-4666-8666-666666666666',
      bindingId: '77777777-7777-4777-8777-777777777777', status: 'observed', failure: null,
      attemptedAt: iso(finished - 1000), finishedAt: iso(finished),
      scope: { source: 'bricklink-simulator', itemType: item.itemType === 'part' ? 'PART' : 'MINIFIG',
        itemNumber: item.itemNumber, condition: item.condition === 'new' ? 'N' : 'U', colorId: item.colorId ?? 0,
        guideType: 'sold', currency: 'USD', coverage: 'item-condition-color' },
      evidence: { minimum: '.98', maximum: '1.04', average: '1.005', quantityWeighted: '1.002', sampleCount: 3, quantity: 5 } },
    recommendation: { source: 'guide-rule', decisionId: ruleId, guideAttemptId: observationId, inputValue: '1.005',
      price: { currency: 'USD', scale: 2, minor: 101 }, validUntil: iso(finished + hour) }
  }
}
