<script setup lang="ts">
defineProps<{ scope: 'Usable' | 'Item' }>()
const length = defineModel<string>('length', { required: true })
const width = defineModel<string>('width', { required: true })
const height = defineModel<string>('height', { required: true })
</script>

<template>
  <div class="measurements">
    <label>{{ scope }} length (mm)<input v-model="length" inputmode="decimal" maxlength="9"></label>
    <label>{{ scope }} width (mm)<input v-model="width" inputmode="decimal" maxlength="9"></label>
    <label>{{ scope }} height (mm)<input v-model="height" inputmode="decimal" maxlength="9"></label>
  </div>
  <p class="field-hint">Enter all three measurements in millimeters with up to two decimal places, or leave all three blank.</p>
</template>

<style scoped>
.measurements { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 6.75rem), 1fr)); gap: .5rem }
.measurements input { width: 100%; min-width: 0 }
</style>
