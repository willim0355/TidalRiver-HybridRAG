/**
 * 后端 API 客户端。
 * SSE 约定与河网项目一致：跳过 ":" 开头的 keepalive 注释行。
 */

async function json(res) {
  const text = await res.text()
  let body
  try {
    body = text ? JSON.parse(text) : null
  } catch {
    body = { detail: text }
  }
  if (!res.ok) {
    const msg = body?.detail || `HTTP ${res.status}`
    throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg))
  }
  return body
}

export const health = () => fetch('/api/health').then(json)
export const stats = () => fetch('/api/stats').then(json)
export const config = () => fetch('/api/config').then(json)


// ---- 运行记录（全量留痕，用于回放测试过程）----
export const listRuns = ({ limit = 50, offset = 0, q = '', rerun = '', category = '', includeArchived = false, onlyArchived = false } = {}) => {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) })
  if (q) params.set('q', q)
  if (rerun) params.set('rerun', rerun)
  if (category) params.set('category', category)
  if (includeArchived) params.set('include_archived', 'true')
  if (onlyArchived) params.set('only_archived', 'true')
  return fetch(`/api/runs?${params}`).then(json)
}
export const getRun = (runId) => fetch(`/api/runs/${encodeURIComponent(runId)}`).then(json)
export const listReruns = () => fetch('/api/runs/reruns').then(json)
// 归档：带 ids 归档指定记录，不带 ids 归档全部未归档记录并导出批次存档
export const archiveRuns = (ids) =>
  fetch('/api/runs/archive', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(ids && ids.length ? { ids } : {}),
  }).then(json)
export const unarchiveRuns = (ids) =>
  fetch('/api/runs/unarchive', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ids: ids || [] }),
  }).then(json)
export const deleteRun = (runId) =>
  fetch(`/api/runs/${encodeURIComponent(runId)}`, { method: 'DELETE' }).then(json)
// 给定一批 run_id，返回其中已归档的（对话页左侧栏用来隐藏归档会话）
export const archivedRunIds = (ids) => {
  const list = (ids || []).filter(Boolean)
  if (!list.length) return Promise.resolve({ archived: [] })
  return fetch(`/api/runs-archived?ids=${encodeURIComponent(list.join(','))}`).then(json)
}
export const clearRuns = () => fetch('/api/runs', { method: 'DELETE' }).then(json)
export const updateRunScores = (payload) =>
  fetch('/api/runs/scores', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  }).then(json)

// ---- 历史问答记录（兼容旧接口）----
export const listQaRecords = ({ limit = 50, offset = 0, q = '' } = {}) => {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) })
  if (q) params.set('q', q)
  return fetch(`/api/qa-records?${params}`).then(json)
}
export const deleteQaRecord = (id) =>
  fetch(`/api/qa-records/${id}`, { method: 'DELETE' }).then(json)
export const qaRecordStats = () => fetch('/api/qa-records/stats').then(json)

// ---- 文档 ----
export const listDocuments = () => fetch('/api/documents').then(json)

export const getDocument = (sourceFile) =>
  fetch(`/api/documents/${encodeURIComponent(sourceFile)}`).then(json)

export const deleteDocument = (sourceFile, removeFile = true) =>
  fetch(
    `/api/documents/${encodeURIComponent(sourceFile)}?remove_file=${removeFile}`,
    { method: 'DELETE' },
  ).then(json)

export const embedDocument = (sourceFile) =>
  fetch(`/api/documents/${encodeURIComponent(sourceFile)}/embed`, {
    method: 'POST',
  }).then(json)

/** 上传文件；返回 promise，可用 onProgress 观察 XHR 上传进度。 */
export function uploadDocument(file, { embedNow = true, onProgress } = {}) {
  return new Promise((resolve, reject) => {
    const fd = new FormData()
    fd.append('file', file)
    const xhr = new XMLHttpRequest()
    xhr.open('POST', `/api/upload?embed_now=${embedNow}`)
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && onProgress) {
        onProgress(Math.round((e.loaded / e.total) * 100))
      }
    }
    xhr.onload = () => {
      try {
        const body = JSON.parse(xhr.responseText || '{}')
        if (xhr.status >= 200 && xhr.status < 300) resolve(body)
        else reject(new Error(body.detail || `HTTP ${xhr.status}`))
      } catch {
        reject(new Error(`HTTP ${xhr.status}`))
      }
    }
    xhr.onerror = () => reject(new Error('网络错误'))
    xhr.send(fd)
  })
}

// ---- 检索 / 问答 ----
export function buildRetrievalParams({
  topK = 8,
  recallK = 30,
  scoreThreshold = 0,
  keywordBoost = true,
  answerTemperature = 0.1,
  docFilter = null,
} = {}) {
  const p = {
    top_k: topK,
    recall_k: recallK,
    score_threshold: scoreThreshold,
    keyword_boost: keywordBoost,
    temperature: answerTemperature,
  }
  if (docFilter) p.doc_filter = docFilter
  return p
}

export function search(query, params) {
  return fetch('/api/search', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query, ...params }),
  }).then(json)
}

/**
 * 流式问答。返回 abort 函数。
 */
export function askStream(question, params, { onEvent, onError, onDone } = {}, history = []) {
  const controller = new AbortController()

  ;(async () => {
    try {
      const res = await fetch('/api/ask/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question, ...params, history }),
        signal: controller.signal,
      })
      if (!res.ok || !res.body) {
        let detail = `HTTP ${res.status}`
        try {
          const b = await res.json()
          if (b?.detail) detail = b.detail
        } catch {
          /* ignore */
        }
        throw new Error(detail)
      }

      const reader = res.body.getReader()
      const decoder = new TextDecoder('utf-8')
      let buffer = ''

      const dispatch = (raw) => {
        const lines = raw.split('\n')
        let event = 'message'
        const dataLines = []
        for (const line of lines) {
          if (!line || line.startsWith(':')) continue // keepalive
          if (line.startsWith('event:')) event = line.slice(6).trim()
          else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
        }
        if (!dataLines.length) return
        const payload = dataLines.join('\n')
        let data
        try {
          data = JSON.parse(payload)
        } catch {
          data = { raw: payload }
        }
        onEvent?.(event, data)
      }

      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        let idx
        while ((idx = buffer.indexOf('\n\n')) >= 0) {
          const frame = buffer.slice(0, idx)
          buffer = buffer.slice(idx + 2)
          dispatch(frame)
        }
      }
      if (buffer.trim()) dispatch(buffer)
      onDone?.()
    } catch (err) {
      if (err.name === 'AbortError') return
      onError?.(err)
    }
  })()

  return () => controller.abort()
}

export const getLocalModels = () => fetch('/api/local-models').then(json)
export const getRiverCatalog = () => fetch('/api/river/catalog').then(json)
export const getRiverMap = (params = {}) => {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') query.set(key, String(value))
  }
  return fetch(`/api/river/map?${query}`).then(json)
}

/** 图片 URL：后端把语料 images/ 映射到 /images/ */
export function imageUrl(img) {
  const rel = String(img || '').replace(/^images\//, '')
  return `/images/${rel}`
}

export function formatBytes(n) {
  if (!n) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let i = 0
  let v = n
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i += 1
  }
  return `${v.toFixed(v < 10 && i > 0 ? 1 : 0)} ${units[i]}`
}
