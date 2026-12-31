import { expect, test } from '@playwright/test'
import type { AddPartGuide } from '../src/addPart'
import type { Catalog } from '../src/api'
import { componentGuide } from '../src/componentGuide'

const part: Catalog = {
  id: '11111111-1111-4111-8111-111111111111', revision: 2, itemType: 'part', itemNumber: '3001',
  variant: null, name: 'Fictional red brick', colorState: 'known', colorId: 5,
  condition: 'new', completeness: 'complete', source: 'Fictional inventory', license: 'operator-owned',
  mapping: 'confirmed', integrationEligible: true
}
const minifigure: Catalog = { ...part, id: '22222222-2222-4222-8222-222222222222', itemType: 'minifigure',
  itemNumber: 'mf-1', name: 'Fictional figure', colorId: null, colorState: 'not-applicable', condition: 'used' }
const ruleId = '44444444-4444-4444-8444-444444444444'
const observationId = '55555555-5555-4555-8555-555555555555'
const hour = 3_600_000
const iso = (epoch: number) => new Date(epoch).toISOString()
type Quote = AddPartGuide & {
  rule: NonNullable<AddPartGuide['rule']>
  recommendation: NonNullable<AddPartGuide['recommendation']>
  observation: NonNullable<AddPartGuide['observation']> & { evidence: NonNullable<NonNullable<AddPartGuide['observation']>['evidence']> }
}

function quote(item: Catalog, finished = Date.now() - 60_000): Quote {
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

for (const item of [part, minifigure]) {
  test('verifies the exact ' + item.itemType + ' guide scope and the current recommendation rule', () => {
    const guide = quote(item)
    expect(guide.observation.ruleId).not.toBe(ruleId)
    expect(componentGuide(item, guide, 'USD')).toEqual({ value: {
      minor: 101, rule: ruleId, until: guide.recommendation.validUntil,
      source: expect.stringMatching(/^BrickLink simulator · Last six months of sales · Recorded /)
    } })
    if (item.itemType === 'minifigure') {
      expect(componentGuide({ ...item, colorState: 'known', colorId: 0 }, guide, 'USD').value?.minor).toBe(101)
      expect(componentGuide({ ...item, colorState: 'known', colorId: 5 }, guide, 'USD').value).toBeUndefined()
      expect(componentGuide({ ...item, completeness: 'incomplete' }, guide, 'USD').value).toBeUndefined()
    }

    const goodScope = guide.observation.scope
    const mismatches = [
      { itemType: item.itemType === 'part' ? 'MINIFIG' : 'PART' }, { itemNumber: 'different-part' },
      { condition: goodScope.condition === 'N' ? 'U' as const : 'N' as const }, { colorId: goodScope.colorId + 1 },
      { guideType: 'stock' as const }, { currency: 'EUR' }, { coverage: 'set-completeness-box-instructions-unspecified' as const }
    ]
    for (const mismatch of mismatches) {
      const wrong = { ...guide, observation: { ...guide.observation, scope: { ...goodScope, ...mismatch } } }
      expect(componentGuide(item, wrong, 'USD'), JSON.stringify(mismatch)).toEqual({ reason: 'No verified matching guide.' })
    }
    expect(componentGuide(item, { ...guide, rule: { ...guide.rule, currency: 'EUR' } }, 'USD').value).toBeUndefined()
    expect(componentGuide(item, guide, 'CAD').value).toBeUndefined()
  })
}

test('withholds values for contradictory evidence, out-of-range prices and mismatched decision receipts', () => {
  const mutations: [string, (guide: Quote) => void][] = [
    ['another rule', guide => { guide.recommendation.decisionId = guide.observation.ruleId }],
    ['another observation', guide => { guide.recommendation.guideAttemptId = guide.rule.id }],
    ['another price currency', guide => { guide.recommendation.price.currency = 'EUR' }],
    ['wrong scale', guide => { guide.recommendation.price.scale = 3 }],
    ['unsafe minor units', guide => { guide.recommendation.price.minor = 100_000_001 }],
    ['fractional minor units', guide => { guide.recommendation.price.minor = 100.5 }],
    ['manual override', guide => { guide.recommendation.source = 'manual-override' }],
    ['unverified source', guide => { Object.assign(guide.observation.scope, { source: 'unverified-import' }) }],
    ['unobserved evidence', guide => { guide.observation.status = 'failed' }],
    ['provider failure', guide => { guide.observation.failure = 'guide_invalid_response' }],
    ['wrong statistic', guide => { guide.rule.statistic = 'quantity-weighted' }],
    ['unrecorded input', guide => { guide.recommendation.inputValue = '1.0050' }],
    ['no samples', guide => { guide.observation.evidence.sampleCount = 0 }],
    ['more samples than items', guide => { guide.observation.evidence.quantity = 2 }],
    ['inverted range', guide => { guide.observation.evidence.maximum = '1.001' }],
    ['invalid price', guide => { guide.observation.evidence.minimum = '0.98USD' }]
  ]
  for (const [description, invalidate] of mutations) {
    const guide = quote(part)
    invalidate(guide)
    expect(componentGuide(part, guide, 'USD'), description).toEqual({ reason: 'No verified matching guide.' })
  }
})

test('withholds expired, future and malformed observations', () => {
  const now = Date.now()
  expect(componentGuide(part, quote(part, now - 2 * hour), 'USD')).toEqual({ reason: 'Guide expired.' })
  expect(componentGuide(part, quote(part, now + hour), 'USD')).toEqual({ reason: 'No verified matching guide.' })
  const guide = quote(part)
  const invalid = [
    { ...guide, asOf: iso(now + hour) },
    { ...guide, observation: { ...guide.observation, attemptedAt: iso(now + hour) } },
    { ...guide, rule: { ...guide.rule, recordedAt: '2026-02-30T12:00:00Z' } },
    { ...guide, recommendation: { ...guide.recommendation, validUntil: iso(now + 10 * hour) } },
    { ...guide, recommendation: { ...guide.recommendation, validUntil: 'invalid' } }
  ]
  for (const wrong of invalid) expect(componentGuide(part, wrong, 'USD')).toEqual({ reason: 'No verified matching guide.' })
})

test('reports record availability and rejects unsupported catalog identities', () => {
  const guide = quote(part)
  expect(componentGuide(part, { ...guide, reason: 'guide_unavailable', observation: null, recommendation: null }, 'USD'))
    .toEqual({ reason: 'No matching price guide observation is available.' })
  expect(componentGuide({ ...part, variant: 'printed' }, guide, 'USD')).toEqual({ reason: 'The guide cannot verify this variant.' })
  expect(componentGuide({ ...part, itemType: 'set' }, guide, 'USD')).toEqual({ reason: 'The guide cannot verify set completeness, box, or instructions.' })
  expect(componentGuide({ ...part, integrationEligible: false }, guide, 'USD').value).toBeUndefined()
  expect(componentGuide({ ...part, condition: 'unknown' }, guide, 'USD').value).toBeUndefined()
})
