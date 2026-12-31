<script setup lang="ts">
import ProjectPutaway from './ProjectPutaway.vue'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { listPlan, partDescription, type Project, type Projects } from './buildProjects'
import { wantedList, wantedXml } from './wantedList'

const props = defineProps<{
  projects: Project[]; projectId?: string; enabled: boolean; refresh: () => Promise<Projects | undefined>
}>()
defineEmits<{ close: [] }>()
const plans = computed(() => props.projects.filter(row => listPlan(row, props.projectId)))
const preview = computed(() => wantedList(plans.value, props.projectId))
const signature = computed(() => JSON.stringify([props.projectId, plans.value.map(plan => [plan.id, plan.revision]), preview.value]))
const confirmed = ref<string[]>([])
const notice = ref(''), checking = ref(false)
const ready = computed(() => props.enabled && !checking.value && !preview.value.issues.length && preview.value.rows.length > 0 &&
  preview.value.rows.every(({ group }) => confirmed.value.includes(group.catalog.id)))
let closed = false
onBeforeUnmount(() => { closed = true })
watch(signature, () => {
  confirmed.value = []
  notice.value = 'The requirements or available pieces changed. Review the updated list.'
}, { flush: 'sync' })
async function download() {
  if (!ready.value) return
  checking.value = true
  notice.value = ''
  const original = signature.value
  const result = await props.refresh()
  await nextTick()
  checking.value = false
  if (closed || original !== signature.value) return
  if (!result || !ready.value) {
    notice.value = 'Could not confirm availability. Refresh before downloading.'
    return
  }
  const xml = wantedXml(preview.value.rows.map(entry => entry.row))
  const url = URL.createObjectURL(new Blob([xml], { type: 'application/xml;charset=utf-8' }))
  try {
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = props.projectId ? 'brickvault-project.xml' : 'brickvault-active-projects.xml'
    anchor.click()
    notice.value = 'Download requested. The file contains missing quantities only.'
  } finally { window.setTimeout(() => URL.revokeObjectURL(url), 1000) }
}
</script>

<template>
  <section class="panel" aria-label="Wanted list">
    <header class="panel-head">
      <h2 tabindex="-1">Wanted list</h2>
      <button type="button" @click="$emit('close')">Close list</button>
    </header>
    <div class="intro">
      <strong v-if="projectId">{{ plans[0]?.name ?? 'This project is no longer active.' }}</strong>
      <strong v-else>All active projects ({{ preview.count }})</strong>
      <p v-if="!projectId && projects.some(plan => !plan.archived && plan.workflow?.status === 'paused')">Paused builds are excluded. Their holds stay reserved.</p>
      <p v-if="projectId && plans[0]?.workflow?.status === 'paused'">This paused build has its own list and stays out of the combined list until resumed.</p>
      <p>Available pieces count once across the selected plans. Credited opening reservations count only for the plan that reserved them.</p>
      <p>Check each BrickLink part number, color and condition. The file omits source, variant and project details. Nothing is sent to BrickLink.</p>
      <p v-if="!preview.rows.length && !preview.issues.length && plans.length">No pieces missing.</p>
      <p v-if="!projectId && !plans.length">No active projects.</p>
      <p v-for="message in preview.issues" :key="message" class="changed">{{ message }}</p>
    </div>
    <article v-for="{ row, group } in preview.rows" :key="group.catalog.id">
      <strong>{{ row.number }} · {{ group.catalog.name }}</strong>
      <small>{{ partDescription(group.catalog) }}</small>
      <small>{{ group.plans.map(plan => plan.name + ' × ' + plan.quantity).join(' · ') }}</small>
      <p>{{ group.required }} required · {{ group.available }} available · <b>{{ row.quantity }} missing</b></p>
      <small v-if="group.held">{{ group.held }} held for these plans included in availability.</small>
      <ProjectPutaway :receipts="group.awaitingPutaway" />
      <label><input v-model="confirmed" type="checkbox" :value="group.catalog.id"
        :disabled="checking || !enabled || !!preview.issues.length" />
        Confirm BrickLink match for {{ row.number }} · Color {{ row.color }} · {{ row.condition }}</label>
    </article>
    <footer>
      <button type="button" class="primary" :disabled="!ready" @click="download">Download wanted list</button>
      <p v-if="checking || notice" role="status">{{ checking ? 'Checking current availability…' : notice }}</p>
    </footer>
  </section>
</template>

<style scoped>
.intro,article,footer { padding: 1rem; display: grid; gap: .55rem; overflow-wrap: anywhere }
.intro { padding-top: 0 }
article,footer { border-top: 1px solid var(--line) }
footer button { justify-self: start }
p { margin: 0 }
small { color: var(--muted); font-size: .88rem }
label { display: flex; align-items: center; gap: .6rem; cursor: pointer }
label input[type=checkbox] { width: 1.1rem; height: 1.1rem; min-height: 0; flex: none; margin: 0 }
.changed { color: #854213 }
</style>
