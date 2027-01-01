<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { partDescription } from './buildProjects'
import type { Custody, CustodyCommand } from './fulfillmentCustody'
import { sameFinishedSources, type FinishedSource } from './fulfillmentOrders'
import { contentKey, contentLabel, recordedContents, type Presence } from './setContents'

const props = defineProps<{ source: FinishedSource; page: Custody; disabled: boolean }>()
const emit = defineEmits<{ confirm: [CustodyCommand]; cancel: [] }>()
const original = props.source, item = original.catalog!, restore = !!original.pickId
const revision = props.page.orderRevision, version = props.page.version, order = props.page.orderId
const stale = computed(() => props.page.orderId !== order || props.page.orderRevision !== revision ||
  props.page.version !== version || !sameFinishedSources([original], (props.page.finished ?? []).filter(s => s.inventoryId === original.inventoryId)))
const title = restore ? 'Inspect and return finished item' : 'Pick finished item'
const heading = ref<HTMLElement>()
onMounted(() => heading.value?.focus())
const position = ref(''), bin = ref(''), tote = ref(''), number = ref(''), variant = ref(''), color = ref('')
const condition = ref(''), identity = ref(false), sellable = ref(false), reason = ref(''), evidence = ref('')
const box = ref<Presence>(''), instructions = ref<Presence>('')
const observed = computed(() => recordedContents(box.value, instructions.value))
const valid = computed(() => !props.disabled && !stale.value && original.reserved && identity.value &&
  position.value.trim().toLowerCase() === original.positionId.toLowerCase() && bin.value === original.binCode &&
  !!tote.value.trim() && tote.value.trim() === tote.value && !/\p{Cc}/u.test(tote.value) &&
  number.value === item.itemNumber && (!item.variant || variant.value === item.variant) &&
  (item.colorId == null || color.value === String(item.colorId)) &&
  condition.value === (item.condition === 'new' ? 'N' : item.condition === 'used' ? 'U' : undefined) &&
  (!original.setContents || contentKey(original.setContents) === contentKey(observed.value)) &&
  (!restore || (tote.value === original.toteCode && sellable.value && !!reason.value.trim() && !!evidence.value.trim())))

function confirm() {
  if (!valid.value) return
  emit('confirm', { action: restore ? 'finished-restore' : 'finished-pick', expectedOrderRevision: revision,
    expectedVersion: version, inventoryId: original.inventoryId, positionId: original.positionId,
    binCode: bin.value, toteCode: tote.value, quantity: 1, itemNumber: number.value, condition: condition.value,
    finishedEventId: original.eventId, finishedBindingId: original.bindingId,
    ...(item.colorId != null ? { colorId: item.colorId } : {}),
    ...(original.setContents ? { finishedSetContents: observed.value } : {}),
    ...(restore ? { pickId: original.pickId, inspection: 'sellable', reason: reason.value.trim(), evidence: evidence.value.trim() } : {})
  })
}
</script>

<template>
  <section class="panel" :aria-label="title">
    <header class="panel-head"><h2 ref="heading" tabindex="-1">{{ title }}</h2></header>
    <form class="body" @submit.prevent="confirm">
      <p><strong>{{ item.name }} · {{ item.itemNumber }}</strong> · {{ partDescription(item) }}</p>
      <p>Order {{ order }} · Lot {{ original.inventoryId }} · Position {{ original.positionId }}</p>
      <p>Source bin {{ original.binCode }}<template v-if="restore"> · Tote {{ original.toteCode }}</template>
        <template v-if="original.setContents"> · {{ contentLabel(original.setContents) }}</template></p>
      <p v-if="stale" role="alert">The order, reservation or custody changed. Close this form and review the current unit.</p>
      <fieldset :disabled="disabled || stale">
        <label>Confirm finished position ID<input v-model="position" required maxlength="36" autocomplete="off"></label>
        <label>Confirm source bin label<input v-model="bin" required maxlength="48" autocomplete="off"></label>
        <label>Tote code<input v-model="tote" required maxlength="64" autocomplete="off"></label>
        <label>Confirm item number<input v-model="number" required maxlength="64" autocomplete="off"></label>
        <label v-if="item.variant">Confirm variant<input v-model="variant" required maxlength="64" autocomplete="off"></label>
        <label v-if="item.colorId != null">Confirm color ID<input v-model="color" required inputmode="numeric" autocomplete="off"></label>
        <label>Confirm condition<select v-model="condition" required><option value="">Select condition</option><option value="N">New</option><option value="U">Used</option></select></label>
        <template v-if="original.setContents">
          <label>Original box observed<select v-model="box" required><option value="">Select</option><option value="yes">Present</option><option value="no">Absent</option></select></label>
          <label>Printed instructions observed<select v-model="instructions" required><option value="">Select</option><option value="yes">Present</option><option value="no">Absent</option></select></label>
        </template>
        <label class="check"><input v-model="identity" type="checkbox">I checked one physical unit against this identity, including completeness, color and {{ item.variant ? 'variant ' + item.variant : 'the absence of a variant' }}.</label>
        <template v-if="restore">
          <label class="check"><input v-model="sellable" type="checkbox">I inspected the unit and confirmed its condition and contents are sellable.</label>
          <label>Return reason<input v-model="reason" required maxlength="500"></label>
          <label>Inspection evidence<textarea v-model="evidence" required maxlength="500" rows="2"></textarea></label>
        </template>
      </fieldset>
      <div class="buttons"><button type="button" @click="emit('cancel')">Cancel</button>
        <button type="submit" :disabled="!valid">{{ restore ? 'Confirm inspected return' : 'Confirm finished pick' }}</button></div>
    </form>
  </section>
</template>

<style scoped>
.body,fieldset,label{display:grid;gap:.45rem}.body{padding:1rem;overflow-wrap:anywhere}.body p{margin:0}
fieldset{border:0;margin:0;padding:.5rem 0;gap:.65rem}label{max-width:34rem}.check,.buttons{display:flex;gap:.55rem;align-items:center}
.check input{width:1.15rem;height:1.15rem;min-height:0;flex:none}
</style>
