<script setup lang="ts">
import type { LotOwnershipBacking } from './api'

defineProps<{ rows: LotOwnershipBacking[] }>()
</script>

<template>
  <ul class="backing">
    <li v-for="row in rows" :key="row.positionId">
      <strong>{{ row.quantity }} backed {{ row.quantity === 1 ? 'unit' : 'units' }} · {{ row.locationCode }}</strong>
      <dl>
        <div><dt>Receipt position ID</dt><dd><a :href="'#inventory/' + row.positionId">{{ row.positionId }}</a></dd></div>
        <div><dt>Receipt lot ID</dt><dd><a :href="'#inventory/lot/' + row.deliveryId">{{ row.deliveryId }}</a></dd></div>
        <div><dt>Purchase ID</dt><dd>{{ row.purchaseId }}</dd></div>
      </dl>
    </li>
  </ul>
</template>

<style scoped>
.backing { display: grid; gap: 8px; margin: 0; padding: 0; list-style: none }
.backing li { padding: 10px 12px; background: var(--soft); border-radius: 6px; overflow-wrap: anywhere }
.backing dl { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(165px, 100%), 1fr)); gap: 6px 12px; margin-top: 5px; font-size: 13px }
.backing dt { color: var(--muted); font-size: 12px }
.backing a { color: #225737; display: inline-block; min-height: 24px }
</style>
