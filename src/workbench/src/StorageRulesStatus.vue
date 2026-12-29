<script setup lang="ts">
import { useStorageRules } from './useStorageRules'

const { snapshot, ready, saving, loading, error, problem, notice, pending, journalError, canRetry,
  refresh, retry } = useStorageRules()
</script>

<template>
  <p v-if="saving || loading" role="status">{{ saving ? 'Saving storage settings…' : 'Checking storage settings…' }}</p>
  <p v-else-if="!ready && !error" role="status">{{ snapshot ? 'Showing the last known settings.' : 'Connect to read storage settings.' }}</p>
  <p v-if="error" class="warning" role="alert">{{ error }}
    <button type="button" :disabled="loading || saving" @click="refresh">Reload storage settings</button>
  </p>
  <p v-if="problem" class="warning" role="alert">{{ problem }}</p>
  <p v-if="journalError" class="warning" role="alert">{{ journalError }}</p>
  <p v-if="notice" role="status">{{ notice }}</p>
  <p v-if="pending && !saving && !loading" class="warning" role="alert">
    The storage settings change is unconfirmed.
    <button type="button" :disabled="!canRetry" @click="retry">Retry same change</button>
  </p>
</template>
