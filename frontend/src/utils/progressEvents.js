export function mergeProgressEvent(current = [], event) {
  const next = [...current]
  const lifecycleKey = String(event?.id || '').replace(/_(call|result|start|end)$/, '')
  if (event?.id) {
    for (let index = next.length - 1; index >= 0; index -= 1) {
      const previous = next[index]
      const previousKey = String(previous.id || '').replace(/_(call|result|start|end)$/, '')
      if (previousKey === lifecycleKey && previous.status === 'running') {
        next[index] = {
          ...previous,
          ...event,
          detail: { ...(previous.detail || {}), ...(event.detail || {}) },
          eventKey: previous.eventKey || `${event.id}-${Date.now()}-${index}`,
          lifecycleKey,
        }
        return next
      }
    }
  }
  next.push({
    ...event,
    eventKey: `${event?.id || event?.stage || 'step'}-${Date.now()}-${next.length}`,
    lifecycleKey,
  })
  return next
}
