<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, useId } from 'vue'
import type { Catalog, CatalogControls } from './api'
import { catalogFields, needsMapping, sameIdentity } from './catalogEntry'
import { sourceLabel } from './catalogVisuals'
import { label } from './presentation'

const props = defineProps<{ item: Catalog; controls: CatalogControls }>()
const emit = defineEmits<{ finished: [] }>()
const trigger = ref<HTMLButtonElement>(), dialog = ref<HTMLDialogElement>()
const titleId = useId()
const reviewed = shallowRef<Catalog>()
const verified = ref(false), busy = ref(false), message = ref('')
const stale = computed(() => !!reviewed.value && (props.item.id !== reviewed.value.id || props.item.revision !== reviewed.value.revision))
const canConfirm = computed(() => !busy.value && !stale.value && verified.value && props.controls.enabled &&
  needsMapping(props.item) && !message.value)

async function open() {
  if (!props.controls.enabled || !needsMapping(props.item)) return
  reviewed.value = props.item
  verified.value = false
  message.value = ''
  await nextTick()
  dialog.value?.showModal()
}
function close() {
  if (busy.value) return
  dialog.value?.close()
  reviewed.value = undefined
  if (trigger.value && !trigger.value.disabled) trigger.value.focus()
  else emit('finished')
}
onBeforeUnmount(() => { reviewed.value = undefined; dialog.value?.close() })

async function confirm() {
  const row = reviewed.value
  if (!row || !canConfirm.value) return
  const { workspaceId, dispatch } = props.controls
  busy.value = true
  try {
    const receipt = await dispatch({ kind: 'catalog', workspaceId, body: {
      ...catalogFields(row), id: row.id, commandId: crypto.randomUUID(), expectedRevision: row.revision, mapping: 'confirmed'
    } })
    await nextTick()
    if (!reviewed.value || props.controls.workspaceId !== workspaceId) return
    if (!receipt) {
      message.value = props.controls.pending ? 'Close and resolve Pending confirmations before continuing.'
        : props.controls.feedback || 'Close and review the current catalog record before retrying.'
      return
    }
    const now = props.item
    if (!props.controls.enabled || receipt.entityId !== row.id || receipt.revision !== row.revision + 1 ||
        now.id !== row.id || now.revision !== receipt.revision || !now.integrationEligible || now.mapping !== 'confirmed' ||
        !sameIdentity(row, now) || now.name !== row.name || now.license !== row.license) {
      message.value = 'Mapping save recorded. Refresh and check the current catalog revision before continuing.'
      return
    }
    busy.value = false
    close()
  } finally { busy.value = false }
}
</script>

<template>
  <button v-if="needsMapping(item)" ref="trigger" type="button" :disabled="!controls.enabled" @click="open">Review catalog mapping</button>
  <Teleport to="body">
    <dialog v-if="reviewed" ref="dialog" :aria-labelledby="titleId" @cancel.prevent="close">
      <header class="panel-head"><h2 :id="titleId">Confirm catalog mapping</h2></header>
      <div class="form-body">
        <strong>{{ reviewed.name }} · Revision {{ reviewed.revision }}</strong>
        <dl class="details">
          <dt>Source</dt><dd>{{ sourceLabel(reviewed) }} · {{ label(reviewed.license) }}</dd>
          <dt>Item</dt><dd>{{ label(reviewed.itemType) }} · {{ reviewed.itemNumber }}</dd>
          <dt>Variant</dt><dd>{{ reviewed.variant || 'None recorded' }}</dd>
          <dt>Color</dt><dd>{{ reviewed.colorId === null ? label(reviewed.colorState) : 'ID ' + reviewed.colorId }}</dd>
          <dt>Condition</dt><dd>{{ label(reviewed.condition) }} · {{ label(reviewed.completeness) }}</dd>
          <dt>Mapping</dt><dd>{{ label(reviewed.mapping) }} → Confirmed</dd>
        </dl>
        <p>This makes the entry eligible. Existing receipts and costs keep their original revision. Review measurements for the new revision before placing stock.</p>
        <label class="verification">
          <input v-model="verified" type="checkbox" :disabled="busy || stale || !!message" />
          I verified this exact item against the source catalog.
        </label>
        <p v-if="message || (stale && !busy)" role="alert" class="warning">{{ message || 'This entry changed. Close and review the current revision.' }}</p>
        <footer class="actions">
          <button type="button" :disabled="busy" @click="close">Cancel</button>
          <button type="button" class="primary" :disabled="!canConfirm" @click="confirm">{{ busy ? 'Saving…' : 'Confirm mapping' }}</button>
        </footer>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.form-body { overflow-wrap: anywhere }
.details { padding: .8rem 0 0 }
.form-body .verification { display: flex; align-items: center; gap: .6rem; color: var(--ink) }
.verification input { width: auto; min-height: 0 }
</style>
