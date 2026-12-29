import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { explain } from './api'
import { openStations, type Station } from './intakeStation'

export function useIntakeStationDirectory(workspaceId: () => string, ready: () => boolean, failure: (e: unknown) => void) {
  const stations = ref<Station[]>([])
  const confirmed = ref(false), error = ref('')
  let reading = false
  let generation = 0
  let timer: number | undefined

  async function refresh() {
    if (!ready() || reading) return
    reading = true
    const request = ++generation
    try {
      const directory = await openStations(workspaceId())
      if (request !== generation) return
      stations.value = directory
      confirmed.value = true
      error.value = ''
    } catch (reason) {
      if (request === generation) {
        confirmed.value = false
        error.value = explain(reason)
        failure(reason)
      }
    } finally {
      if (request === generation) reading = false
    }
  }

  watch([ready, workspaceId], () => {
    ++generation
    reading = false
    confirmed.value = false
    if (ready()) void refresh()
  }, { immediate: true })
  onMounted(() => {
    timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void refresh()
    }, 5000)
  })
  onBeforeUnmount(() => {
    window.clearInterval(timer)
    ++generation
  })
  return { stations, confirmed, error, refresh }
}
