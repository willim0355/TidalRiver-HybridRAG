/**
 * SSE client for the agent endpoint.
 * Parses `data: {...}` frames and calls onEvent for each decoded JSON object.
 */

export async function askStream(question, history, onEvent, signal) {
  const response = await fetch('/api/advanced/river/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ question, history }),
    signal,
  });

  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const payload = await response.json();
      detail = payload.detail || detail;
    } catch {
      /* keep default */
    }
    throw new Error(detail);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    let splitAt;
    while ((splitAt = buffer.indexOf('\n\n')) !== -1) {
      const frame = buffer.slice(0, splitAt);
      buffer = buffer.slice(splitAt + 2);
      for (const line of frame.split('\n')) {
        // `:` starts an SSE comment - the backend sends these as keepalives
        // while the agent is silent, so they are expected and must be skipped.
        if (line.startsWith(':') || !line.startsWith('data:')) continue;
        const raw = line.slice(5).trim();
        if (!raw) continue;
        try {
          onEvent(JSON.parse(raw));
        } catch {
          /* ignore malformed frame */
        }
      }
    }
  }
}

export async function getHealth() {
  const response = await fetch('/api/health');
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

export async function getTables() {
  const response = await fetch('/api/tables');
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}
