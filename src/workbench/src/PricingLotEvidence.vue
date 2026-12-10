<script setup lang="ts">
import type { PricingLot } from './pricingApi'
import { time, label } from './presentation'
import { priceText, pricingGuideName, pricingPublicationLink, pricingReason } from './pricingPresentation'

defineProps<{ row: PricingLot; asOf: string; atPreview?: boolean }>()
function age(at: string, asOf: string) {
  const minutes = Math.max(0, Math.floor((Date.parse(asOf) - Date.parse(at)) / 60000))
  if (minutes < 1) return 'less than a minute ago'
  if (minutes < 60) return minutes + (minutes === 1 ? ' minute ago' : ' minutes ago')
  const hours = Math.floor(minutes / 60)
  return hours + (hours === 1 ? ' hour ago' : ' hours ago')
}
</script>

<template>
  <dl class="prices">
    <div><dt>Original offer</dt><dd>{{ priceText(row.originalOffer) }}</dd></div>
    <div>
      <dt>{{ atPreview ? 'Observed at preview' : 'Observed listing price' }}</dt><dd>{{ priceText(row.observed?.price) }}</dd>
      <dd v-if="row.observed"><time :datetime="row.observed.observedAt">{{ time(row.observed.observedAt) }}</time> · {{ label(row.observed.source) }}</dd>
    </div>
    <div>
      <dt>Proposed price</dt><dd>{{ priceText(row.recommendation?.price) }}</dd>
      <dd v-if="row.recommendation?.source === 'manual-override'">Manual override · revision {{ row.control?.revision }}</dd>
      <template v-else-if="row.recommendation && row.rule">
        <dd>{{ row.recommendation.inputValue }} {{ row.rule.currency }} × {{ row.rule.multiplierBasisPoints / 10000 }}</dd>
        <dd>Rounded half away from zero to {{ row.lot.scale }} decimal places</dd>
        <dd v-if="row.recommendation.validUntil">Valid until <time :datetime="row.recommendation.validUntil">{{ time(row.recommendation.validUntil) }}</time></dd>
      </template>
    </div>
    <div>
      <dt>{{ atPreview ? 'Last confirmed before preview' : 'Confirmed listing price' }}</dt><dd>{{ priceText(row.confirmed?.price) }}</dd>
      <dd v-if="row.confirmed">
        <a :href="pricingPublicationLink(row.confirmed.intentId)">Publication revision {{ row.confirmed.revision }}</a>
        · <time :datetime="row.confirmed.confirmedAt">{{ time(row.confirmed.confirmedAt) }}</time>
      </dd>
    </div>
  </dl>
  <dl class="guide">
    <template v-if="row.rule">
      <dt>Pricing rule</dt>
      <dd>{{ row.rule.currency }} revision {{ row.rule.revision }} · {{ pricingGuideName(row.rule.guideType) }} · {{ label(row.rule.statistic) }} · {{ row.rule.multiplierBasisPoints / 100 }}% · {{ row.rule.maxAgeHours }} hours maximum age</dd>
      <dd><time :datetime="row.rule.recordedAt">{{ time(row.rule.recordedAt) }}</time> · {{ row.rule.reason }}</dd>
    </template>
    <template v-if="row.lastKnownGuide?.evidence && row.lastKnownGuide.finishedAt">
      <dt>Last known guide</dt>
      <dd><time :datetime="row.lastKnownGuide.finishedAt">{{ time(row.lastKnownGuide.finishedAt) }}</time> · {{ age(row.lastKnownGuide.finishedAt, asOf) }}</dd>
      <dd>BrickLink simulator · {{ pricingGuideName(row.lastKnownGuide.scope.guideType) }} · {{ row.lastKnownGuide.scope.currency }}</dd>
      <dd>Minimum {{ row.lastKnownGuide.evidence.minimum }} · Maximum {{ row.lastKnownGuide.evidence.maximum }} · Average {{ row.lastKnownGuide.evidence.average }} · Quantity weighted {{ row.lastKnownGuide.evidence.quantityWeighted }}</dd>
      <dd>{{ row.lastKnownGuide.evidence.sampleCount }} samples · {{ row.lastKnownGuide.evidence.quantity }} units</dd>
    </template>
    <template v-if="row.lastGuideAttempt">
      <dt>Latest refresh</dt>
      <dd>{{ label(row.lastGuideAttempt.status) }} · <time :datetime="row.lastGuideAttempt.attemptedAt">{{ time(row.lastGuideAttempt.attemptedAt) }}</time></dd>
      <dd v-if="row.lastGuideAttempt.failure">{{ pricingReason(row.lastGuideAttempt.failure) }}</dd>
    </template>
  </dl>
  <ul v-if="row.reasons.length" class="reasons">
    <li v-for="reason in row.reasons" :key="reason">{{ pricingReason(reason) }}</li>
  </ul>
</template>

<style scoped>
.prices { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; margin: 0 }
.prices > div { padding: 9px 11px; background: var(--soft); border-left: 2px solid var(--line) }
dt { font-weight: 650; margin-bottom: 4px }
dd { margin: 0; overflow-wrap: anywhere }
dd + dd { font-size: 13px; color: var(--muted); margin-top: 3px }
.guide { margin: 0; display: grid; gap: 2px }
.guide dt { margin-top: 9px; margin-bottom: 0 }
.reasons { margin: 0; padding-inline-start: 19px; color: var(--muted) }
@media (max-width: 720px) { .prices { grid-template-columns: repeat(2, minmax(0, 1fr)) } }
</style>
