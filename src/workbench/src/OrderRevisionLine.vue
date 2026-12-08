<script setup lang="ts">
import type { OrderRevisionLine } from './api'

defineProps<{ line: OrderRevisionLine; change?: 'Added' | 'Amended' | 'Removed'; standalone?: boolean }>()
</script>

<template>
  <div class="order-line">
    <div class="line-heading">
      <component :is="standalone || change === 'Removed' ? 'h3' : 'h4'">{{ line.itemType }} {{ line.itemNumber }}</component>
      <span v-if="change" class="tag" :class="{ held: change === 'Removed' }">{{ change }}</span>
    </div>
    <dl>
      <div><dt>Inventory reference</dt><dd>{{ line.inventoryId }}</dd></div>
      <div><dt>Batch and line</dt><dd>{{ line.batch }} / {{ line.line }}</dd></div>
      <div><dt>Quantity</dt><dd>{{ line.quantity }}</dd></div>
      <div><dt>Color ID</dt><dd>{{ line.colorId }}</dd></div>
      <div><dt>Condition</dt><dd>{{ line.condition === 'N' ? 'New' : 'Used' }}</dd></div>
      <div><dt>Unit price</dt><dd>{{ line.unitPrice ?? 'Unknown' }}</dd></div>
      <div><dt>Price currency</dt><dd>{{ line.currencyCode ?? 'Unknown' }}</dd></div>
      <div v-if="line.completeness !== null"><dt>Completeness</dt><dd>{{ line.completeness }}</dd></div>
      <div v-if="line.description !== null" class="line-description"><dt>Description</dt><dd>{{ line.description }}</dd></div>
    </dl>
  </div>
</template>

<style scoped>
.order-line { border-top: 1px solid var(--line); padding: 12px 16px 14px }
.line-heading { display: flex; gap: 8px; align-items: baseline; flex-wrap: wrap }
h3, h4 { margin: 0; font-size: 15px; font-weight: 650 }
dl { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(115px, 100%), 1fr)); gap: 8px 14px; margin-top: 9px; font-size: 13px }
dt { color: var(--muted); font-size: 12px }
dd { font-variant-numeric: tabular-nums }
.line-description { grid-column: 1 / -1; white-space: pre-wrap }
</style>
