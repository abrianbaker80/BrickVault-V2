export const setBench = (workspaceId: string, actor: string) =>
  'bv2:sets:' + workspaceId + ':' + encodeURIComponent(actor)

export function setCountKey(workspaceId: string, actor: string, position: string) {
  return setBench(workspaceId, actor) + ':count:' + position
}

// A verified retry may finish after another tab saved a newer count.
export async function retireSetCount(workspaceId: string, actor: string, position: string, id: string) {
  const key = setCountKey(workspaceId, actor, position)
  try {
    await navigator.locks.request(key, () => {
      const raw = localStorage.getItem(key)
      if (raw && JSON.parse(raw)?.id === id) localStorage.removeItem(key)
    })
    return true
  } catch { return false }
}
