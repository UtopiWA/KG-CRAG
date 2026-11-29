import { apiRequest, describeError, RequestError } from './api.ts'

export type Stage = 'queued' | 'parsing' | 'dense' | 'sparse' | 'validating' | 'activating' | 'ready' | 'failed' | 'interrupted' | 'cancelled'

export const stageLabel: Record<Stage, string> = {
  queued: '等待构建', parsing: '解析 PDF', dense: '构建向量索引', sparse: '构建关键词索引',
  validating: '校验索引', activating: '正在完成索引', ready: '索引已就绪', failed: '构建失败', interrupted: '构建中断', cancelled: '已停止',
}

export interface LibraryDocument {
  paper_id: string
  title: string
  source: 'corpus' | 'upload'
  pdf_available: boolean
  indexed: boolean
  page_count: number | null
  size_bytes: number | null
  latest_build_id: string | null
  build_stage?: Stage | null
}

export interface LibraryPage {
  items: LibraryDocument[]
  total: number
  previous_snapshot: string | null
  build_enabled: boolean
  index_status: 'available' | 'missing' | 'unverified'
  active_build?: Build | null
  build_queue?: Build[]
}

export interface Build {
  build_id: string
  paper_id: string
  operation?: 'build' | 'delete' | 'delete_index'
  progress_percent?: number
  stop_requested?: boolean
  message?: string | null
  title?: string | null
  stage: Stage
  candidate_snapshot: string | null
  retryable: boolean
  auto_activate?: boolean
}

export function waitingBuilds(page: LibraryPage | undefined, observed: Build | undefined): Build[] {
  // 任务状态比目录快照更新时，已晋升的运行项不能继续出现在等待列表。
  const running = new Set([page?.active_build, observed]
    .filter(job => job && job.stage !== 'queued')
    .map(job => job!.build_id))
  return (page?.build_queue ?? []).filter(job => job.stage === 'queued' && !running.has(job.build_id))
}

const base = '/v1/library'
const fileQuery = (paperId: string) => new URLSearchParams({ paper_id: paperId })

export function listDocuments(offset: number, limit: number, query = '') {
  const parameters = new URLSearchParams({ offset: String(offset), limit: String(limit) })
  if (query.trim()) parameters.set('q', query.trim())
  return apiRequest<LibraryPage>(`${base}/documents?${parameters}`)
}

export function getDocument(paperId: string) {
  return apiRequest<LibraryDocument>(`${base}/documents/by-id?${fileQuery(paperId)}`)
}

export function pdfUrl(paperId: string, citation = false) {
  return `${base}/documents/by-id/pdf?${fileQuery(paperId)}${citation ? '&citation=true' : ''}`
}

export interface UploadProgress { phase: 'uploading' | 'validating' | 'completed' | 'failed'; percent: number }

export function uploadPdf(file: File, progress?: (state: UploadProgress) => void): Promise<LibraryDocument> {
  return new Promise((resolve, reject) => {
    const transfer = new XMLHttpRequest()
    transfer.open('POST', `${base}/documents?${new URLSearchParams({ filename: file.name })}`)
    transfer.setRequestHeader('Content-Type', 'application/pdf')
    transfer.timeout = 125_000
    transfer.upload.onprogress = event => {
      if (event.lengthComputable && event.total > 0) progress?.({ phase: 'uploading', percent: Math.min(100, Math.round(event.loaded / event.total * 100)) })
    }
    transfer.upload.onload = () => progress?.({ phase: 'validating', percent: 100 })
    transfer.onload = () => {
      let payload
      try { payload = JSON.parse(transfer.responseText) } catch { /* 只显示固定错误。 */ }
      if (transfer.status >= 200 && transfer.status < 300 && typeof payload?.paper_id === 'string') resolve(payload)
      else {
        const code = typeof payload?.error?.code === 'string' ? payload.error.code : 'invalid_response'
        reject(new RequestError(transfer.status === 413 ? '提交的内容超过大小限制。' : describeError(code), code, transfer.status >= 500))
      }
    }
    transfer.onerror = () => reject(new RequestError('暂时无法连接服务。', 'unavailable', true))
    transfer.ontimeout = () => reject(new RequestError('上传超时，请重试。', 'timeout', true))
    transfer.onabort = () => reject(new RequestError('上传已取消。', 'cancelled'))
    transfer.send(file)
  })
}

export function createBuild(paperId: string) {
  return apiRequest<Build>(`${base}/builds`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ paper_id: paperId, auto_activate: true }),
  })
}

export function loadBuild(buildId: string) {
  return apiRequest<Build>(`${base}/builds/${encodeURIComponent(buildId)}`, {}, 8000)
}

export function cancelQueuedBuild(buildId: string) {
  return apiRequest<Build>(`${base}/builds/${encodeURIComponent(buildId)}`, { method: 'DELETE' })
}

export function deleteDocument(paperId: string) {
  return apiRequest<Build>(`${base}/documents/by-id?${fileQuery(paperId)}`, { method: 'DELETE' })
}

export function deleteIndex(paperId: string) {
  return apiRequest<Build>(`${base}/documents/by-id/index?${fileQuery(paperId)}`, { method: 'DELETE' })
}

export function activateSnapshot(snapshotId: string) {
  return apiRequest<{ active_snapshot: string }>(`${base}/snapshots/${encodeURIComponent(snapshotId)}/activate`, { method: 'POST' })
}
