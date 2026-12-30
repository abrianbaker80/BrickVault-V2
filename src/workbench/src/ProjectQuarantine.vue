<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { partDescription, type Project, type Requirement } from './buildProjects'
import type { Catalog, Location, TransferControls } from './api'
import { useBinRegistry } from './useBinRegistry'

const props = defineProps<{
  hold: Requirement['holds'][number]; project: Project; source: Location; line: Requirement
  current?: Catalog; ready: boolean; controls: TransferControls
}>()
const emit = defineEmits<{ close: [] }>()
const { hold, project, source, current } = props
const original = props.line.catalog
const dialog = ref<HTMLDialogElement>()
const count = ref<number | ''>('')
const reason = ref(''), label = ref('')
const sending = ref(false), rejected = ref(false)
const bins = useBinRegistry(() => [label.value])
const stale = computed(() => !current || current.id !== original.id || current.revision !== props.line.currentRevision ||
  props.current?.revision !== current.revision || props.project.revision !== project.revision || project.id !== props.project.id ||
  !props.line.holds.some(h => h.holdId === hold.holdId && h.checkedOut && !h.shortageId && h.code === source.code &&
    h.remainingQuantity === hold.remainingQuantity && h.purchaseRevision === hold.purchaseRevision))
const ready = computed(() => !stale.value && !sending.value && !rejected.value && props.ready && props.controls.enabled &&
  !!count.value && Number.isSafeInteger(count.value) && count.value > 0 && count.value <= hold.remainingQuantity &&
  !!reason.value.trim() && bins.confirmed.value && !bins.pending(label.value) && bins.matches(source, label.value))
onMounted(() => dialog.value?.showModal())

async function save() {
  if (!ready.value || !current || !hold.purchaseRevision || !count.value) return
  sending.value = true
  try {
    const receipt = await props.controls.dispatch({ kind: 'quarantine', workspaceId: props.controls.workspaceId, body: {
      commandId: crypto.randomUUID(), purchaseId: hold.purchaseId, expectedRevision: hold.purchaseRevision,
      positionId: hold.positionId, locationId: source.id, confirmedLocationCode: label.value,
      catalogId: current.id, catalogRevision: current.revision, reason: reason.value.trim(), quantity: count.value,
      projectRelease: { holdId: hold.holdId, projectId: project.id, projectRevision: project.revision, quantity: count.value }
    } })
    if (receipt || props.controls.pending) emit('close')
    else rejected.value = true
  } finally { sending.value = false }
}
</script>

<template>
  <dialog ref="dialog" aria-labelledby="exception-title" @cancel.prevent="!sending && emit('close')" @keydown.esc.stop>
    <header class="panel-head"><h2 id="exception-title">Quarantine checked-out pieces</h2></header>
    <form class="form-body" @submit.prevent="save">
      <div>
        <strong>{{ project.name }} · {{ hold.remainingQuantity }} in {{ source.code }}</strong>
        <p>{{ hold.purchaseReference }} · {{ hold.deliveryReference }}</p>
        <p>{{ original.itemNumber }} · {{ original.name }} · {{ partDescription(original) }}</p>
        <p v-if="current && current.revision !== original.revision" class="warning">Catalog changed to revision {{ current.revision }}.
          {{ current.itemNumber }} · {{ current.name }} · {{ partDescription(current) }}</p>
      </div>
      <p>Keep these pieces separate in {{ source.code }}. They will leave the build and stay unavailable until inspection.
        If pieces are missing, record a count in Locations instead.</p>
      <p v-if="stale || rejected" role="alert" class="warning">{{ controls.feedback }} Close and review the latest hold and catalog.</p>
      <label>Pieces to quarantine<input v-model.number="count" type="number" min="1" :max="hold.remainingQuantity" required /></label>
      <label>Confirm bin label<input v-model="label" maxlength="48" autocomplete="off" required /></label>
      <p v-if="label && !bins.pending(label) && !bins.matches(source, label)" class="warning">Check the label on {{ source.code }}.</p>
      <label>Reason<input v-model="reason" maxlength="200" required /></label>
      <div class="actions">
        <button type="button" :disabled="sending" @click="emit('close')">Cancel</button>
        <button type="submit" class="primary" :disabled="!ready">Confirm quarantine</button>
      </div>
    </form>
  </dialog>
</template>

<style scoped>
dialog { width: min(31rem, 96vw); overflow-wrap: anywhere }
p { margin: .3rem 0 }
.actions { display: flex; gap: .6rem; justify-content: flex-end; flex-wrap: wrap }
</style>
