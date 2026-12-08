<script setup lang="ts">
import type { LotOwnershipBinding } from './api'
import { time } from './presentation'
import { contentLabel } from './setContents'

defineProps<{ binding: LotOwnershipBinding }>()
</script>

<template>
  <dl class="binding-details">
    <div><dt>Local offer ID</dt><dd>{{ binding.offerId }}</dd></div>
    <div><dt>Binding ID</dt><dd>{{ binding.id }}</dd></div>
    <div><dt>Original inventory lot</dt><dd>{{ binding.inventoryId }}</dd></div>
    <div><dt>Source sweep ID</dt><dd><a :href="'#observations/' + binding.sweepId">{{ binding.sweepId }}</a></dd></div>
    <div><dt>Lot observed</dt><dd><time :datetime="binding.observedAt">{{ time(binding.observedAt) }}</time></dd></div>
    <div><dt>Effective from</dt><dd><time :datetime="binding.effectiveAt">{{ time(binding.effectiveAt) }}</time></dd></div>
    <div v-if="binding.retiredAt"><dt>Retired at</dt><dd><time :datetime="binding.retiredAt">{{ time(binding.retiredAt) }}</time></dd></div>
    <div><dt>Confirmation command ID</dt><dd>{{ binding.commandId }}</dd></div>
    <div v-if="binding.retirementCommandId"><dt>Retirement command ID</dt><dd>{{ binding.retirementCommandId }}</dd></div>
    <div v-if="binding.setContents"><dt>Confirmed buyer-visible set terms</dt><dd>{{ contentLabel(binding.setContents) }}</dd></div>
    <div class="wide"><dt>Observed buyer-visible description</dt><dd>{{ binding.lot.description || 'No description recorded.' }}</dd></div>
    <div class="wide"><dt>Confirmation evidence</dt><dd>{{ binding.reason }}</dd></div>
    <div v-if="binding.retirementReason" class="wide"><dt>Retirement reason</dt><dd>{{ binding.retirementReason }}</dd></div>
  </dl>
</template>

<style scoped>
.binding-details { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(185px, 100%), 1fr)); gap: 8px 14px; overflow-wrap: anywhere; font-size: 13px }
.binding-details dt { color: var(--muted); font-size: 12px }
.binding-details a { color: #225737; display: inline-block; min-height: 24px }
.wide { grid-column: 1 / -1; white-space: pre-wrap }
</style>
