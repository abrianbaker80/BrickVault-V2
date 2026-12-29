<script setup lang="ts">
import { computed } from 'vue'
import { useBinLocks } from './useBinLocks'

const props = defineProps<{ workspaceId: string; csrf: string; connected: boolean; enabled: boolean; asOf: string }>()
const emit = defineEmits<{ failure: [unknown] }>()
const { snapshot, ready, error, refresh, loading, saving, pending, notice, problem, save, retry } = useBinLocks(
  () => props.workspaceId, () => props.connected, reason => emit('failure', reason), () => props.asOf, () => props.csrf)
const policy = computed(() => snapshot.value?.policy)
const count = computed(() => snapshot.value?.locks.filter(row => row.part).length ?? 0)
const canEdit = computed(() => props.enabled && !!props.csrf && ready.value && !pending.value)

function toggle() {
  const current = policy.value
  if (current && canEdit.value) void save({
    commandId: crypto.randomUUID(), expectedVersion: current.version, enabled: !current.enabled
  })
}
</script>

<template>
  <section class="panel preferences" aria-label="Bin locks">
    <header class="panel-head">
      <h2>Bin locks</h2>
      <span class="count">All workstations</span>
    </header>
    <div class="setting">
      <template v-if="policy">
        <button type="button" role="switch" :aria-checked="policy.enabled" aria-label="Enforce bin locks"
          aria-describedby="bin-lock-help" :disabled="!canEdit" @click="toggle">
          Enforce bin locks
          <span aria-hidden="true">{{ policy.enabled ? 'On' : 'Off' }} <i /></span>
        </button>
        <p id="bin-lock-help">When on, a locked bin accepts only its assigned part and color during intake and transfers.
          Turning this off keeps the assignments for later. Piece limits still apply.</p>
        <p v-if="!connected || error">Showing the last known setting.</p>
        <p v-else-if="loading || saving" role="status">{{ saving ? 'Saving bin locks…' : 'Checking bin locks…' }}</p>
        <p v-else role="status" class="summary">
          <strong>Bin locks are {{ policy.enabled ? 'on' : 'off' }}.</strong>
          {{ count }} {{ count === 1 ? 'saved lock' : 'saved locks' }}. {{ notice }}
        </p>
      </template>
      <p v-else-if="!error" role="status">{{ connected ? 'Loading bin locks…' : 'Connect to read bin locks.' }}</p>
      <p v-if="error" class="warning" role="alert">{{ error }}
        <button type="button" :disabled="!connected || loading || saving" @click="refresh">Reload bin locks</button>
      </p>
      <p v-if="problem" class="warning" role="alert">{{ problem }}</p>
      <p v-if="pending && !saving && !loading" class="warning" role="alert">The setting change is unconfirmed.
        <button type="button" :disabled="!enabled || !csrf" @click="retry">Retry same change</button>
      </p>
      <a href="#locations">Manage individual locks in Locations</a>
    </div>
  </section>
</template>

<style scoped>
.preferences{max-width:42rem}
.setting{display:grid;gap:.8rem;padding:1.1rem;border-top:1px solid var(--line);overflow-wrap:anywhere}
.setting p,.setting a{margin:0;font-size:.92rem}.setting a{color:#355340;justify-self:start;text-underline-offset:.2em}
[role=switch]{display:flex;align-items:center;justify-content:space-between;gap:1rem;text-align:left;min-height:3rem;font-size:1rem;padding:.5rem .8rem}
[role=switch] span{display:flex;align-items:center;gap:.55rem;font-size:.9rem}
[role=switch] i{display:block;padding:3px;width:2.75rem;border-radius:1rem;background:#616b63}
[role=switch] i::before{display:block;content:'';width:1.15rem;height:1.15rem;border-radius:50%;background:white}
[role=switch][aria-checked=true] i{background:#286343}
[role=switch][aria-checked=true] i::before{margin-left:auto}
.summary{color:#395343}.summary strong{margin-right:.3rem}
</style>
