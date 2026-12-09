<script setup lang="ts">
import { ref, shallowRef, watch } from 'vue'
import { api, type MarketplaceAdmissionStatus } from './api'
import { time } from './presentation'

const props = defineProps<{ workspaceId: string; refreshKey: number }>()
const emit = defineEmits<{ failure: [unknown] }>()
const snapshot = shallowRef<MarketplaceAdmissionStatus>()
const failed = ref(false)
const title = 'Order intake and request budget'
watch(() => [props.workspaceId, props.refreshKey], async (_, __, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  failed.value = false
  snapshot.value = undefined
  try {
    const result = await api.marketplaceAdmission(props.workspaceId)
    if (current) snapshot.value = result
  } catch (error) {
    if (current) {
      failed.value = true
      emit('failure', error)
    }
  }
}, { immediate: true })
</script>

<template>
  <section class="panel admission" :aria-label="title">
    <header class="panel-head"><h2>{{ title }}</h2></header>
    <p v-if="failed" class="warning" role="alert">Could not read the request budget. Refresh to try again.</p>
    <p v-else-if="!snapshot" class="empty" role="status">Reading intake status…</p>
    <div v-else class="body">
      <p><strong>{{ snapshot.awaitingContents }}</strong> awaiting first contents · <strong>{{ snapshot.openReview }}</strong> with open review</p>
      <p v-if="snapshot.oldestAwaitingAt">Oldest awaiting since <time :datetime="snapshot.oldestAwaitingAt">{{ time(snapshot.oldestAwaitingAt) }}</time>.</p>
      <p v-if="snapshot.cooldownUntil" class="warning">Store requests paused until <time :datetime="snapshot.cooldownUntil">{{ time(snapshot.cooldownUntil) }}</time>.</p>
      <p v-if="snapshot.policyConfirmationRequired" class="warning" role="status">Store requests are paused until the operator confirms the current daily limit and order reserve after this restore.</p>
      <p v-if="snapshot.recoveryReadRequired" class="warning">Listing changes are paused until a fresh store read succeeds after the cooldown.</p>
      <details>
        <summary>Request allowance</summary>
        <dl>
          <div><dt>Daily usage</dt><dd>{{ snapshot.dailyUsed }} of {{ snapshot.dailyLimit }}</dd></div>
          <div><dt>Rolling usage</dt><dd>{{ snapshot.rollingUsed }}</dd></div>
          <div><dt>Reserved for orders</dt><dd>{{ snapshot.orderReserve }}</dd></div>
          <div><dt>Available to order reads</dt><dd>{{ snapshot.orderRemaining }}</dd></div>
          <div><dt>Available to other work</dt><dd>{{ snapshot.otherRemaining }}</dd></div>
          <div v-if="snapshot.nextOrderEligibleAt"><dt>Next eligible order request</dt><dd>{{ time(snapshot.nextOrderEligibleAt) }}</dd></div>
          <div v-if="snapshot.nextOtherEligibleAt"><dt>Next eligible listing request</dt><dd>{{ time(snapshot.nextOtherEligibleAt) }}</dd></div>
        </dl>
        <p>As of <time :datetime="snapshot.asOf">{{ time(snapshot.asOf) }}</time></p>
      </details>
    </div>
  </section>
</template>

<style scoped>
.body { padding: 12px 17px; display: grid; gap: 8px }
.body p, dl, dd { margin: 0 }
summary { cursor: pointer }
dl { display: grid; grid-template-columns: repeat(auto-fit,minmax(145px,1fr)); gap: 12px; padding: 12px 0 }
dt { color: var(--muted); font-size: .85rem }
dd { font-variant-numeric: tabular-nums }
</style>
