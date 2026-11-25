import { apiRequest } from './api'

export type Stage = 'queued' | 'parsing' | 'dense' | 'sparse' | 'validating' | 'ready' | 'failed' | 'interrupted'

export const stageLabel: Record<Stage, string> = {
  queued: '等待构建', parsing: '解析 PDF', dense: '构建向量索引', sparse: '构建关键词索引',
  validating: '校验索引', ready: '校验通过', failed: '构建失败', interrupted: '构建中断',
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
}

export interface LibraryPage {
  items: LibraryDocument[]
  total: number
  previous_snapshot: string | null
  build_enabled: boolean
  index_status: 'available' | 'missing' | 'unverified'
}

export interface Build {
  build_id: string
  paper_id: string
  stage: Stage
  candidate_snapshot: string | null
  retryable: boolean
}

const base = '/v1/library'
const fileQuery = (paperId: string) => new URLSearchParams({ paper_id: paperId })

export function listDocuments(offset: number, limit: number) {
  return apiRequest<LibraryPage>(`${base}/documents?offset=${offset}&limit=${limit}`)
}

export function getDocument(paperId: string) {
  return apiRequest<LibraryDocument>(`${base}/documents/by-id?${fileQuery(paperId)}`)
}

export function pdfUrl(paperId: string) {
  return `${base}/documents/by-id/pdf?${fileQuery(paperId)}`
}

export function uploadPdf(file: File) {
  return apiRequest<LibraryDocument>(`${base}/documents?${new URLSearchParams({ filename: file.name })}`, {
    method: 'POST', headers: { 'Content-Type': 'application/pdf' }, body: file,
  })
}

export function createBuild(paperId: string) {
  return apiRequest<Build>(`${base}/builds`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ paper_id: paperId }),
  })
}

export function loadBuild(buildId: string) {
  return apiRequest<Build>(`${base}/builds/${encodeURIComponent(buildId)}`, {}, 8000)
}

export function activateSnapshot(snapshotId: string) {
  return apiRequest<{ active_snapshot: string }>(`${base}/snapshots/${encodeURIComponent(snapshotId)}/activate`, { method: 'POST' })
}
