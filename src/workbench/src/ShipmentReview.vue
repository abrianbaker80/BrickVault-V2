<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { time } from './presentation'
import type { components } from './schema'
type Schema = components['schemas']
const props = defineProps<{ orderId:string; revision:number; enabled:boolean; openingStock:boolean; openingParcels:Schema['OpeningParcel'][]; dispatch:Schema['FulfillmentDispatchPage']; refunds:Schema['FulfillmentRefundPage'] }>()
const emit = defineEmits<{ save:[path:string, kind:string, body:object] }>()
const reasons = ref<Record<string,string>>({})
const status = ref('review'), evidence = ref(''), reference = ref(''), amount = ref(''), currency = ref('USD')
const human = (text:string) => text.replaceAll('_',' ')
const stages = ['tracking', 'status', 'drive-thru']
const stageNames: Record<string,string> = { tracking:'Tracking', status:'Shipping status', 'drive-thru':'Drive Thru' }
const labels = computed(() => new Map(props.openingParcels.map(p => [p.id, p.label])))
const orderedSteps = computed(() => [...props.dispatch.steps].sort((a,b) => stages.indexOf(a.kind) - stages.indexOf(b.kind)))
const refundNames: Record<string,string> = { review:'Needs refund review', 'no-refund':'No refund due', observed:'External refund observed' }
watch([() => props.revision, () => props.refunds.reviews[0]?.sequence], () => {
  evidence.value=''; reference.value=''; amount.value=''; status.value='review'
})
watch(() => props.dispatch.steps, (current,previous) => {
  for (const prior of previous) {
    const next=current.find(row=>row.id===prior.id)
    if (!next || next.version!==prior.version || next.reviewBasis!==prior.reviewBasis || next.reason!==prior.reason)
      delete reasons.value[prior.id]
  }
})
function step(id:string, expectedVersion:number, action:string) {
  if (!props.enabled) return
  emit('save','dispatch-reviews','dispatch',{orderId:props.orderId,stepId:id,expectedVersion,expectedBasis:props.dispatch.steps.find(s=>s.id===id)?.reviewBasis,action,reason:reasons.value[id]?.trim()})
}
function record() {
  const observed = status.value === 'observed'
  emit('save','refund-reviews','refund',{orderId:props.orderId,expectedRevision:props.revision,
    expectedSequence:props.refunds.reviews[0]?.sequence ?? 0,status:status.value,evidence:evidence.value.trim(),
    externalReference:observed?reference.value.trim():null,amount:observed?Number(amount.value):null,currency:observed?currency.value:null})
}
</script>
<template>
  <section class="panel" aria-label="Marketplace dispatch"><h2>Marketplace dispatch</h2>
    <template v-if="openingStock">
      <p>Simulator only. No live marketplace updates or buyer messages.</p>
      <p v-if="!dispatch.steps.length">No simulator steps recorded. Earlier local handoffs stay in Workbench.</p>
      <p v-else>Check each parcel’s tracking here. After all pieces ship, verify one shipping status and one Drive Thru for the order.</p>
    </template>
    <p v-else-if="!dispatch.steps.length">After carrier handoff, Workbench sends tracking to BrickLink. Once all parcels have shipped, it confirms the order status and sends the buyer one Drive Thru email.</p>
    <ol class="stages"><li v-for="s in orderedSteps" :key="s.id"><strong>{{ stageNames[s.kind] }} · {{ human(s.state) }}</strong>
      <p v-if="s.kind === 'tracking'">
        <strong v-if="openingStock">Parcel {{ labels.get(s.parcelId) ?? s.parcelId }} · </strong>Parcel tracking {{ s.trackingNumber }}
      </p>
      <p v-if="s.expectedTracking && (s.kind !== 'tracking' || s.expectedTracking !== s.trackingNumber)">Order tracking to verify · {{ s.expectedTracking }}</p>
      <p>{{ human(s.reason) }}</p>
      <p v-if="s.observedStatus">Last store status · {{ s.observedStatus }}<span v-if="s.observedTracking"> · {{ s.observedTracking }}</span></p>
      <p v-if="s.kind === 'drive-thru' && s.observedDriveThru === true">{{ openingStock ? 'The simulator' : 'BrickLink' }} marked Drive Thru as sent.</p>
      <p v-else-if="s.notice === 'provider_accepted'">{{ openingStock ? 'The simulator' : 'BrickLink' }} accepted the request. Waiting for its sent confirmation.</p>
      <p v-else-if="s.notice === 'outcome_unknown'">The send result is unknown. Check the store’s sent record before taking further action.</p>
      <div v-if="s.state === 'review' || s.state === 'rejected'">
        <label>Reason for this {{ s.kind }} decision<template v-if="openingStock && s.kind === 'tracking'"> for {{ labels.get(s.parcelId) ?? s.parcelId }}</template><input v-model="reasons[s.id]" maxlength="500"></label>
        <fieldset :disabled="!enabled || !reasons[s.id]?.trim()">
          <button @click="step(s.id,s.version,'inspect')">Read current store evidence</button>
          <button v-if="s.canApproveCurrent" @click="step(s.id,s.version,'approve-current')">Approve the handed-off parcels against the revised order</button>
          <button v-if="s.canRetry" @click="step(s.id,s.version,'retry')">Authorize this step again</button>
        </fieldset>
      </div></li></ol>
    <details v-if="dispatch.events.length"><summary>Dispatch history</summary><ol><li v-for="e in dispatch.events" :key="e.stepId + e.version">{{ time(e.recordedAt) }} · {{ human(e.reason) }}<span v-if="e.operatorReason"> · {{ e.operatorReason }}</span>
      <p v-if="e.evidenceOrderRevision != null && !e.approvalCommandId">Order revision {{ e.evidenceOrderRevision }}<span v-if="e.evidenceBasis"> · Manifest {{ e.evidenceBasis }}</span></p>
      <p v-if="e.approvalCommandId">{{ e.approvedBy }} approved order revision {{ e.approvedOrderRevision }} · Manifest {{ e.approvedBasis }} · Receipt {{ e.approvalCommandId }}</p>
    </li></ol></details>
  </section>
  <section class="panel" aria-label="Refund evidence"><h2>Refund evidence</h2>
    <p v-if="!refunds.reviews.length">No refund decision recorded.</p>
    <ol><li v-for="r in refunds.reviews" :key="r.sequence"><strong>{{ refundNames[r.status] }}</strong> · {{ r.evidence }}
      <span v-if="r.externalReference"> · {{ r.currency }} {{ r.amount }} · {{ r.externalReference }}</span></li></ol>
    <details><summary>Record a refund decision</summary><form @submit.prevent="record"><fieldset :disabled="!enabled">
      <label>Decision<select v-model="status"><option v-for="(name,key) in refundNames" :key="key" :value="key">{{ name }}</option></select></label>
      <template v-if="status === 'observed'"><label>External refund reference<input v-model="reference" required maxlength="160"></label>
        <label>Amount refunded<input v-model="amount" required inputmode="decimal" pattern="[0-9]{1,9}(\.[0-9]{1,4})?"></label>
        <label>Refund currency<input v-model="currency" required maxlength="3" pattern="[A-Z]{3}"></label></template>
      <label>Decision evidence<input v-model="evidence" required maxlength="500"></label><button>Save refund evidence</button>
    </fieldset></form></details>
  </section>
</template>
<style scoped>
.stages{padding-left:1.4rem}.stages>li+li{border-top:1px solid var(--line);padding-top:.65rem}
.panel{padding:1rem}h2{margin-top:0}li{margin:.6rem 0;overflow-wrap:anywhere}li p{margin:.25rem 0}label{display:grid;max-width:32rem;gap:.25rem}
fieldset{border:0;padding:0;display:grid;gap:.5rem;margin:.5rem 0}button{width:fit-content}
</style>
